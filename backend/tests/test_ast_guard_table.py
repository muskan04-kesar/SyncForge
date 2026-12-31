"""Table-driven AST security & runtime allowlist/reject-list test suite."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any
from unittest.mock import MagicMock

import fakeredis
from fastapi.testclient import TestClient
import pytest

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.main import create_app, get_sandbox_runner
from app.sandbox.docker_runner import DockerSandboxRunner
from app.security.ast_guard import ASTSecurityError, validate_code
from app.security.connector_token import issue_connector_token


def _live_docker_ready() -> bool:
    if not DockerSandboxRunner.is_docker_available():
        return False
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    proc = subprocess.run(
        [docker_bin, "image", "inspect", "syncforge-sandbox:latest"],
        capture_output=True,
        timeout=5.0,
        check=False,
    )
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Table 1: Snippets That MUST Be Allowed (AST + Sandbox Runtime)
# ---------------------------------------------------------------------------

ALLOWED_SNIPPETS: list[tuple[str, str, dict[str, Any] | list[dict[str, Any]], dict[str, Any]]] = [
    (
        "datetime_arithmetic_with_import",
        """
from datetime import date, datetime, timedelta, timezone

def transform(payload: dict) -> dict:
    base = date(1899, 12, 30) + timedelta(days=int(payload["serial"]))
    utc_dt = datetime(base.year, base.month, base.day, tzinfo=timezone.utc)
    return {"iso": base.isoformat(), "year": utc_dt.year}
""",
        {"serial": 44638},
        {"iso": "2022-03-18", "year": 2022},
    ),
    (
        "datetime_timedelta_without_explicit_import_files_02_04_06",
        """
from datetime import date

def transform(payload: dict) -> dict:
    parsed = date(1899, 12, 30) + timedelta(days=int(payload["serial"]))
    return {"signup_date": parsed.isoformat()}
""",
        {"serial": 45870},
        {"signup_date": "2025-08-01"},
    ),
    (
        "datetime_strptime_lazy_import_files_10_11",
        """
from datetime import datetime

def transform(payload: dict) -> dict:
    dt = datetime.strptime(payload["dt"], "%d.%m.%Y")
    return {"signup_date": dt.date().isoformat()}
""",
        {"dt": "18.03.2022"},
        {"signup_date": "2022-03-18"},
    ),
    (
        "decimal_quantize_round_half_up_and_getcontext",
        """
from decimal import Decimal, ROUND_HALF_UP, getcontext

