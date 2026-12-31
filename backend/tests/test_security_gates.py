"""Adversarial security test suite proving SyncForge's zero-trust gates block attacks."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, create_app, get_sandbox_runner
from app.sandbox.docker_runner import (
    DockerSandboxRunner,
    SandboxExecutionResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
)
from app.security.ast_guard import ALLOWED_MODULE_SYMBOLS, ASTSecurityError, validate_code
from app.security.connector_token import issue_connector_token
from app.security.sanitizer import (
    SanitizationError,
    sanitize_field_name,
    sanitize_identifier,
    sanitize_payload,
    sanitize_schema,
    sanitize_slug,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE_PATH = REPO_ROOT / "backend" / "sandbox_image" / "Dockerfile.sandbox"


# ---------------------------------------------------------------------------
# Layer 1: Sanitizer & Schema Gate Tests
# ---------------------------------------------------------------------------


class TestSanitizerSecurityGates:
    @pytest.mark.parametrize(
        "bad_slug",
        [
            "../../etc/passwd",
            "..\\windows\\system32",
            "tenant/admin",
            "tenant;rm -rf",
            "UpperCaseSlug",
            "ab",
            "-leading-dash",
            "trailing-dash-",
            "slug\x00null",
        ],
    )
    def test_blocks_malicious_or_traversal_slugs(self, bad_slug: str) -> None:
        with pytest.raises(SanitizationError):
            sanitize_slug(bad_slug)

    def test_accepts_valid_slug(self) -> None:
        assert sanitize_slug("acme-corp_01") == "acme-corp_01"

    @pytest.mark.parametrize(
        "bad_identifier",
        [
            "",
            "1starts_with_digit",
            "_leading_underscore",
            "__dunder__",
            "foo; import os",
            "foo()\n__import__('os')",
            "import",
            "class",
            "eval",
            "exec",
            "open",
            "len",
            "transform\x00evil",
            "trans\u202eform",  # Bidi override
            "trans\u200bform",  # Zero-width space (Cf)
            "ｔｒａｎｓｆｏｒｍ",  # Fullwidth NFKC homoglyph
            "ﬀoo",  # NFKC ligature homoglyph
            "café",  # Non-ASCII
            "a" * 65,
        ],
    )
    def test_blocks_dangerous_identifiers(self, bad_identifier: str) -> None:
        with pytest.raises(SanitizationError):
            sanitize_identifier(bad_identifier)

    def test_allows_benign_schema_field_names_but_blocks_dangerous_names(self) -> None:
        assert sanitize_field_name("id") == "id"
        assert sanitize_field_name("status") == "status"
        for dangerous in ("eval", "exec", "open", "getattr", "type", "import", "_private"):
            with pytest.raises(SanitizationError):
                sanitize_field_name(dangerous)

    def test_blocks_prototype_pollution_and_nosql_keys_in_schema(self) -> None:
        base_schema = {
            "tenant_id": "acme-corp",
            "source_name": "salesforce",
            "target_name": "postgres_crm",
            "source_fields": [{"name": "customer_id", "field_type": "string", "required": True}],
            "target_fields": [{"name": "account_id", "field_type": "string", "required": True}],
        }
        assert sanitize_schema(base_schema).tenant_id == "acme-corp"

        for bad_key in ("__proto__", "constructor", "__class__", "$where"):
            poisoned = {**base_schema, bad_key: {"evil": True}}
            with pytest.raises(SanitizationError):
                sanitize_schema(poisoned)

    def test_blocks_duplicate_schema_fields(self) -> None:
        dup_schema = {
            "tenant_id": "acme-corp",
            "source_name": "hubspot",
            "target_name": "snowflake",
            "source_fields": [
                {"name": "email", "field_type": "string"},
                {"name": "email", "field_type": "string"},
            ],
            "target_fields": [{"name": "contact_email", "field_type": "string"}],
        }
        with pytest.raises(SanitizationError):
            sanitize_schema(dup_schema)

    def test_blocks_payload_depth_bomb_and_oversized_payload(self) -> None:
        nested: dict[str, object] = {"leaf": 1}
        for _ in range(20):
            nested = {"child": nested}
        with pytest.raises(SanitizationError, match="depth"):
            sanitize_payload(nested)

        huge = {"blob": "x" * 300_000}
        with pytest.raises(SanitizationError, match="size"):
            sanitize_payload(huge)

    def test_blocks_payload_nan_forbidden_keys_null_bytes_and_subclasses(self) -> None:
        with pytest.raises(SanitizationError):
            sanitize_payload({"amount": float("nan")})
        with pytest.raises(SanitizationError):
            sanitize_payload({"amount": float("inf")})
        with pytest.raises(SanitizationError):
            sanitize_payload({"nested": {"__proto__": {"admin": True}}})
        with pytest.raises(SanitizationError):
            sanitize_payload({"nested": {"$where": "this.x == 1"}})
        with pytest.raises(SanitizationError):
            sanitize_payload({"name": "alice\x00admin"})

        class EvilStr(str):
            pass

        with pytest.raises(SanitizationError):
            sanitize_payload({"name": EvilStr("alice")})

    def test_accepts_clean_international_utf8_payload(self) -> None:
        clean = sanitize_payload({"company": "Müller GmbH", "city": "São Paulo", "active": True})
        assert clean == {"company": "Müller GmbH", "city": "São Paulo", "active": True}


# ---------------------------------------------------------------------------
# Layer 2: Static AST Security Gate Tests
# ---------------------------------------------------------------------------


class TestASTSecurityGate:
    @pytest.mark.parametrize(
        "malicious_code",
        [
            # Direct dangerous imports
            "import os\ndef transform(p):\n    return {'id': os.getpid()}",
            "import sys\ndef transform(p):\n    return {'v': sys.version}",
            "import subprocess\ndef transform(p):\n    return {'ok': subprocess.call(['id'])}",
            "import socket\ndef transform(p):\n    return {}",
            "import importlib\ndef transform(p):\n    return {}",
            "import pickle\ndef transform(p):\n    return {}",
            "import ctypes\ndef transform(p):\n    return {}",
            "from shutil import rmtree\ndef transform(p):\n    return {}",
            "from builtins import open\ndef transform(p):\n    return {}",
            # Third-party pydantic blocked from untrusted user scripts (runner-only)
            "import pydantic\ndef transform(p):\n    return {}",
            "from pydantic import BaseModel\ndef transform(p):\n    return {}",
            "from itertools import count\ndef transform(p):\n    return {}",
            # Aliased / relative / wildcard / private imports
            "import os as harmless\ndef transform(p):\n    return {'u': harmless.name}",
            "from . import secret\ndef transform(p):\n    return {}",
            "from math import *\ndef transform(p):\n    return {}",
            "from json import _default_encoder\ndef transform(p):\n    return {}",
            # Module gadget chaining (e.g., uuid exposes os internally in stdlib)
            "import uuid\ndef transform(p):\n    return {'x': uuid.os.name}",
            "import uuid\ndef transform(p):\n    m = uuid\n    return {'x': m.uuid4()}",
            # Dangerous builtins & reflection
            "def transform(p):\n    return {'x': eval('1+1')}",
            "def transform(p):\n    exec('x = 1')\n    return {}",
            "def transform(p):\n    return {'x': compile('1', '<x>', 'eval')}",
            "def transform(p):\n    return {'x': __import__('os').name}",
            "def transform(p):\n    return {'x': open('/etc/passwd').read()}",
            "def transform(p):\n    return {'x': getattr(p, '__class__')}",
            "def transform(p):\n    return {'x': globals()}",
            "def transform(p):\n    return {'x': locals()}",
            "def transform(p):\n    return {'x': vars(p)}",
            "def transform(p):\n    return {'x': dir(p)}",
            "def transform(p):\n    breakpoint()\n    return {}",
            "def transform(p):\n    return {'x': type('Exploit', (), {})}",
            # Classic Python dunder / class-hierarchy sandbox escapes
            "def transform(p):\n    return {'x': ().__class__.__bases__[0].__subclasses__()}",
            "def transform(p):\n    return {'x': transform.__globals__}",
            "def transform(p):\n    return {'x': transform.__code__}",
            "def transform(p):\n    return {'x': p.__dict__}",
            "def transform(p):\n    return {'x': f'{p.__class__}'}",
            # Format-string traversal escapes
            "def transform(p):\n    return {'x': '{0.__class__.__init__.__globals__}'.format(p)}",
            "def transform(p):\n    return {'x': '{p.__class__}'.format_map({'p': p})}",
            # Frame / generator reflection escapes
            "def transform(p):\n    g = (x for x in [1])\n    return {'x': g.gi_frame.f_builtins}",
            "def transform(p):\n    return {'x': str.mro()}",
            # Injection hidden inside type annotations or default args
            "def transform(p: eval('int')) -> dict:\n    return p",
            "def transform(p=eval('1')):\n    return {'p': p}",
            # Disallowed syntax constructs
            "class Exploit:\n    pass\ndef transform(p):\n    return {}",
            "def transform(p):\n    while True:\n        pass",
            "async def transform(p):\n    return p",
            "def transform(p):\n    global x\n    x = 1\n    return {}",
            "def transform(p):\n    del p['a']\n    return p",
            "def deco(f):\n    return f\n@deco\ndef transform(p):\n    return p",
            # Top-level side-effect execution
            "print('side effect')\ndef transform(p):\n    return p",
            # Builtin shadowing & bytes literals
            "def transform(p):\n    len = 5\n    return {'n': len}",
            "def transform(p):\n    return {'b': b'rawbytes'}",
        ],
    )
    def test_blocks_malicious_python_constructs(self, malicious_code: str) -> None:
        with pytest.raises(ASTSecurityError):
            validate_code(malicious_code)

    def test_blocks_oversized_or_deep_ast_and_missing_entrypoint(self) -> None:
        with pytest.raises(ASTSecurityError):
            validate_code("def wrong_name(p):\n    return p")

        with pytest.raises(ASTSecurityError):
            validate_code("def transform():\n    return {}")

        deep_expr = "1"
        for _ in range(40):
            deep_expr = f"[{deep_expr}]"
        with pytest.raises(ASTSecurityError, match="depth"):
            validate_code(f"def transform(p):\n    return {{'x': {deep_expr}}}")

        with pytest.raises(ASTSecurityError, match="size"):
            validate_code("def transform(p):\n    return {}\n" + ("# pad\n" * 10_000))

    def test_allows_legitimate_data_mapping_script(self) -> None:
        valid_script = '''
"""Normalize incoming CRM customer payload."""

from datetime import datetime, timezone
from decimal import Decimal
from functools import reduce
from itertools import chain
import re

EMAIL_RE = re.compile(r"^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$")

def normalize_email(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not EMAIL_RE.match(cleaned):
        raise ValueError("Invalid email")
    return cleaned

def transform(payload: dict) -> dict:
    amount = Decimal(str(payload.get("amount", "0.00")))
    extra_tags = list(chain(payload.get("tags", []), payload.get("extra_tags", [])))
    tags = [t.strip().lower() for t in extra_tags if isinstance(t, str)]
    score = reduce(lambda a, b: a + b, payload.get("scores", [0]), 0)
    return {
        "customer_id": str(payload["id"]),
        "email": normalize_email(payload["email"]),
        "amount_cents": int(amount * 100),
        "score": score,
        "tags": sorted(set(tags)),
        "ingested_at": datetime.now(timezone.utc).isoformat(),
    }
'''
        report = validate_code(valid_script)
        assert report.entrypoint == "transform"
        assert report.imported_modules == ("datetime", "decimal", "functools", "itertools", "re")
        assert report.node_count > 10


# ---------------------------------------------------------------------------
# Layer 3: Docker Sandbox Runner & Image Hardening Tests
# ---------------------------------------------------------------------------


class TestDockerSandboxRunner:
    def test_runner_refuses_untrusted_code_before_touching_docker(self) -> None:
        runner = DockerSandboxRunner()
        with patch("app.sandbox.docker_runner.subprocess.run") as mock_run:
            with pytest.raises(ASTSecurityError):
                runner.run_in_sandbox(
                    "import os\ndef transform(p):\n    return {'cwd': os.getcwd()}",
                    {"id": "1"},
                )
            mock_run.assert_not_called()

    def test_docker_cli_enforces_all_zero_trust_isolation_flags(self) -> None:
        runner = DockerSandboxRunner()
        cmd = runner.build_docker_command("syncforge-sbx-test123")

        assert cmd[:2] == ["docker", "run"]
        assert "--rm" in cmd
        assert "--init" in cmd
        assert "--interactive" in cmd
        assert "--network=none" in cmd
        assert "--read-only" in cmd
        assert "--cap-drop=ALL" in cmd
        assert "--security-opt=no-new-privileges:true" in cmd
        assert "--user=65532:65532" in cmd
        assert "--ipc=none" in cmd
        assert "-t" not in cmd
        assert "--tty" not in cmd

        joined = " ".join(cmd)
        assert "--tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m" in joined
        assert "--pids-limit 32" in joined
        assert "--memory 128m" in joined
        assert "--memory-swap 128m" in joined
        assert "--cpus 0.5" in joined
        assert "--ulimit nofile=64:64" in joined
        assert "--ulimit fsize=1048576:1048576" in joined
        assert "--ulimit core=0:0" in joined
        assert cmd[-1] == "syncforge-sandbox:latest"

    def test_runner_executes_and_parses_mocked_container_output(self) -> None:
        runner = DockerSandboxRunner()
        completed = MagicMock(
            returncode=0,
            stdout=json.dumps(
                {"success": True, "output": {"full_name": "Ada Lovelace"}, "stdout_log": ""}
            ).encode("utf-8"),
            stderr=b"",
        )
        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", return_value=completed) as mock_run,
        ):
            result = runner.run_in_sandbox(
                "def transform(p):\n    return {'full_name': p['first'] + ' ' + p['last']}",
                {"first": "Ada", "last": "Lovelace"},
            )

        assert result.success is True
        assert result.output == {"full_name": "Ada Lovelace"}
        assert result.container_id.startswith("syncforge-sbx-")
        mock_run.assert_called_once()

    def test_timeout_kills_and_force_removes_container(self) -> None:
        runner = DockerSandboxRunner()

        def side_effect(cmd, **kwargs):
            if cmd[1] == "run":
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", side_effect=side_effect) as mock_run,
        ):
            with pytest.raises(SandboxTimeoutError):
                runner.run_in_sandbox(
                    "def transform(p):\n    for idx in range(10**9):\n        pass\n    return p",
                    {"x": 1},
                    timeout_seconds=1.0,
                )

        assert mock_run.call_count == 2
        cleanup_cmd = mock_run.call_args_list[1].args[0]
        assert cleanup_cmd[:3] == ["docker", "rm", "-f"]
        assert cleanup_cmd[3].startswith("syncforge-sbx-")

    def test_handles_container_oom_and_docker_daemon_errors(self) -> None:
        runner = DockerSandboxRunner()
        oom_proc = MagicMock(returncode=137, stdout=b"", stderr=b"Killed")
        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", return_value=oom_proc),
        ):
            result = runner.run_in_sandbox("def transform(p):\n    return p", {"a": 1})
        assert result.success is False
        assert result.error_type == "ResourceLimitExceeded"

        daemon_err_proc = MagicMock(returncode=125, stdout=b"", stderr=b"image not found")
        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", return_value=daemon_err_proc),
        ):
            with pytest.raises(SandboxUnavailableError, match="exit 125"):
                runner.run_in_sandbox("def transform(p):\n    return p", {"a": 1})

        pipe_err_proc = MagicMock(
            returncode=1,
            stdout=b"",
            stderr=b"failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine",
        )
        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", return_value=pipe_err_proc),
        ):
            with pytest.raises(SandboxUnavailableError, match="exit 1"):
                runner.run_in_sandbox("def transform(p):\n    return p", {"a": 1})

    def test_raises_unavailable_when_docker_missing(self) -> None:
        runner = DockerSandboxRunner()
        with patch("app.sandbox.docker_runner.shutil.which", return_value=None):
            with pytest.raises(SandboxUnavailableError):
                runner.run_in_sandbox("def transform(p):\n    return p", {"a": 1})

    def test_dockerfile_contains_hardened_non_root_runtime_controls(self) -> None:
        dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
        assert "USER 65532:65532" in dockerfile_text
        assert "pip uninstall -y pip setuptools wheel" in dockerfile_text
        assert 'ENTRYPOINT ["/opt/venv/bin/python", "-I", "-B", "/app/runner.py"]' in dockerfile_text
        assert "_restricted_import" in dockerfile_text
        assert "_MODULE_PROXIES" in dockerfile_text
        assert "SandboxOutputEnvelope" in dockerfile_text

        marker = "RUN <<'EOF' cat > /app/runner.py\n"
        start_idx = dockerfile_text.index(marker) + len(marker)
        end_idx = dockerfile_text.index("\nEOF\n", start_idx)
        embedded_runner = dockerfile_text[start_idx:end_idx]
        parsed = ast.parse(embedded_runner)

        # Verify Layer 2 (ast_guard) and Layer 3b (container runner) share identical stdlib allowlists.
        runner_allowlist: dict[str, frozenset[str]] | None = None
        for node in parsed.body:
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "ALLOWED_MODULE_SYMBOLS"
                and isinstance(node.value, ast.Dict)
            ):
                runner_allowlist = {}
                for k_node, v_node in zip(node.value.keys, node.value.values):
                    assert isinstance(k_node, ast.Constant) and isinstance(k_node.value, str)
                    assert isinstance(v_node, ast.Call)
                    assert isinstance(v_node.args[0], ast.Set)
                    runner_allowlist[k_node.value] = frozenset(
                        elt.value for elt in v_node.args[0].elts if isinstance(elt, ast.Constant)
                    )
                break

        assert runner_allowlist == ALLOWED_MODULE_SYMBOLS
        assert "pydantic" not in ALLOWED_MODULE_SYMBOLS
        assert set(ALLOWED_MODULE_SYMBOLS.keys()) == {
            "collections",
            "csv",
            "datetime",
            "decimal",
            "functools",
            "itertools",
            "json",
            "math",
            "re",
            "typing",
            "unicodedata",
            "uuid",
        }


# ---------------------------------------------------------------------------
# FastAPI Endpoint Integration Tests
# ---------------------------------------------------------------------------


_TEST_CONNECTOR_SECRET = "security-gates-hmac-test-secret-012345"
_TEST_SCHEMA_FP = "a" * 64


def _make_endpoint_test_app(*, sandbox_image: str | None = None) -> object:
    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    kwargs: dict[str, object] = {
        "TEST_SANDBOX_ENABLED": True,
        "CONNECTOR_TOKEN_SECRET": _TEST_CONNECTOR_SECRET,
        "TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS": 100,
    }
    if sandbox_image is not None:
        kwargs["SANDBOX_IMAGE"] = sandbox_image
    return create_app(
        Settings(_env_file=None, **kwargs),
        redis_client=fake_redis,
    )


def _sign_test_code(code: str, entrypoint: str = "transform") -> str:
    return issue_connector_token(
        code=code,
        entrypoint=entrypoint,
        schema_fingerprint=_TEST_SCHEMA_FP,
        secret=_TEST_CONNECTOR_SECRET,
    )


class TestFastAPISandboxEndpoints:
    def teardown_method(self) -> None:
        app.dependency_overrides.clear()

    def test_health_endpoint(self) -> None:
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        mock_runner.is_docker_available.return_value = False
        app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner

        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["security_gates"] == {"sanitizer": "active", "ast_guard": "active"}
        assert body["docker_available"] is False
        assert "test_sandbox_enabled" in body

    def test_endpoint_blocks_ast_attack_before_invoking_runner(self) -> None:
        test_app = _make_endpoint_test_app()
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner

        code = "def transform(p):\n    return {'leak': ().__class__.__mro__}"
        client = TestClient(test_app)
        resp = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": _sign_test_code(code),
                "payload": {"id": 1},
            },
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["error_type"] == "ASTSecurityError"
        mock_runner.run_in_sandbox.assert_not_called()

    def test_endpoint_blocks_sanitization_attack_before_invoking_runner(self) -> None:
        test_app = _make_endpoint_test_app()
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner

        code = "def transform(p):\n    return p"
        client = TestClient(test_app)
        resp = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": _sign_test_code(code),
                "payload": {"__proto__": {"isAdmin": True}},
            },
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["error_type"] == "SanitizationError"
        mock_runner.run_in_sandbox.assert_not_called()

    def test_endpoint_rejects_unexpected_extra_fields(self) -> None:
        test_app = _make_endpoint_test_app()
        client = TestClient(test_app)
        code = "def transform(p):\n    return p"
        resp = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": _sign_test_code(code),
                "payload": {"a": 1},
                "unexpected_admin_flag": True,
            },
        )
        assert resp.status_code == 422

    def test_endpoint_executes_valid_script_successfully(self) -> None:
        test_app = _make_endpoint_test_app()
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        mock_runner.run_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={"email": "ada@example.com"},
            duration_ms=14.5,
            container_id="syncforge-sbx-abc123",
        )
        test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner

        code = "def transform(p):\n    return {'email': p['email'].strip().lower()}"
        client = TestClient(test_app)
        resp = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": _sign_test_code(code),
                "payload": {"email": " ADA@EXAMPLE.COM "},
                "schema_contract": {
                    "tenant_id": "acme-corp",
                    "source_name": "crm_in",
                    "target_name": "crm_out",
                    "source_fields": [{"name": "email", "field_type": "string", "required": True}],
                    "target_fields": [{"name": "email", "field_type": "string", "required": True}],
                },
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["sanitized"] is True
        assert body["ast_verified"] is True
        assert body["execution"]["output"] == {"email": "ada@example.com"}
        mock_runner.run_in_sandbox.assert_called_once()

    def test_endpoint_maps_timeout_and_unavailable_status_codes(self) -> None:
        test_app = _make_endpoint_test_app()
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner
        client = TestClient(test_app)
        code = "def transform(p):\n    return p"
        tok = _sign_test_code(code)

        mock_runner.run_in_sandbox.side_effect = SandboxTimeoutError("timed out")
        resp_timeout = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": tok, "payload": {"a": 1}},
        )
        assert resp_timeout.status_code == 408

        mock_runner.run_in_sandbox.side_effect = SandboxUnavailableError("no docker")
        resp_unavail = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": tok, "payload": {"a": 1}},
        )
        assert resp_unavail.status_code == 503


# ---------------------------------------------------------------------------
# Live Docker Container Integration Tests (requires running daemon + built image)
# ---------------------------------------------------------------------------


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


@pytest.mark.skipif(
    not _live_docker_ready(),
    reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
)
class TestLiveDockerSandbox:
    def teardown_method(self) -> None:
        app.dependency_overrides.clear()

    def test_live_end_to_end_fastapi_mapping_execution(self) -> None:
        docker_bin = shutil.which("docker")
        assert docker_bin is not None
        image_id = subprocess.run(
            [docker_bin, "image", "inspect", "syncforge-sandbox:latest", "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=True,
        ).stdout.strip()
        test_app = _make_endpoint_test_app(sandbox_image=image_id)
        client = TestClient(test_app)
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["docker_available"] is True
        assert health.json()["test_sandbox_enabled"] is True

        script = '''
from datetime import datetime, timezone
from decimal import Decimal
from functools import reduce
from itertools import chain
import re

EMAIL_RE = re.compile(r"^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$")

def transform(payload: dict) -> dict:
    print("processing customer", payload.get("id"))
    email = payload["email"].strip().lower()
    if not EMAIL_RE.match(email):
        raise ValueError("invalid email")
    amount_cents = int(Decimal(str(payload["amount"])) * 100)
    tags = sorted(set(t.strip().lower() for t in chain(payload["tags"], payload["extra_tags"])))
    total_score = reduce(lambda a, b: a + b, payload["scores"], 0)
    return {
        "id": str(payload["id"]),
        "email": email,
        "amount_cents": amount_cents,
        "tags": tags,
        "total_score": total_score,
        "ts_year": datetime(2026, 1, 1, tzinfo=timezone.utc).year,
    }
'''
        resp = client.post(
            "/test-sandbox",
            json={
                "code": script,
                "connector_token": _sign_test_code(script),
                "payload": {
                    "id": 42,
                    "email": "  Ada.Lovelace@Example.COM ",
                    "amount": "19.95",
                    "tags": ["b2b", "enterprise "],
                    "extra_tags": ["B2B", "vip"],
                    "scores": [10, 20, 15],
                },
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["execution"]["success"] is True
        assert body["execution"]["output"] == {
            "id": "42",
            "email": "ada.lovelace@example.com",
            "amount_cents": 1995,
            "tags": ["b2b", "enterprise", "vip"],
            "total_score": 45,
            "ts_year": 2026,
        }
        assert "processing customer 42" in body["execution"]["stdout_log"]

    def test_live_container_rejects_non_dict_and_nan_output(self) -> None:
        runner = DockerSandboxRunner()

        non_dict_res = runner.run_in_sandbox(
            "def transform(p):\n    return ['not', 'a', 'dict']",
            {"a": 1},
        )
        assert non_dict_res.success is False
        assert non_dict_res.error_type == "TypeError"

        nan_res = runner.run_in_sandbox(
            "import math\ndef transform(p):\n    return {'bad': float('nan')}",
            {"a": 1},
        )
        assert nan_res.success is False
        assert nan_res.error_type == "ValidationError"

    def test_live_container_timeout_terminates_and_removes_container(self) -> None:
        runner = DockerSandboxRunner()
        with pytest.raises(SandboxTimeoutError):
            runner.run_in_sandbox(
                "def transform(p):\n    for idx in range(10**9):\n        pass\n    return p",
                {"a": 1},
                timeout_seconds=1.0,
            )

        docker_bin = shutil.which("docker")
        assert docker_bin is not None
        ps_proc = subprocess.run(
            [docker_bin, "ps", "-a", "--filter", "name=syncforge-sbx-", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=True,
        )
        assert ps_proc.stdout.strip() == ""

    def test_live_container_blocks_escapes_even_if_ast_guard_bypassed(self) -> None:
        runner = DockerSandboxRunner()
        docker_bin = shutil.which("docker")
        assert docker_bin is not None

        bypass_payloads = [
            ("import os\ndef transform(p):\n    return {'uid': os.getuid()}", "ImportError"),
            ("import pydantic\ndef transform(p):\n    return {}", "ImportError"),
            ("import uuid\ndef transform(p):\n    return {'os': str(uuid.os)}", "AttributeError"),
            ("def transform(p):\n    return {'f': open('/etc/passwd').read()}", "NameError"),
        ]
        for idx, (code, expected_err) in enumerate(bypass_payloads):
            cmd = runner.build_docker_command(f"syncforge-bypass-test-{idx}", docker_bin=docker_bin)
            envelope = json.dumps({"code": code, "payload": {}, "entrypoint": "transform"}).encode("utf-8")
            proc = subprocess.run(cmd, input=envelope, capture_output=True, timeout=10.0, check=False)
            assert proc.returncode == 0
            parsed = json.loads(proc.stdout.decode("utf-8"))
            assert parsed["success"] is False
            assert parsed["error_type"] == expected_err

        # Also verify container runs as UID 65532 with read-only rootfs and no network.
        probe_cmd = [
            docker_bin,
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user=65532:65532",
            "--entrypoint",
            "/opt/venv/bin/python",
            "syncforge-sandbox:latest",
            "-I",
            "-B",
            "-c",
            "import os; print(os.getuid())",
        ]
        probe = subprocess.run(probe_cmd, capture_output=True, text=True, timeout=10.0, check=True)
        assert probe.stdout.strip() == "65532"
