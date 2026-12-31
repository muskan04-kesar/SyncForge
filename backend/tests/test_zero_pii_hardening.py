"""Zero-PII hardening tests: AST gateway enforcement, value canary blocking, sandbox error redaction,
sensitive header flagging, and full file 12 pipeline tests with forced retries.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any
from unittest.mock import MagicMock

from langchain_core.messages import HumanMessage, SystemMessage
import pytest

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import extract_structural_profile
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.ingestion.headers import parse_csv_with_headers
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.security.llm_gateway import (
    PiiLeakError,
    build_value_canary,
    detect_value_pattern_in_header,
    format_safe_sandbox_error,
    invoke_llm_gateway,
)
from tests.test_agent_pipeline import ScriptedLLM

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "backend" / "app"
GATEWAY_FILE = (APP_DIR / "security" / "llm_gateway.py").resolve()
_CANDIDATE_TESTSET_DIRS = (
    REPO_ROOT / "messy_testset",
    Path(
        r"C:\Users\H P\.gemini\antigravity\brain\c0a82ed2-f549-40cf-8cd8-d5d29a684869\scratch\messy_testset\messy_testset"
    ),
)
MESSY_TESTSET_DIR = next((p for p in _CANDIDATE_TESTSET_DIRS if p.is_dir()), None)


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
# 1. Static AST / Lint Rule: Single LLM Gateway Only
# ---------------------------------------------------------------------------


class TestSingleLLMGatewayEnforcement:
    def test_ast_lint_enforces_no_direct_llm_sdk_imports_or_invokes_outside_gateway(self) -> None:
        forbidden_llm_modules = (
            "langchain_google_genai",
            "google.genai",
            "google.generativeai",
            "openai",
            "anthropic",
        )
        violations: list[str] = []

        for py_file in sorted(APP_DIR.rglob("*.py")):
            resolved = py_file.resolve()
            if resolved == GATEWAY_FILE:
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if any(
                            alias.name == mod or alias.name.startswith(f"{mod}.")
                            for mod in forbidden_llm_modules
                        ):
                            violations.append(f"{py_file.name}: direct import '{alias.name}'")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if any(
                        node.module == mod or node.module.startswith(f"{mod}.")
                        for mod in forbidden_llm_modules
                    ):
                        violations.append(f"{py_file.name}: direct import from '{node.module}'")
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "invoke"
                ):
                    # Allow only LangGraph StateGraph self._graph.invoke(...)
                    recv = node.func.value
                    is_stategraph = (
                        isinstance(recv, ast.Attribute)
                        and isinstance(recv.value, ast.Name)
                        and recv.value.id == "self"
                        and recv.attr == "_graph"
                    )
                    if not is_stategraph:
                        violations.append(f"{py_file.name}: direct .invoke() call outside llm_gateway")

        assert violations == []


# ---------------------------------------------------------------------------
# 2. Value Canary + PII Pattern Gateway Blocking
# ---------------------------------------------------------------------------


class TestValueCanaryAndPatternGateway:
    def test_gateway_blocks_cell_values_and_pii_patterns_raising_field_name_only(self) -> None:
        rows = [
            {
                "customer_id": "98765432101",
                "full_name": "Muskan Kesarwani",
                "signup_date": "18 Mar 2022",
                "notes": "Contact user001@example.com or +915018159083 PAN ABCDE1234F Aadhaar 2345 6789 0123",
            }
        ]
        canary = build_value_canary(rows, header_names=["customer_id", "full_name", "signup_date", "notes"])
        fake_llm = MagicMock()

        leak_cases = [
            ("time data '18 Mar 2022' does not match format", "signup_date", "18 Mar 2022"),
            ("failed on Muskan   Kesarwani", "full_name", "Muskan Kesarwani"),
            ("email bounced user001@example.com", "notes", "user001@example.com"),
            ("phone +915018159083 invalid", "notes", "+915018159083"),
            ("bad tax id ABCDE1234F", "notes", "ABCDE1234F"),
            ("aadhaar 2345 6789 0123 rejected", "notes", "2345 6789 0123"),
            ("long numeric key 98765432101 failed", "customer_id", "98765432101"),
        ]
        for leaked_text, expected_field, secret_val in leak_cases:
            with pytest.raises(PiiLeakError) as exc_info:
                invoke_llm_gateway(
                    llm=fake_llm,
                    messages=[
                        SystemMessage(content="System"),
                        HumanMessage(content=f"<untrusted_runtime_error>{leaked_text}</untrusted_runtime_error>"),
                    ],
                    canary_index=canary,
                )
            assert exc_info.value.field_name == expected_field
            assert secret_val not in str(exc_info.value)

        fake_llm.invoke.assert_not_called()


# ---------------------------------------------------------------------------
# 3. Sandbox Exception & Traceback Redaction
# ---------------------------------------------------------------------------


class TestSandboxTracebackRedaction:
    def test_redactor_keeps_type_line_and_code_line_and_drops_data_messages(self) -> None:
        code = (
            "from datetime import datetime\n"
            "def transform(rows):\n"
            "    for r in rows:\n"
            "        dt = datetime.strptime(r['signup_date'], '%Y-%m-%d')\n"
            "    return {'rows': [], 'flags': []}\n"
        )
        canary = build_value_canary([{"signup_date": "18 Mar 2022", "email": "secret@acme.com"}])

        # Case A: strptime error carrying raw customer date string
        redacted_date = format_safe_sandbox_error(
            error_type="ValueError",
            raw_error="ValueError: time data '18 Mar 2022' does not match format '%Y-%m-%d'",
            code=code,
            error_line=4,
            canary_index=canary,
        )
        assert "ValueError" in redacted_date
        assert "line 4" in redacted_date
        assert "dt = datetime.strptime(r['signup_date'], '%Y-%m-%d')" in redacted_date
        assert "18 Mar 2022" not in redacted_date
        assert "time data" not in redacted_date
        assert "[REDACTED_SAMPLE_VALUE]" in redacted_date

        # Case B: KeyError/ValueError carrying unexpected derived or PII fragment
        redacted_pii = format_safe_sandbox_error(
            error_type="KeyError",
            raw_error="File \"<sandbox_script>\", line 4\nKeyError: 'alt99@acme.com'",
            code=code,
            canary_index=canary,
        )
        assert "KeyError" in redacted_pii
        assert "line 4" in redacted_pii
        assert "alt99@acme.com" not in redacted_pii

        # Case C: Pure structural runtime error without data keeps clean type/line/code/message
        clean_err = format_safe_sandbox_error(
            error_type="ZeroDivisionError",
            raw_error="division by zero",
            code="def transform(rows):\n    x = 1 / 0\n    return {'rows': []}\n",
            error_line=2,
            canary_index=canary,
        )
        assert "ZeroDivisionError" in clean_err
        assert "line 2" in clean_err
        assert "x = 1 / 0" in clean_err
        assert "division by zero" in clean_err


# ---------------------------------------------------------------------------
# 4. Sensitive Header Flagging
# ---------------------------------------------------------------------------


class TestSensitiveHeaderDetection:
    def test_descriptive_headers_allowed_while_value_headers_are_flagged_and_blocked(self) -> None:
        # Descriptive names are explicitly allowed
        for safe_hdr in ("aadhaar_number", "pan_card", "customer_email", "phone_number", "signup_date", "notes"):
            assert detect_value_pattern_in_header(safe_hdr) is None

        # Value-like headers are flagged
        bad_headers = {
            "user000@example.com": "EMAIL_PATTERN",
            "+915018159083": "PHONE_PATTERN",
            "ABCDE1234F": "PAN_PATTERN",
            "2345 6789 0123": "AADHAAR_PATTERN",
            "98765432101": "DIGIT_RUN_PATTERN",
            "2022-03-18": "DATE_VALUE_HEADER",
        }
        for bad_hdr, expected_reason in bad_headers.items():
            assert detect_value_pattern_in_header(bad_hdr) == expected_reason

        csv_text = "aadhaar_number,user000@example.com,ABCDE1234F\n2345 6789 0123,val1,val2\n"
        profile = extract_structural_profile(csv_text)
        serialized = json.dumps(profile)
        assert "aadhaar_number" in serialized
        assert "user000@example.com" not in serialized
        assert "ABCDE1234F" not in serialized
        assert len(profile["flagged_headers"]) == 2
        assert {f["reason_code"] for f in profile["flagged_headers"]} == {"EMAIL_PATTERN", "PAN_PATTERN"}

        # Passing value-pattern header directly through gateway is blocked with PiiLeakError
        fake_llm = MagicMock()
        with pytest.raises(PiiLeakError) as exc_info:
            invoke_llm_gateway(
                llm=fake_llm,
                messages=[SystemMessage(content="sys"), HumanMessage(content="map columns")],
                header_names=["aadhaar_number", "ABCDE1234F"],
            )
        assert exc_info.value.reason_code == "SENSITIVE_HEADER_PAN_PATTERN"
        assert "ABCDE1234F" not in str(exc_info.value)
        fake_llm.invoke.assert_not_called()


# ---------------------------------------------------------------------------
# 5. File 12 Full Pipeline Test Including Forced Retries (Mock & Live Docker)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset dataset directory not available")
class TestFile12ZeroPiiForcedRetries:
    def _load_file_12_and_expected(self) -> tuple[list[dict[str, Any]], set[str]]:
        assert MESSY_TESTSET_DIR is not None
        csv_text = (MESSY_TESTSET_DIR / "12_pii_in_freetext.csv").read_text(encoding="utf-8")
        table = parse_csv_with_headers(csv_text)
        pii_expected = json.loads((MESSY_TESTSET_DIR / "truth/pii_12_expected.json").read_text(encoding="utf-8"))

        forbidden_values: set[str] = set()
        for entry in pii_expected:
            if isinstance(entry.get("customer_id"), str) and len(entry["customer_id"].strip()) >= 4:
                forbidden_values.add(entry["customer_id"].strip())
            for pii_item in entry.get("pii", []):
                val = str(pii_item.get("value", "")).strip()
                if len(val) >= 4:
                    forbidden_values.add(val)
        for row in table.rows:
            note = str(row.get("notes", "")).strip()
            if len(note) >= 4:
                forbidden_values.add(note)
        return table.rows, forbidden_values

    def test_file_12_forced_retries_zero_expected_values_in_any_llm_request(self) -> None:
        rows_12, forbidden_values = self._load_file_12_and_expected()
        assert len(forbidden_values) >= 40

        mapping_json = json.dumps(
            {
                "mappings": [
                    {
                        "target_field": "customer_id",
                        "source_fields": ["customer_id"],
                        "transformation_rule": "restore_id_padding",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                    {
                        "target_field": "notes",
                        "source_fields": ["notes"],
                        "transformation_rule": "normalize_text + normalize_nulls",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                ],
                "unmapped_source_fields": [],
                "notes": "Map customer_id and notes without exposing content",
            }
        )

        # Attempt 1: executes and raises ValueError embedding raw note / PII
        attempt_1_code = (
            "def transform(rows: list[dict]) -> dict:\n"
            "    first_note = rows[0]['notes']\n"
            "    raise ValueError(f'bad note content: {first_note}')\n"
        )
        # Attempt 2: fails ast_guard (underscore identifier) to force a second retry
        attempt_2_code = (
            "def transform(rows: list[dict]) -> dict:\n"
            "    _tmp = [r['customer_id'] for r in rows]\n"
            "    return {'rows': _tmp, 'flags': []}\n"
        )
        # Attempt 3: clean helper transform
        attempt_3_code = (
            "def transform(rows: list[dict]) -> dict:\n"
            "    ids, f1 = restore_id_padding([r.get('customer_id') for r in rows], column='customer_id')\n"
            "    n_t, f2 = normalize_text([r.get('notes') for r in rows], column='notes')\n"
            "    notes, f3 = normalize_nulls(n_t, column='notes')\n"
            "    out = [{'customer_id': ids[i], 'notes': notes[i]} for i in range(len(rows))]\n"
            "    return {'rows': out, 'flags': f1 + f2 + f3}\n"
        )

        llm = ScriptedLLM([mapping_json, attempt_1_code, attempt_2_code, attempt_3_code])

        if _live_docker_ready():
            runner: Any = DockerSandboxRunner()
        else:
            leaked_note = rows_12[0]["notes"]
            runner = MagicMock(spec=DockerSandboxRunner)
            runner.run_batch_in_sandbox.side_effect = [
                SandboxExecutionResult(
                    success=False,
                    error=f"bad note content: {leaked_note}",
                    error_type="ValueError",
                    error_line=3,
                    error_code_line="raise ValueError(f'bad note content: {first_note}')",
                    duration_ms=5.0,
                    container_id="sbx-12-fail",
                    stdout_log=leaked_note,
                ),
                SandboxExecutionResult(
                    success=True,
                    output={
                        "rows": [
                            {"customer_id": r["customer_id"], "notes": r["notes"]}
                            for r in rows_12
                        ],
                        "flags": [],
                    },
                    duration_ms=6.0,
                    container_id="sbx-12-ok",
                ),
            ]

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
        )
        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "pii-test",
                "source_name": "pii_notes_12",
                "target_name": "clean_notes",
                "source_schema": [
                    {"name": "customer_id", "inferred_type": "string"},
                    {"name": "notes", "inferred_type": "string"},
                ],
                "target_schema": [
                    {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True},
                    {"name": "notes", "field_type": "string", "required": True},
                ],
                "sample_rows": rows_12,
            }
        )
        res = pipeline.run(req)

        assert res.status == "verified"
        assert res.attempts == 3
        assert len(llm.calls) == 4  # map + attempt 1 + retry attempt 2 + retry attempt 3

        # Attempt 1 exception metadata kept type, line, and code line, while dropping data message
        err_hist_1 = res.attempt_history[0].error_summary or ""
        assert "ValueError" in err_hist_1
        assert "line 3" in err_hist_1
        assert "raise ValueError" in err_hist_1
        assert "[REDACTED_SAMPLE_VALUE]" in err_hist_1

        # Assert ZERO occurrences of EVERY expected PII/ID/note value across EVERY recorded LLM request
        for call_msgs in llm.calls:
            rendered = "\n".join(str(m.content) for m in call_msgs)
            for forbidden in forbidden_values:
                assert forbidden not in rendered
                assert forbidden.casefold() not in rendered.casefold()