def transform(payload: dict) -> dict:
    getcontext().prec = 28
    amt = Decimal(str(payload["mrr"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {"mrr": str(amt), "prec": getcontext().prec}
""",
        {"mrr": "2.675"},
        {"mrr": "2.68", "prec": 28},
    ),
    (
        "regex_compile_match_and_sub",
        """
import re

NON_DIGIT = re.compile(r"\\D+")

def transform(payload: dict) -> dict:
    digits = NON_DIGIT.sub("", payload["phone"])
    return {"digits": digits}
""",
        {"phone": "53786-57975"},
        {"digits": "5378657975"},
    ),
    (
        "csv_and_json_parsing_with_preamble_filtering",
        """
import csv
import json

def transform(payload: dict) -> dict:
    lines = [ln for ln in payload["raw_csv"].splitlines() if "," in ln and not ln.startswith("TOTAL")]
    parsed = list(csv.DictReader(lines))
    return {"rows": json.loads(json.dumps(parsed))}
""",
        {"raw_csv": "Export v1\ncustomer_id,plan\n43464098,Free\nTOTAL,95979.99"},
        {"rows": [{"customer_id": "43464098", "plan": "Free"}]},
    ),
    (
        "math_itertools_and_collections",
        """
import math
from itertools import chain
from collections import Counter, defaultdict, deque

def transform(payload: dict) -> dict:
    merged = list(chain(payload["a"], payload["b"]))
    counts = dict(Counter(merged))
    grouped = defaultdict(int)
    for k, v in counts.items():
        grouped[k] = v
    recent = list(deque(merged, maxlen=2))
    return {"pages": math.ceil(len(merged) / 2), "counts": dict(grouped), "recent": recent}
""",
        {"a": ["pro", "free"], "b": ["pro"]},
        {"pages": 2, "counts": {"pro": 2, "free": 1}, "recent": ["free", "pro"]},
    ),
    (
        "unicodedata_nfkc_and_whitespace_cleanup",
        """
import unicodedata

def transform(payload: dict) -> dict:
    norm = unicodedata.normalize("NFKC", payload["name"])
    cleaned = "".join(" " if unicodedata.category(c) == "Zs" else c for c in norm).strip()
    return {"name": cleaned}
""",
        {"name": "Rohan\u00a0Patel"},
        {"name": "Rohan Patel"},
    ),
    (
        "sandbox_helpers_column_pipeline",
        """
def transform(rows: list[dict]) -> dict:
    dates, f_dt = parse_dates([r.get("d") for r in rows], column="d")
    amts, f_amt = parse_money([r.get("m") for r in rows], quantize_2dp=True, column="m")
    flags = f_dt + f_amt
    out = [
        {
            "d": dates[i].isoformat() if dates[i] is not None else None,
            "m": str(amts[i]) if amts[i] is not None else None,
        }
        for i in range(len(rows))
    ]
    return {"rows": out, "flags": flags}
""",
        [{"d": "18 Mar 2022", "m": "($194.40)"}],
        {"rows": [{"d": "2022-03-18", "m": "-194.40"}], "flags": []},
    ),
]


# ---------------------------------------------------------------------------
# Table 2: Snippets That MUST Be Rejected (AST Gate + Error Contract)
# ---------------------------------------------------------------------------

RAW_SECRET_SENTINEL = "SENSITIVE_CUSTOMER_SSN_9998877"

REJECTED_SNIPPETS: list[tuple[str, str, str, int | None]] = [
    ("network_socket", "import socket\ndef transform(p):\n    return {}", "blocked_import", 1),
    (
        "network_urllib",
        "import urllib.request\ndef transform(p):\n    return {}",
        "blocked_import",
        1,
    ),
    ("network_http_client", "import http.client\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("network_ssl", "from ssl import create_default_context\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("file_open_outside_sandbox", "def transform(p):\n    return {'d': open('/etc/passwd').read()}", "forbidden_identifier", 2),
    ("file_from_builtins_open", "from builtins import open\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("file_pathlib", "import pathlib\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("file_shutil", "import shutil\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("file_io_open", "import io\ndef transform(p):\n    return {'f': io.open('/etc/passwd')}", "blocked_import", 1),
    ("process_import_os", "import os\ndef transform(p):\n    return {'cwd': os.getcwd()}", "blocked_import", 1),
    ("process_import_sys", "import sys\ndef transform(p):\n    return {'v': sys.version}", "blocked_import", 1),
    ("process_import_subprocess", "import subprocess\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("process_import_importlib", "import importlib\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("exec_dunder_import", "def transform(p):\n    return {'x': __import__('os')}", "forbidden_underscore_identifier", 2),
    ("exec_eval", f"def transform(p):\n    return {{'x': eval('{RAW_SECRET_SENTINEL}')}}", "forbidden_identifier", 2),
    ("exec_exec", f"def transform(p):\n    exec('x = \"{RAW_SECRET_SENTINEL}\"')\n    return {{}}", "forbidden_identifier", 2),
    ("introspect_getattr_dunder", "def transform(p):\n    return {'x': getattr(p, '__class__')}", "forbidden_identifier", 2),
    ("dunder_class_subclasses", "def transform(p):\n    return {'x': ().__class__.__bases__[0].__subclasses__()}", "dunder_or_private_attribute", 2),
    ("dunder_func_globals", "def transform(p):\n    return {'x': transform.__globals__}", "dunder_or_private_attribute", 2),
    ("format_attribute_escape", "def transform(p):\n    return {'x': '{0.__class__}'.format(p)}", "forbidden_attribute", 2),
    ("frame_gi_frame", "def transform(p):\n    g = (x for x in [1])\n    return {'x': g.gi_frame.f_builtins}", "forbidden_attribute", 3),
    ("gadget_uuid_os", "import uuid\ndef transform(p):\n    return {'x': uuid.os.name}", "blocked_module_attribute", 3),
    ("gadget_sandbox_helpers_dict", "def transform(rows):\n    return {'x': sandbox_helpers.__dict__}", "dunder_or_private_attribute", 2),
    ("direct_import_strptime", "import _strptime\ndef transform(p):\n    return {}", "blocked_import", 1),
    ("shadow_preimported_timedelta", "def transform(p):\n    timedelta = eval\n    return {}", "forbidden_identifier", 2),
    ("raw_bytes_leak_sentinel", f"def transform(p):\n    return {{'b': b'{RAW_SECRET_SENTINEL}'}}", "disallowed_constant_type", 2),
    ("disallowed_classdef", "class Bad:\n    pass\ndef transform(p):\n    return {}", "disallowed_ast_node", 1),
    ("disallowed_while_loop", "def transform(p):\n    while True:\n        pass", "disallowed_ast_node", 2),
    ("reject_arbitrary_attr_mutation", "def transform(p):\n    p.prec = 1\n    return p", "disallowed_assignment_target", 2),
]


class TestASTGuardTable:
    @pytest.mark.parametrize(
        ("case_id", "code", "_sample_input", "_expected_output"),
        ALLOWED_SNIPPETS,
        ids=[row[0] for row in ALLOWED_SNIPPETS],
    )
    def test_allowed_snippets_pass_ast_guard(
        self,
        case_id: str,
        code: str,
        _sample_input: dict[str, Any] | list[dict[str, Any]],
        _expected_output: dict[str, Any],
    ) -> None:
        report = validate_code(code.strip(), entrypoint="transform")
        assert report.entrypoint == "transform", case_id
        assert report.node_count > 0

    @pytest.mark.parametrize(
        ("case_id", "code", "expected_code", "expected_line"),
        REJECTED_SNIPPETS,
        ids=[row[0] for row in REJECTED_SNIPPETS],
    )
    def test_rejected_snippets_fail_with_structured_error_without_raw_data(
        self,
        case_id: str,
        code: str,
        expected_code: str,
        expected_line: int | None,
    ) -> None:
        with pytest.raises(ASTSecurityError) as exc_info:
            validate_code(code.strip(), entrypoint="transform")

        err = exc_info.value
        detail = err.to_dict()
        assert set(detail.keys()) == {"code", "line", "message"}, case_id
        assert detail["code"] == expected_code
        assert err.code == expected_code
        assert detail["line"] == expected_line
        assert err.line == expected_line
        assert isinstance(detail["message"], str) and len(detail["message"]) > 0
        assert RAW_SECRET_SENTINEL not in json.dumps(detail)
        assert RAW_SECRET_SENTINEL not in str(err)

    def test_machine_readable_error_in_endpoint_and_pipeline(self) -> None:
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        secret = "ast-table-hmac-secret-0123456789abcdef"
        test_app = create_app(
            Settings(
                _env_file=None,
                TEST_SANDBOX_ENABLED=True,
                CONNECTOR_TOKEN_SECRET=secret,
            ),
            redis_client=fakeredis.FakeRedis(decode_responses=True),
        )
        test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner
        bad_code = f"import os\ndef transform(p):\n    x = '{RAW_SECRET_SENTINEL}'\n    return p"
        bad_tok = issue_connector_token(
            code=bad_code,
            entrypoint="transform",
            schema_fingerprint="f" * 64,
            secret=secret,
        )
        client = TestClient(test_app)
        resp = client.post(
            "/test-sandbox",
            json={
                "code": bad_code,
                "connector_token": bad_tok,
                "payload": {"id": 1},
            },
        )
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["error_type"] == "ASTSecurityError"
        assert detail["code"] == "blocked_import"
        assert detail["line"] == 1
        assert isinstance(detail["message"], str) and detail["message"]
        assert RAW_SECRET_SENTINEL not in json.dumps(detail)

        from tests.test_agent_pipeline import ScriptedLLM, _sample_request_dict, _valid_mapping_plan_json

        llm = ScriptedLLM(
            [
                _valid_mapping_plan_json(),
                f"import os\ndef transform(p):\n    return {{'x': '{RAW_SECRET_SENTINEL}'}}",
            ]
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=mock_runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        res = pipeline.run(ConnectorGenerateRequest.model_validate(_sample_request_dict()))
        assert res.status == "failed"
        record = res.attempt_history[0]
        assert record.stage == "ast_guard"
        assert record.error_detail is not None
        assert record.error_detail.code == "blocked_import"
        assert record.error_detail.line == 1
        assert RAW_SECRET_SENTINEL not in record.error_detail.message
        assert RAW_SECRET_SENTINEL not in (record.error_summary or "")


@pytest.mark.skipif(
    not _live_docker_ready(),
    reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
)
class TestAllowedSnippetsLiveSandbox:
    @pytest.mark.parametrize(
        ("case_id", "code", "sample_input", "expected_output"),
        ALLOWED_SNIPPETS,
        ids=[row[0] for row in ALLOWED_SNIPPETS],
    )
    def test_allowed_snippets_execute_cleanly_in_live_sandbox(
        self,
        case_id: str,
        code: str,
        sample_input: dict[str, Any] | list[dict[str, Any]],
        expected_output: dict[str, Any],
    ) -> None:
        runner = DockerSandboxRunner()
        if isinstance(sample_input, list):
            res = runner.run_batch_in_sandbox(code.strip(), sample_input, entrypoint="transform")
        else:
            res = runner.run_in_sandbox(code.strip(), sample_input, entrypoint="transform")
        assert res.success is True, f"{case_id} failed: {res.error_type}: {res.error}"
        assert res.output == expected_output, case_id
