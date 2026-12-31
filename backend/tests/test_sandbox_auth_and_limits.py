"""Security, signed-token, feature-flag, kill-switch, and 50-thread concurrency tests for /test-sandbox."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import threading
import time
from typing import Any
from unittest.mock import MagicMock

import fakeredis
from fastapi.testclient import TestClient
import pytest

from app.agents.cache import compute_pipeline_fingerprint
from app.agents.prompts import extract_structural_profile
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.main import (
    ConnectorSynthesisPipeline,
    create_app,
    get_sandbox_runner,
    get_synthesis_pipeline,
)
from app.redis_store import GlobalSpendGuard
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.sandbox.remote_client import RemoteSandboxClient
from app.sandbox_runner_service import create_runner_app
from app.security.connector_token import (
    ConnectorTokenError,
    issue_connector_token,
    verify_connector_token,
)
from tests.test_preflight_and_cache import (
    VALID_TEMPLATE_BODY,
    _simple_mapping_plan_json,
    _simple_source_schema,
    _simple_target_schema,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_APP_DIR = REPO_ROOT / "backend" / "app"

_SECRET_V1 = "test-hmac-secret-v1-9f8e7d6c5b4a3210"
_SECRET_V2 = "rotated-hmac-secret-v2-0123456789abcdef"


class _DualPhaseLLM:
    def invoke(self, messages: list[Any]) -> Any:
        prompt_text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        is_code_step = "mapping_plan" in prompt_text or "sandbox_helpers_api" in prompt_text
        content = VALID_TEMPLATE_BODY if is_code_step else _simple_mapping_plan_json()
        return type(
            "_Reply",
            (),
            {
                "content": content,
                "usage_metadata": {
                    "input_tokens": 90,
                    "output_tokens": 35,
                    "total_tokens": 125,
                },
            },
        )()


def _sample_generate_payload() -> dict[str, Any]:
    return {
        "tenant_id": "acme-auth",
        "source_name": "erp_csv",
        "target_name": "canonical_ledger",
        "source_schema": _simple_source_schema(),
        "target_schema": _simple_target_schema(),
        "sample_rows": [
            {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
            {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
        ],
    }


def _mock_generate_runner() -> MagicMock:
    runner = MagicMock(spec=DockerSandboxRunner)
    runner.is_docker_available.return_value = True
    runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
        success=True,
        output={
            "rows": [
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ],
            "flags": [],
        },
        duration_ms=7.0,
        container_id="syncforge-sbx-gen",
    )
    runner.run_in_sandbox.return_value = SandboxExecutionResult(
        success=True,
        output={"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
        duration_ms=4.0,
        container_id="syncforge-sbx-play",
    )
    return runner


def _make_playground_app(
    *,
    redis_client: Any | None = None,
    runner: Any | None = None,
    **setting_overrides: Any,
) -> tuple[Any, Any, MagicMock]:
    fake_redis = redis_client if redis_client is not None else fakeredis.FakeRedis(decode_responses=True)
    defaults: dict[str, Any] = {
        "_env_file": None,
        "APP_ENV": "production",
        "TEST_SANDBOX_ENABLED": True,
        "CONNECTOR_TOKEN_SECRET": _SECRET_V1,
        "CONNECTOR_TOKEN_TTL_SECONDS": 7200,
        "TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS": 5,
        "TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS": 60,
        "TEST_SANDBOX_MAX_CONCURRENCY": 4,
        "TEST_SANDBOX_MAX_CLIENT_CONCURRENCY": 1,
        "TEST_SANDBOX_MAX_BODY_BYTES": 65_536,
        "TEST_SANDBOX_MAX_ROWS": 20,
        "GENERATION_ENABLED": True,
        "REDIS_FAIL_CLOSED": True,
    }
    defaults.update(setting_overrides)
    settings = Settings(**defaults)
    test_app = create_app(settings, redis_client=fake_redis)
    mock_runner = runner if runner is not None else _mock_generate_runner()
    test_app.dependency_overrides[get_sandbox_runner] = lambda: mock_runner
    return test_app, fake_redis, mock_runner


# ---------------------------------------------------------------------------
# 1. Feature Flag & Health Readiness
# ---------------------------------------------------------------------------


class TestFeatureFlagAndDefaults:
    def test_production_defaults_flag_off_and_dev_defaults_flag_on(self) -> None:
        prod_settings = Settings(_env_file=None)
        assert prod_settings.app_env == "production"
        assert prod_settings.test_sandbox_enabled is False

        dev_settings = Settings(_env_file=None, APP_ENV="development")
        assert dev_settings.test_sandbox_enabled is True

        explicit_off = Settings(_env_file=None, APP_ENV="development", TEST_SANDBOX_ENABLED=False)
        assert explicit_off.test_sandbox_enabled is False

    def test_flag_off_returns_404_and_health_reports_flag_state(self) -> None:
        disabled_app, _redis, mock_runner = _make_playground_app(TEST_SANDBOX_ENABLED=False)
        client = TestClient(disabled_app)

        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["test_sandbox_enabled"] is False

        code = "def transform(p):\n    return p"
        valid_tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint="a" * 64,
            secret=_SECRET_V1,
        )
        # Even with valid token or completely malformed JSON, flag-off returns 404 immediately
        resp1 = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": valid_tok, "payload": {"id": 1}},
        )
        assert resp1.status_code == 404
        resp2 = client.post("/test-sandbox", content=b"{not-json")
        assert resp2.status_code == 404
        mock_runner.run_in_sandbox.assert_not_called()

        enabled_app, _redis2, _runner2 = _make_playground_app(TEST_SANDBOX_ENABLED=True)
        health_on = TestClient(enabled_app).get("/health")
        assert health_on.status_code == 200
        assert health_on.json()["test_sandbox_enabled"] is True


# ---------------------------------------------------------------------------
# 2. Signed Connector Token Lifecycle & Fail-Closed Rejection
# ---------------------------------------------------------------------------


class TestSignedConnectorTokens:
    def test_generate_mints_signed_token_verified_by_test_sandbox_and_never_on_failed_run(
        self,
    ) -> None:
        test_app, fake_redis, mock_runner = _make_playground_app()
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=mock_runner,
            llm=_DualPhaseLLM(),
            settings=test_app.state.settings,
            redis_client=fake_redis,
        )
        test_app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(test_app)

        gen_resp = client.post("/api/v1/connectors/generate", json=_sample_generate_payload())
        assert gen_resp.status_code == 200
        body = gen_resp.json()
        assert body["status"] in ("verified", "verified_with_flags")
        assert body["schema_fingerprint"]
        assert body["connector_token"]

        # Valid generated code + issued token executes cleanly on /test-sandbox
        sbx_resp = client.post(
            "/test-sandbox",
            json={
                "code": body["generated_code"],
                "connector_token": body["connector_token"],
                "payload": {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                "entrypoint": body["entrypoint"],
            },
        )
        assert sbx_resp.status_code == 200
        assert sbx_resp.json()["status"] == "completed"
        mock_runner.run_in_sandbox.assert_called_once()

        # Failed synthesis run must NOT return a connector_token
        bad_llm = MagicMock()
        bad_llm.invoke.side_effect = [
            type("_R", (), {"content": _simple_mapping_plan_json(), "usage_metadata": {}})(),
            type("_R", (), {"content": "import os\ndef transform(rows, h):\n    return {}", "usage_metadata": {}})(),
            type("_R", (), {"content": "import os\ndef transform(rows, h):\n    return {}", "usage_metadata": {}})(),
            type("_R", (), {"content": "import os\ndef transform(rows, h):\n    return {}", "usage_metadata": {}})(),
        ]
        failed_pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=mock_runner,
            llm=bad_llm,
            settings=test_app.state.settings,
            redis_client=fakeredis.FakeRedis(decode_responses=True),
        )
        failed_res = failed_pipeline.run(
            ConnectorGenerateRequest.model_validate(_sample_generate_payload())
        )
        assert failed_res.status == "failed"
        assert failed_res.connector_token is None

    def test_no_token_tampered_code_expired_and_secret_rotation_all_return_403(self) -> None:
        test_app, _redis, mock_runner = _make_playground_app()
        client = TestClient(test_app)

        code = "def transform(p):\n    return {'id': p.get('id')}"
        fp = compute_pipeline_fingerprint(
            extract_structural_profile([{"id": "1"}]),
            [{"name": "id", "field_type": "string", "required": True}],
        )
        valid_tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint=fp,
            secret=_SECRET_V1,
        )

        # 1. No token (missing field, null, empty) -> 403
        for extra in [{}, {"connector_token": None}, {"connector_token": "   "}]:
            resp = client.post(
                "/test-sandbox",
                json={"code": code, "payload": {"id": "1"}, **extra},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["error_type"] == "ConnectorTokenError"

        # 2. Tampered code -> 403
        tampered_resp = client.post(
            "/test-sandbox",
            json={
                "code": "def transform(p):\n    return {'id': 'hacked'}",
                "connector_token": valid_tok,
                "payload": {"id": "1"},
            },
        )
        assert tampered_resp.status_code == 403
        assert tampered_resp.json()["detail"]["reason"] == "code_hash_mismatch"

        # 3. Entrypoint mismatch -> 403
        ep_resp = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": valid_tok,
                "payload": {"id": "1"},
                "entrypoint": "other_fn",
            },
        )
        assert ep_resp.status_code == 403
        assert ep_resp.json()["detail"]["reason"] == "entrypoint_mismatch"

        # 4. Expired token (past default 2h TTL) -> 403
        expired_tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint=fp,
            secret=_SECRET_V1,
            ttl_seconds=7200,
            now=time.time() - 8000,
        )
        exp_resp = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": expired_tok, "payload": {"id": "1"}},
        )
        assert exp_resp.status_code == 403
        assert exp_resp.json()["detail"]["reason"] == "token_expired"

        # 5. Unconfigured secret fails closed with 403
        unconf_app, _r2, unconf_runner = _make_playground_app(CONNECTOR_TOKEN_SECRET=None)
        unconf_resp = TestClient(unconf_app).post(
            "/test-sandbox",
            json={"code": code, "connector_token": valid_tok, "payload": {"id": "1"}},
        )
        assert unconf_resp.status_code == 403
        assert unconf_resp.json()["detail"]["reason"] == "secret_unconfigured"
        unconf_runner.run_in_sandbox.assert_not_called()

        # 6. Secret rotation invalidates old token -> 403; new token works -> 200
        rotated_app, _r3, rotated_runner = _make_playground_app(CONNECTOR_TOKEN_SECRET=_SECRET_V2)
        rotated_client = TestClient(rotated_app)
        old_tok_resp = rotated_client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": valid_tok, "payload": {"id": "1"}},
        )
        assert old_tok_resp.status_code == 403
        assert old_tok_resp.json()["detail"]["reason"] == "invalid_signature"
        rotated_runner.run_in_sandbox.assert_not_called()

        new_tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint=fp,
            secret=_SECRET_V2,
        )
        new_tok_resp = rotated_client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": new_tok, "payload": {"id": "1"}},
        )
        assert new_tok_resp.status_code == 200
        rotated_runner.run_in_sandbox.assert_called_once()
        mock_runner.run_in_sandbox.assert_not_called()


# ---------------------------------------------------------------------------
# 3. Body/Row Caps, Kill-Switch, Separate Bucket & 50-Request Concurrency
# ---------------------------------------------------------------------------


class TestEndpointControlsAndConcurrency:
    def test_body_limit_row_limit_kill_switch_and_separate_rate_bucket(self) -> None:
        test_app, fake_redis, mock_runner = _make_playground_app(
            TEST_SANDBOX_MAX_BODY_BYTES=1536,
            TEST_SANDBOX_MAX_ROWS=3,
            TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=2,
            RATE_LIMIT_MAX_REQUESTS=5,
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=mock_runner,
            llm=_DualPhaseLLM(),
            settings=test_app.state.settings,
            redis_client=fake_redis,
        )
        test_app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(test_app)

        code = "def transform(p):\n    return p"
        tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint="b" * 64,
            secret=_SECRET_V1,
        )

        # Oversized body -> 413
        oversized = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": tok, "payload": {"blob": "x" * 2048}},
        )
        assert oversized.status_code == 413

        # Row-count limit -> 422
        too_many_rows = client.post(
            "/test-sandbox",
            json={
                "code": code,
                "connector_token": tok,
                "rows": [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}],
            },
        )
        assert too_many_rows.status_code == 422
        assert too_many_rows.json()["detail"]["error_type"] == "RowLimitExceeded"

        # Exhaust /test-sandbox rate limit (2 requests), then verify /generate still works (separate bucket)
        for _ in range(2):
            ok = client.post(
                "/test-sandbox",
                json={"code": code, "connector_token": tok, "payload": {"id": 1}},
            )
            assert ok.status_code == 200
        limited = client.post(
            "/test-sandbox",
            json={"code": code, "connector_token": tok, "payload": {"id": 1}},
        )
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) >= 1

        gen_ok = client.post("/api/v1/connectors/generate", json=_sample_generate_payload())
        assert gen_ok.status_code == 200

        # GENERATION_ENABLED=false disables /test-sandbox via GlobalSpendGuard kill-switch -> 503
        disabled_gen_app, _r2, disabled_runner = _make_playground_app(
            GENERATION_ENABLED=False,
        )
        ks_resp = TestClient(disabled_gen_app).post(
            "/test-sandbox",
            json={"code": code, "connector_token": tok, "payload": {"id": 1}},
        )
        assert ks_resp.status_code == 503
        assert ks_resp.json()["detail"]["error_type"] == "GenerationDisabled"
        disabled_runner.run_in_sandbox.assert_not_called()

    def test_50_parallel_requests_enforce_per_client_cap_global_cap_and_rate_limit(self) -> None:
        code = "def transform(p):\n    return {'id': p.get('id')}"
        tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint="c" * 64,
            secret=_SECRET_V1,
        )

        # Part A: Single client IP sending 50 parallel requests -> strict rate limit + cap=1, no deadlock
        rate_app, rate_redis, _ = _make_playground_app(
            TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=6,
            TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS=60,
            TEST_SANDBOX_MAX_CONCURRENCY=4,
            TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=1,
        )
        client_a = TestClient(rate_app)

        def _hit_single(_idx: int) -> tuple[int, str | None]:
            r = client_a.post(
                "/test-sandbox",
                json={"code": code, "connector_token": tok, "payload": {"id": _idx}},
            )
            return r.status_code, r.headers.get("Retry-After")

        with ThreadPoolExecutor(max_workers=25) as pool:
            results_a = list(pool.map(_hit_single, range(50)))

        codes_a = [s for s, _ in results_a]
        assert codes_a.count(200) <= 6
        assert codes_a.count(200) >= 1
        assert codes_a.count(429) == 50 - codes_a.count(200)
        assert all(ra is not None and int(ra) >= 1 for s, ra in results_a if s == 429)
        assert rate_redis.zcard("syncforge:test_sandbox:concurrency:global") == 0

    def test_50_parallel_distinct_ips_enforce_global_cap_without_waiting(self) -> None:
        code = "def transform(p):\n    return {'id': p.get('id')}"
        tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint="d" * 64,
            secret=_SECRET_V1,
        )

        lock = threading.Lock()
        active = 0
        peak = 0
        slots_filled = threading.Event()
        release = threading.Event()

        def _slow_runner(*_args: Any, **_kwargs: Any) -> SandboxExecutionResult:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                if active >= 4:
                    slots_filled.set()
            release.wait(timeout=5.0)
            with lock:
                active -= 1
            return SandboxExecutionResult(
                success=True,
                output={"id": "ok"},
                duration_ms=10.0,
                container_id="syncforge-sbx-global-cap",
            )

        slow_runner = MagicMock(spec=DockerSandboxRunner)
        slow_runner.is_docker_available.return_value = True
        slow_runner.run_in_sandbox.side_effect = _slow_runner

        conc_app, conc_redis, _ = _make_playground_app(
            runner=slow_runner,
            TRUSTED_PROXY_IPS="127.0.0.1",
            TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=100,
            TEST_SANDBOX_MAX_CONCURRENCY=4,
            TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=1,
        )
        # Send requests with TestClient(base_url=..., client=("127.0.0.1", 50000)) so get_client_ip trusts XFF
        client = TestClient(conc_app, client=("127.0.0.1", 50000))

        def _send_with_ip(idx: int) -> tuple[int, str | None, str]:
            r = client.post(
                "/test-sandbox",
                headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
                json={"code": code, "connector_token": tok, "payload": {"id": idx}},
            )
            err_type = r.json().get("detail", {}).get("error_type", "") if r.status_code != 200 else ""
            return r.status_code, r.headers.get("Retry-After"), err_type

        with ThreadPoolExecutor(max_workers=25) as pool:
            # First saturate all 4 global slots
            initial_futs = [pool.submit(_send_with_ip, i) for i in range(4)]
            assert slots_filled.wait(timeout=3.0)
            # Fire 46 additional concurrent requests across distinct client IPs while slots are held
            burst_futs = [pool.submit(_send_with_ip, i) for i in range(4, 50)]
            burst_results = [f.result(timeout=3.0) for f in burst_futs]
            release.set()
            initial_results = [f.result(timeout=3.0) for f in initial_futs]

        assert peak == 4
        assert all(status == 200 for status, _, _ in initial_results)
        assert len(burst_results) == 46
        assert all(status == 429 for status, _, _ in burst_results)
        assert all(ra == "1" for _, ra, _ in burst_results)
        assert conc_redis.zcard("syncforge:test_sandbox:concurrency:global") == 0

    def test_runner_busy_non_waiting_propagates_429_with_retry_after(self) -> None:
        blocking_entered = threading.Event()
        blocking_release = threading.Event()

        def _busy_run(*_args: Any, **_kwargs: Any) -> SandboxExecutionResult:
            blocking_entered.set()
            blocking_release.wait(timeout=3.0)
            return SandboxExecutionResult(
                success=True,
                output={"ok": True},
                duration_ms=4.0,
                container_id="syncforge-sbx-busy",
            )

        mock_runner = MagicMock(spec=DockerSandboxRunner)
        mock_runner.image_name = "syncforge-sandbox@sha256:" + ("a" * 64)
        mock_runner.runtime = ""
        mock_runner.is_docker_available.return_value = True
        mock_runner.run_in_sandbox.side_effect = _busy_run

        runner_app = create_runner_app(
            Settings(
                _env_file=None,
                SANDBOX_RUNNER_TOKEN="runner-token-nonblocking",
                RUNNER_MAX_CONCURRENCY=1,
                RUNNER_QUEUE_TIMEOUT_SECONDS=0.0,
            ),
            runner=mock_runner,
        )
        # Call runner_app over TestClient inside RemoteSandboxClient to verify immediate non-waiting 429
        runner_client = TestClient(runner_app)
        remote = RemoteSandboxClient(
            base_url="http://testserver",
            token="runner-token-nonblocking",
            http_client=runner_client,
        )

        # Wrap RemoteSandboxClient in API app with global cap > 1 to observe RunnerBusy propagation
        api_app, _redis, _ = _make_playground_app(
            runner=remote,
            TEST_SANDBOX_MAX_CONCURRENCY=4,
            TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=4,
            TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=50,
        )
        api_client = TestClient(api_app, client=("127.0.0.1", 50000))
        code = "def transform(p):\n    return p"
        tok = issue_connector_token(
            code=code,
            entrypoint="transform",
            schema_fingerprint="e" * 64,
            secret=_SECRET_V1,
        )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                api_client.post,
                "/test-sandbox",
                headers={"X-Forwarded-For": "203.0.113.10"},
                json={"code": code, "connector_token": tok, "payload": {"x": 1}},
            )
            assert blocking_entered.wait(timeout=3.0)
            t0 = time.perf_counter()
            r2 = api_client.post(
                "/test-sandbox",
                headers={"X-Forwarded-For": "203.0.113.11"},
                json={"code": code, "connector_token": tok, "payload": {"x": 2}},
            )
            elapsed = time.perf_counter() - t0
            blocking_release.set()
            r1 = f1.result(timeout=3.0)

        assert r1.status_code == 200
        assert r2.status_code == 429
        assert r2.headers.get("Retry-After") == "1"
        assert r2.json()["detail"]["error_type"] == "RunnerBusy"
        assert elapsed < 0.75


# ---------------------------------------------------------------------------
# 4. Static Security Invariant: No App Path Executes Unverified Caller Code
# ---------------------------------------------------------------------------


class TestNoUnsignedCodeExecutionPath:
    def test_no_code_path_in_backend_executes_client_supplied_code_without_token(self) -> None:
        # 1. Verify sandbox execution calls only exist in expected trusted modules
        callers: set[str] = set()
        for py_path in sorted(BACKEND_APP_DIR.rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in {
                    "run_in_sandbox",
                    "run_batch_in_sandbox",
                }:
                    rel = py_path.relative_to(BACKEND_APP_DIR).as_posix()
                    callers.add(rel)

        assert callers == {
            "agents/graph.py",
            "main.py",
            "sandbox_runner_service.py",
        }

        # 2. Verify every registered API route either takes no code or requires verify_connector_token
        api_app = create_app(Settings(_env_file=None, REDIS_FAIL_CLOSED=False))
        route_paths = {getattr(route, "path", "") for route in api_app.routes}
        assert "/test-sandbox" in route_paths
        assert "/api/v1/connectors/generate" in route_paths
        # No alias or secondary sandbox execution routes exist on the public API
        public_post_routes = {
            getattr(route, "path", "")
            for route in api_app.routes
            if "POST" in getattr(route, "methods", set())
        }
        assert public_post_routes == {"/test-sandbox", "/api/v1/connectors/generate"}

        # ConnectorGenerateRequest must never accept a 'code' field from callers
        assert "code" not in ConnectorGenerateRequest.model_fields

        # main.py must invoke verify_connector_token inside test_sandbox before any runner call
        main_src = (BACKEND_APP_DIR / "main.py").read_text(encoding="utf-8")
        verify_idx = main_src.index("verify_connector_token(")
        exec_idx = main_src.index("runner.run_batch_in_sandbox")
        assert verify_idx < exec_idx

        # 3. Verify token validator strictly rejects forged/missing tokens at module boundary
        with pytest.raises(ConnectorTokenError):
            verify_connector_token(
                token=None,
                code="def transform(p):\n    return p",
                entrypoint="transform",
                secret=_SECRET_V1,
            )
