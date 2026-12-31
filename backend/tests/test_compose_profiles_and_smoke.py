"""Tests for deterministic smoke LLM mode, 2GB/4GB memory sizing profiles, read_only mounts, and CI artifacts."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.security.llm_gateway import PiiLeakError
from tests.test_preflight_and_cache import _simple_source_schema, _simple_target_schema

REPO_ROOT = Path(__file__).resolve().parents[2]


def _parse_mib(limit_str: str) -> int:
    raw = str(limit_str).strip()
    if raw.endswith("}"):
        raw = raw.split(":-")[-1].rstrip("}")
    m = re.fullmatch(r"(\d+)\s*(m|mb|mib|g|gb|gib)", raw.lower())
    assert m is not None, f"Unparseable memory string: {limit_str}"
    val, unit = int(m.group(1)), m.group(2)
    return val * 1024 if unit.startswith("g") else val


class TestDeterministicSmokeLLMMode:
    def test_deterministic_mode_works_without_gemini_key_and_enforces_zero_pii(self) -> None:
        settings = Settings(
            _env_file=None,
            APP_ENV="production",
            LLM_MODE="deterministic",
            GEMINI_API_KEY=None,
            TEST_SANDBOX_ENABLED=True,
            CONNECTOR_TOKEN_SECRET="smoke-hmac-secret-test-0123456789",
            REDIS_FAIL_CLOSED=False,
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={
                "rows": [
                    {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                    {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
                ],
                "flags": [],
            },
            duration_ms=5.0,
            container_id="syncforge-sbx-det",
        )
        pipeline = ConnectorSynthesisPipeline(sandbox_runner=runner, settings=settings)

        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "smoke-tenant",
                "source_name": "erp_csv",
                "target_name": "canonical_ledger",
                "source_schema": _simple_source_schema(),
                "target_schema": _simple_target_schema(),
                "sample_rows": [
                    {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                    {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
                ],
            }
        )
        resp = pipeline.run(req)
        assert resp.status == "verified"
        assert resp.connector_token is not None
        assert resp.generated_code

        # Even in deterministic mode, sending a raw PII value in metadata hits ValueCanaryIndex and aborts
        pii_req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "smoke-tenant",
                "source_name": "erp_csv",
                "target_name": "canonical_ledger",
                "source_schema": _simple_source_schema(),
                "target_schema": [
                    {
                        "name": "id",
                        "field_type": "string",
                        "required": True,
                        "description": "Contains leaked raw value Muskan Kesarwani inside prompt",
                    },
                    *_simple_target_schema()[1:],
                ],
                "sample_rows": [
                    {"id": "000001", "joined": "2024-01-05", "amount": "12.50", "note": "Muskan Kesarwani"},
                ],
            }
        )
        pipeline_fresh = ConnectorSynthesisPipeline(sandbox_runner=runner, settings=settings)
        with pytest.raises(PiiLeakError):
            pipeline_fresh.run(pii_req)


class TestProductionComposeMemoryAndReadOnly:
    def test_default_2gb_profile_fits_under_2gb_with_read_only_tmpfs_and_optional_env(self) -> None:
        compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
        )
        services = compose["services"]

        # Verify default 2GB memory limits sum cleanly with RUNNER_MAX_CONCURRENCY=2 * 128 MiB sandboxes
        caddy_mem = _parse_mib(services["caddy"]["mem_limit"])
        api_mem = _parse_mib(services["api"]["mem_limit"])
        runner_mem = _parse_mib(services["sandbox-runner"]["mem_limit"])
        proxy_mem = _parse_mib(services["docker-socket-proxy"]["mem_limit"])
        redis_mem = _parse_mib(services["redis"]["mem_limit"])

        runner_conc_raw = str(services["sandbox-runner"]["environment"]["RUNNER_MAX_CONCURRENCY"])
        runner_conc = int(runner_conc_raw.split(":-")[-1].rstrip("}"))
        assert runner_conc == 2

        worst_case_mib = caddy_mem + api_mem + runner_mem + proxy_mem + redis_mem + (runner_conc * 128)
        assert worst_case_mib <= 1200, f"2GB profile exceeds safe budget: {worst_case_mib} MiB"

        # Verify read_only rootfs containers declare writable /tmp tmpfs & temp env pointers
        for svc_name in ("api", "sandbox-runner"):
            cfg = services[svc_name]
            assert cfg["read_only"] is True
            tmpfs_entries = [str(x) for x in cfg.get("tmpfs", [])]
            assert any(entry.startswith("/tmp:") for entry in tmpfs_entries), svc_name
            env = cfg["environment"]
            assert env.get("HOME") == "/tmp"
            assert env.get("TMPDIR") == "/tmp"

        assert services["api"]["environment"].get("XDG_CACHE_HOME") == "/tmp/.cache"
        assert services["api"]["environment"].get("PYTHONPYCACHEPREFIX") == "/tmp/__pycache__"
        # LLM_MODE defaults to production gemini cleanly
        assert str(services["api"]["environment"]["LLM_MODE"]).endswith(":-gemini}")

        # Backend env_file supports optional overrides without requiring a local backend/.env in CI
        env_files = services["api"]["env_file"]
        assert isinstance(env_files, list) and env_files[0]["required"] is False

    def test_smoke_script_load_test_and_ci_job_present(self) -> None:
        smoke_sh = (REPO_ROOT / "scripts" / "smoke_prod.sh").read_bytes()
        assert b"\r\n" not in smoke_sh, "scripts/smoke_prod.sh must use LF line endings"
        smoke_text = smoke_sh.decode("utf-8")
        assert "01_mixed_dates_currency.csv" in smoke_text
        assert "/test-sandbox" in smoke_text
        assert "restart api" in smoke_text

        load_sh = (REPO_ROOT / "loadtest" / "run_load_test.sh").read_bytes()
        assert b"\r\n" not in load_sh, "loadtest/run_load_test.sh must use LF line endings"
        k6_js = (REPO_ROOT / "loadtest" / "k6_smoke.js").read_text(encoding="utf-8")
        assert "vus:" in k6_js
        assert "duration:" in k6_js

        ci_yaml = yaml.safe_load(
            (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        assert "prod-smoke" in ci_yaml["jobs"]
        assert "scripts/smoke_prod.sh" in str(ci_yaml["jobs"]["prod-smoke"])

        runner_df = (REPO_ROOT / "backend" / "Dockerfile.runner").read_text(encoding="utf-8")
        assert "app/security/connector_token.py" in runner_df
        assert "if TYPE_CHECKING" in (REPO_ROOT / "backend" / "app" / "sandbox" / "__init__.py").read_text(
            encoding="utf-8"
        )

        # Verify syncforge_internal reserves dynamic IP range away from static caddy IP 172.28.0.2
        compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
        )
        ipam_cfg = compose["networks"]["syncforge_internal"]["ipam"]["config"][0]
        assert ipam_cfg.get("ip_range") == "172.28.0.128/25"

    def test_load_test_env_fits_settings_bounds_and_generate_propagates_busy_429(self) -> None:
        from fastapi.testclient import TestClient
        from app.config import Settings
        from app.main import create_app, get_sandbox_runner
        from app.sandbox.docker_runner import SandboxBusyError

        load_sh_text = (REPO_ROOT / "loadtest" / "run_load_test.sh").read_text(encoding="utf-8")
        env_values: dict[str, str] = {}
        in_root_env = False
        for raw_line in load_sh_text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith('cat > "$TMP_DIR/root.env"'):
                in_root_env = True
                continue
            if in_root_env and stripped == "EOF":
                break
            if in_root_env and "=" in stripped:
                k, v = stripped.split("=", 1)
                if not v.startswith("$"):
                    env_values[k] = v

        parsed_settings = Settings(_env_file=None, **env_values)
        assert parsed_settings.rate_limit_max_requests == 1000
        assert parsed_settings.test_sandbox_max_client_concurrency == 16

        class BusyRunner:
            def is_docker_available(self) -> bool:
                return True

            def run_in_sandbox(self, *args, **kwargs):
                raise SandboxBusyError("Runner busy", retry_after_seconds=3)

            def run_batch_in_sandbox(self, *args, **kwargs):
                raise SandboxBusyError("Runner busy", retry_after_seconds=3)

        import fakeredis
        fake_redis = fakeredis.FakeStrictRedis(decode_responses=True)
        app = create_app(
            settings=Settings(
                _env_file=None,
                LLM_MODE="deterministic",
                RATE_LIMIT_MAX_REQUESTS=100,
                FREE_DAILY_GENERATION_LIMIT=100,
            ),
            redis_client=fake_redis,
        )
        app.dependency_overrides[get_sandbox_runner] = lambda: BusyRunner()
        client = TestClient(app)
        res = client.post(
            "/api/v1/connectors/generate",
            json={
                "tenant_id": "smoke-tenant",
                "source_name": "erp_csv",
                "target_name": "canonical_ledger",
                "source_schema": _simple_source_schema(),
                "target_schema": _simple_target_schema(),
                "sample_rows": [
                    {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                    {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
                ],
            },
        )
        assert res.status_code == 429, res.text
        assert res.headers.get("Retry-After") == "3"
        assert res.json()["detail"]["error_type"] == "RunnerBusy"
