"""Tests for Redis-backed rate limits, daily quota, verified code cache, spend cap,
structured telemetry, 100-thread concurrency, API restarts, and live redis:7-alpine.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import shutil
import socket
import subprocess
import time
from typing import Any
from unittest.mock import MagicMock

import fakeredis
from fastapi.testclient import TestClient
import pytest
import redis
from redis.exceptions import ConnectionError as RedisConnectionError, ResponseError

from app.agents.cache import VerifiedCodeCache, compute_pipeline_fingerprint
from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import extract_structural_profile
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.main import (
    DailyFreeQuotaGuard,
    SlidingWindowRateLimiter,
    create_app,
)
from app.redis_store import GlobalSpendGuard, RedisUnavailableError
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.security.llm_gateway import TokenBudgetExceededError
from tests.test_preflight_and_cache import (
    TokenTrackingLLM,
    VALID_TEMPLATE_BODY,
    _simple_mapping_plan_json,
    _simple_source_schema,
    _simple_target_schema,
)


def _live_docker_ready() -> bool:
    if not DockerSandboxRunner.is_docker_available():
        return False
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    proc = subprocess.run(
        [docker_bin, "image", "inspect", "redis:7-alpine"],
        capture_output=True,
        timeout=5.0,
        check=False,
    )
    return proc.returncode == 0


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _simple_request_dict(
    *,
    sample_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "tenant_id": "tenant-redis",
        "source_name": "erp_csv",
        "target_name": "canonical_ledger",
        "source_schema": _simple_source_schema(),
        "target_schema": _simple_target_schema(),
        "sample_rows": sample_rows
        or [
            {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
            {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
        ],
    }


def _mock_batch_runner(rows: list[dict[str, Any]] | None = None) -> MagicMock:
    runner = MagicMock(spec=DockerSandboxRunner)
    runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
        success=True,
        output={
            "rows": rows
            or [
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ],
            "flags": [],
        },
        duration_ms=6.0,
        container_id="syncforge-sbx-redis",
    )
    return runner


class _ThreadSafeDualPhaseLLM:
    """Thread-safe fake LLM returning mapping JSON or code based on prompt type."""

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
                    "input_tokens": 100,
                    "output_tokens": 40,
                    "total_tokens": 140,
                },
            },
        )()


# ---------------------------------------------------------------------------
# 1. Fail-Closed vs Fail-Open, TTL & Atomic Fallbacks
# ---------------------------------------------------------------------------


class TestRedisRateLimitAndQuotaFailClosed:
    def test_public_endpoint_fails_closed_when_redis_is_down_and_allows_fail_open_when_configured(
        self,
    ) -> None:
        class _DownRedis:
            def __getattr__(self, _name: str) -> Any:
                def _fail(*_args: Any, **_kwargs: Any) -> Any:
                    raise RedisConnectionError("connection refused")

                return _fail

            def register_script(self, *_args: Any, **_kwargs: Any) -> Any:
                return lambda **_kw: (_ for _ in ()).throw(
                    RedisConnectionError("connection refused")
                )

        # Default fail-closed (no client configured -> 503)
        no_redis_app = create_app(Settings(_env_file=None, REDIS_FAIL_CLOSED=True))
        resp_missing = TestClient(no_redis_app).post(
            "/api/v1/connectors/generate",
            json=_simple_request_dict(),
        )
        assert resp_missing.status_code == 503
        assert resp_missing.json()["detail"]["error_type"] == "RedisUnavailable"

        # Default fail-closed (Redis raises ConnectionError -> 503)
        down_app = create_app(
            Settings(_env_file=None, REDIS_FAIL_CLOSED=True),
            redis_client=_DownRedis(),
        )
        resp_down = TestClient(down_app).post(
            "/api/v1/connectors/generate",
            json=_simple_request_dict(),
        )
        assert resp_down.status_code == 503
        assert resp_down.json()["detail"]["error_type"] == "RedisUnavailable"

        # Opt-in fail-open allows request to synthesize even when Redis errors
        open_settings = Settings(_env_file=None, REDIS_FAIL_CLOSED=False)
        open_app = create_app(open_settings, redis_client=_DownRedis())
        llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 50, 20), (VALID_TEMPLATE_BODY, 60, 30)]
        )
        runner = _mock_batch_runner()
        from app.main import get_synthesis_pipeline

        open_app.dependency_overrides[get_synthesis_pipeline] = lambda: ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=open_settings,
            spend_guard=GlobalSpendGuard(
                settings=open_settings,
                redis_client=_DownRedis(),
                fail_closed=False,
            ),
            cache=VerifiedCodeCache(redis_client=_DownRedis()),
        )
        resp_open = TestClient(open_app).post(
            "/api/v1/connectors/generate",
            json=_simple_request_dict(),
        )
        assert resp_open.status_code == 200
        assert resp_open.json()["status"] == "verified"

    def test_daily_quota_ttl_is_bounded_to_next_utc_midnight(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        fixed_now = datetime(2026, 12, 20, 23, 0, 0, tzinfo=timezone.utc)
        guard = DailyFreeQuotaGuard(
            daily_limit=3,
            redis_client=fake_redis,
            now_utc_fn=lambda: fixed_now,
        )

        assert guard.consume("203.0.113.10") == (True, 2)
        key = guard.key_for("203.0.113.10")
        assert key == "syncforge:quota:203.0.113.10:2026-12-20"
        ttl = fake_redis.ttl(key)
        assert 3590 <= ttl <= 3600

        # Direct limit-hit verification on guard when Redis raises in fail_closed mode
        broken = DailyFreeQuotaGuard(daily_limit=3, redis_client=None, fail_closed=True)
        with pytest.raises(RedisUnavailableError):
            broken.consume("203.0.113.10")

    def test_sliding_window_watch_fallback_when_lua_eval_unsupported(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        now = 500.0
        limiter = SlidingWindowRateLimiter(
            max_requests=2,
            window_seconds=30,
            redis_client=fake_redis,
            clock=lambda: now,
        )

        def _no_eval(**_kwargs: Any) -> Any:
            raise ResponseError("ERR unknown command 'eval'")

        limiter._script = _no_eval
        assert limiter.check("client-a") == (True, 0)
        assert limiter.check("client-a") == (True, 0)
        allowed, retry_after = limiter.check("client-a")
        assert allowed is False
        assert retry_after == 30


# ---------------------------------------------------------------------------
# 2. Redis VerifiedCodeCache (TTL, Max Entries, Schema Version, Zero Raw Data)
# ---------------------------------------------------------------------------


class TestRedisVerifiedCodeCache:
    def test_cache_stores_schema_version_and_fingerprint_without_raw_data(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        cache = VerifiedCodeCache(
            redis_client=fake_redis,
            max_entries=16,
            ttl_seconds=3600,
            schema_version="v1",
        )
        llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 100, 40), (VALID_TEMPLATE_BODY, 110, 50)]
        )
        runner = _mock_batch_runner(
            rows=[
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ]
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, CACHE_TTL_SECONDS=3600, CACHE_SCHEMA_VERSION="v1"),
            cache=cache,
            redis_client=fake_redis,
        )
        req_dict = _simple_request_dict(
            sample_rows=[
                {
                    "id": "000001",
                    "joined": "2024-01-05",
                    "amount": "12.50",
                    "secret_note": "Muskan Kesarwani",
                },
                {
                    "id": "000002",
                    "joined": "2024-02-10",
                    "amount": "19.99",
                    "secret_note": "secret@acme.com",
                },
            ]
        )
        resp = pipeline.run(ConnectorGenerateRequest.model_validate(req_dict))
        assert resp.status == "verified"

        entry_keys = fake_redis.keys("syncforge:vcache:v1:entry:*")
        assert len(entry_keys) == 1
        ttl = fake_redis.ttl(entry_keys[0])
        assert 0 < ttl <= 3600

        raw_cached = fake_redis.get(entry_keys[0])
        assert raw_cached is not None
        parsed = json.loads(raw_cached)
        assert parsed["schema_version"] == "v1"
        assert len(parsed["fingerprint"]) == 64
        assert "generated_code" in parsed
        assert "mapping_plan" in parsed
        for sensitive in ("Muskan Kesarwani", "secret@acme.com", "2024-01-05", "19.99"):
            assert sensitive not in raw_cached

        with pytest.raises(ValueError, match="forbidden raw-data key"):
            cache.put(
                fingerprint="abc",
                mapping_plan={"sample_rows": [{"secret": "Muskan"}]},
                generated_code="def transform(r, h): return {'rows': [], 'flags': []}",
            )

    def test_cache_ttl_expiry_max_entries_eviction_and_schema_version_invalidation(
        self,
    ) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        cache = VerifiedCodeCache(
            redis_client=fake_redis,
            max_entries=2,
            ttl_seconds=120,
            schema_version="v1",
        )
        plan = json.loads(_simple_mapping_plan_json())
        cache.put(fingerprint="fp-1", mapping_plan=plan, generated_code="code-1")
        time.sleep(0.01)
        cache.put(fingerprint="fp-2", mapping_plan=plan, generated_code="code-2")
        time.sleep(0.01)
        cache.put(fingerprint="fp-3", mapping_plan=plan, generated_code="code-3")

        assert len(cache) == 2
        assert fake_redis.get("syncforge:vcache:v1:entry:fp-1") is None
        assert cache.get("fp-1") is None
        assert cache.get("fp-2") is not None
        assert cache.get("fp-3") is not None

        # Schema version bump does not serve v1 entries
        v2_cache = VerifiedCodeCache(
            redis_client=fake_redis,
            max_entries=2,
            ttl_seconds=120,
            schema_version="v2",
        )
        assert v2_cache.get("fp-2") is None

        # Short TTL expiry removes entry automatically
        short_cache = VerifiedCodeCache(
            redis_client=fake_redis,
            max_entries=4,
            ttl_seconds=1,
            schema_version="v3",
        )
        short_cache.put(fingerprint="fp-ttl", mapping_plan=plan, generated_code="code-ttl")
        assert len(short_cache) == 1
        time.sleep(1.2)
        assert short_cache.get("fp-ttl") is None
        assert len(short_cache) == 0

    def test_cache_hit_skips_llm_but_still_runs_preflight_ast_and_sandbox(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        cache = VerifiedCodeCache(redis_client=fake_redis, max_entries=8, ttl_seconds=60)
        llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 100, 40), (VALID_TEMPLATE_BODY, 110, 50)]
        )
        runner = _mock_batch_runner()
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            cache=cache,
            redis_client=fake_redis,
        )
        req1 = ConnectorGenerateRequest.model_validate(_simple_request_dict())
        r1 = pipeline.run(req1)
        assert r1.cache_hit is False
        assert len(llm.calls) == 2
        assert runner.run_batch_in_sandbox.call_count == 1

        req2 = ConnectorGenerateRequest.model_validate(
            _simple_request_dict(
                sample_rows=[
                    {"id": "000010", "joined": "2024-05-01", "amount": "45.00"},
                    {"id": "000011", "joined": "2024-06-02", "amount": "55.00"},
                ]
            )
        )
        r2 = pipeline.run(req2)
        assert r2.cache_hit is True
        assert len(llm.calls) == 2
        assert runner.run_batch_in_sandbox.call_count == 2

        # Tamper cached Redis code with banned import -> AST guard MUST still block on cache hit!
        fp = compute_pipeline_fingerprint(
            extract_structural_profile(req2.sample_rows),
            [item.model_dump() for item in req2.target_schema],
        )
        entry_key = f"syncforge:vcache:v1:entry:{fp}"
        tampered = json.loads(fake_redis.get(entry_key))
        tampered["generated_code"] = "import os\ndef transform(rows, h):\n    return {'rows': [], 'flags': []}"
        fake_redis.set(entry_key, json.dumps(tampered))

        llm_repair = TokenTrackingLLM([(VALID_TEMPLATE_BODY, 80, 30)])
        repaired_pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=llm_repair,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            cache=cache,
            redis_client=fake_redis,
        )
        r3 = repaired_pipeline.run(req2)
        assert r3.status == "verified"
        assert r3.attempt_history[0].stage == "ast_guard"
        assert r3.attempt_history[0].passed is False


# ---------------------------------------------------------------------------
# 3. Global Spend Cap, Kill Switch, Token Caps & Structured Telemetry Logs
# ---------------------------------------------------------------------------


class TestGlobalSpendCapKillSwitchAndTokens:
    def test_post_llm_cost_accumulates_in_redis_and_spend_cap_returns_503(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        # Set high unit price so a small test run crosses $0.005 cleanly
        pricing = json.dumps(
            {
                "gemini-2.5-flash": {
                    "input_per_1m_usd": "10.00",
                    "output_per_1m_usd": "20.00",
                },
                "default": {"input_per_1m_usd": "10.00", "output_per_1m_usd": "20.00"},
            }
        )
        settings = Settings(
            _env_file=None,
            DAILY_SPEND_CAP_USD=0.005,
            MODEL_PRICING_JSON=pricing,
            FREE_DAILY_GENERATION_LIMIT=50,
            RATE_LIMIT_MAX_REQUESTS=50,
        )
        app = create_app(settings, redis_client=fake_redis)
        # Call 1: map (100 in, 50 out = $0.0020) + code (200 in, 100 out = $0.0040) -> total $0.0060 >= $0.005
        llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 100, 50), (VALID_TEMPLATE_BODY, 200, 100)]
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=llm,
            settings=settings,
            redis_client=fake_redis,
        )
        from app.main import get_synthesis_pipeline

        app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(app)

        first = client.post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert first.status_code == 200

        spend_keys = fake_redis.keys("syncforge:spend:*")
        assert len(spend_keys) == 1
        assert 0 < fake_redis.ttl(spend_keys[0]) <= 86400
        assert pipeline.spend_guard.get_daily_spend_usd() == Decimal("0.006000000")

        # Next request blocked with HTTP 503 BEFORE burning quota or calling LLM
        second = client.post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert second.status_code == 503
        detail = second.json()["detail"]
        assert detail["error_type"] == "DailySpendCapExceeded"
        assert "00:00 UTC" in detail["message"]
        assert len(llm.calls) == 2

    def test_generation_kill_switch_returns_503(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        settings = Settings(_env_file=None, GENERATION_ENABLED=False)
        app = create_app(settings, redis_client=fake_redis)
        resp = TestClient(app).post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert resp.status_code == 503
        assert resp.json()["detail"]["error_type"] == "GenerationDisabled"
        assert len(fake_redis.keys("syncforge:quota:*")) == 0

    def test_per_request_and_per_run_token_caps(self) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)

        # 1. Per-request prompt token cap blocks before dispatching LLM
        tight_req_settings = Settings(_env_file=None, MAX_TOKENS_PER_REQUEST=100)
        tight_llm = TokenTrackingLLM([(_simple_mapping_plan_json(), 50, 20)])
        tight_pipe = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=tight_llm,
            settings=tight_req_settings,
            redis_client=fake_redis,
        )
        with pytest.raises(TokenBudgetExceededError, match="request token budget"):
            tight_pipe.run(ConnectorGenerateRequest.model_validate(_simple_request_dict()))
        assert len(tight_llm.calls) == 0

        # 2. Per-request output/total token cap records spend even when reply exceeds cap
        resp_cap_settings = Settings(
            _env_file=None,
            MAX_TOKENS_PER_REQUEST=3000,
            MAX_TOKENS_PER_RUN=20_000,
        )
        big_reply_llm = TokenTrackingLLM([(_simple_mapping_plan_json(), 1500, 2000)])
        big_app = create_app(resp_cap_settings, redis_client=fake_redis)
        from app.main import get_synthesis_pipeline

        big_pipe = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=big_reply_llm,
            settings=resp_cap_settings,
            redis_client=fake_redis,
        )
        big_app.dependency_overrides[get_synthesis_pipeline] = lambda: big_pipe
        blocked = TestClient(big_app).post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert blocked.status_code == 429
        assert blocked.json()["detail"]["error_type"] == "TokenBudgetExceeded"
        assert blocked.json()["detail"]["scope"] == "request"
        assert len(big_reply_llm.calls) == 1
        assert big_pipe.spend_guard.get_daily_spend_usd() > Decimal("0")

        # 3. Per-run cumulative cap across map + synthesis stops retries cleanly
        fake_redis_run = fakeredis.FakeRedis(decode_responses=True)
        run_cap_settings = Settings(
            _env_file=None,
            MAX_TOKENS_PER_REQUEST=5000,
            MAX_TOKENS_PER_RUN=3200,
        )
        multi_llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 1200, 600), (VALID_TEMPLATE_BODY, 1200, 600)]
        )
        run_pipe = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=multi_llm,
            settings=run_cap_settings,
            redis_client=fake_redis_run,
        )
        with pytest.raises(TokenBudgetExceededError, match="run token budget"):
            run_pipe.run(ConnectorGenerateRequest.model_validate(_simple_request_dict()))

    def test_structured_telemetry_logs_expose_spend_cache_hit_rate_and_quota_metrics(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        settings = Settings(
            _env_file=None,
            FREE_DAILY_GENERATION_LIMIT=2,
            RATE_LIMIT_MAX_REQUESTS=50,
            DAILY_SPEND_CAP_USD=5.0,
        )
        app = create_app(settings, redis_client=fake_redis)
        llm = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 120, 40), (VALID_TEMPLATE_BODY, 140, 60)]
        )
        from app.main import get_synthesis_pipeline

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=llm,
            settings=settings,
            redis_client=fake_redis,
        )
        app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(app)

        with caplog.at_level(logging.INFO, logger="syncforge.telemetry"):
            # Request 1: cache miss + LLM spend + quota 1/2
            assert client.post("/api/v1/connectors/generate", json=_simple_request_dict()).status_code == 200
            # Request 2: cache hit + zero spend + quota 2/2
            assert client.post("/api/v1/connectors/generate", json=_simple_request_dict()).status_code == 200
            # Request 3: quota blocked (402)
            assert client.post("/api/v1/connectors/generate", json=_simple_request_dict()).status_code == 402

        events = [
            json.loads(rec.message)
            for rec in caplog.records
            if rec.name == "syncforge.telemetry"
        ]
        by_event: dict[str, list[dict[str, Any]]] = {}
        for item in events:
            by_event.setdefault(item["event"], []).append(item["attributes"])

        assert "llm.call.cost" in by_event
        assert Decimal(by_event["llm.call.cost"][-1]["daily_spend_usd"]) > Decimal("0")
        assert "estimated_cost_usd" in by_event["llm.call.cost"][-1]

        assert len(by_event["cache.lookup"]) >= 2
        assert by_event["cache.lookup"][-1]["cache_hit"] is True
        assert by_event["cache.lookup"][-1]["cache_hit_rate"] == pytest.approx(0.5)

        assert len(by_event["quota.check"]) == 3
        assert by_event["quota.check"][-1]["quota_allowed"] is False
        assert by_event["quota.check"][-1]["quota_hits_total"] == 2
        assert by_event["quota.check"][-1]["quota_blocked_total"] == 1

        joined_logs = "\n".join(rec.message for rec in caplog.records)
        assert "2024-01-05" not in joined_logs
        assert "12.50" not in joined_logs


# ---------------------------------------------------------------------------
# 4. 100 Parallel Requests Concurrency & API Restart State Survival
# ---------------------------------------------------------------------------


class TestConcurrencyAndRestartPersistence:
    def test_100_parallel_requests_respect_rate_limit_and_daily_quota(self) -> None:
        server = fakeredis.FakeServer()

        # Pass 1: 100 parallel HTTP requests against rate limit = 10
        rate_redis = fakeredis.FakeRedis(server=server, decode_responses=True)
        rate_settings = Settings(
            _env_file=None,
            RATE_LIMIT_MAX_REQUESTS=10,
            RATE_LIMIT_WINDOW_SECONDS=60,
            FREE_DAILY_GENERATION_LIMIT=500,
            DAILY_SPEND_CAP_USD=50.0,
        )
        rate_app = create_app(rate_settings, redis_client=rate_redis)
        rate_llm = _ThreadSafeDualPhaseLLM()
        from app.main import get_synthesis_pipeline

        rate_pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=rate_llm,
            settings=rate_settings,
            redis_client=rate_redis,
        )
        rate_app.dependency_overrides[get_synthesis_pipeline] = lambda: rate_pipeline
        rate_client = TestClient(rate_app)
        payload = _simple_request_dict()

        def _hit_rate(_idx: int) -> int:
            return rate_client.post("/api/v1/connectors/generate", json=payload).status_code

        with ThreadPoolExecutor(max_workers=25) as pool:
            statuses_rate = list(pool.map(_hit_rate, range(100)))

        assert statuses_rate.count(200) == 10
        assert statuses_rate.count(429) == 90

        # Pass 2: 100 parallel HTTP requests against daily free quota = 5
        quota_server = fakeredis.FakeServer()
        quota_redis = fakeredis.FakeRedis(server=quota_server, decode_responses=True)
        quota_settings = Settings(
            _env_file=None,
            RATE_LIMIT_MAX_REQUESTS=500,
            RATE_LIMIT_WINDOW_SECONDS=60,
            FREE_DAILY_GENERATION_LIMIT=5,
            DAILY_SPEND_CAP_USD=50.0,
        )
        quota_app = create_app(quota_settings, redis_client=quota_redis)
        quota_pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=_ThreadSafeDualPhaseLLM(),
            settings=quota_settings,
            redis_client=quota_redis,
        )
        quota_app.dependency_overrides[get_synthesis_pipeline] = lambda: quota_pipeline
        quota_client = TestClient(quota_app)

        def _hit_quota(_idx: int) -> int:
            return quota_client.post("/api/v1/connectors/generate", json=payload).status_code

        with ThreadPoolExecutor(max_workers=25) as pool:
            statuses_quota = list(pool.map(_hit_quota, range(100)))

        assert statuses_quota.count(200) == 5
        assert statuses_quota.count(402) == 95

    def test_state_survives_api_restart(self) -> None:
        shared_server = fakeredis.FakeServer()
        pricing = json.dumps(
            {"default": {"input_per_1m_usd": "10.00", "output_per_1m_usd": "20.00"}}
        )
        settings = Settings(
            _env_file=None,
            FREE_DAILY_GENERATION_LIMIT=2,
            RATE_LIMIT_MAX_REQUESTS=5,
            RATE_LIMIT_WINDOW_SECONDS=60,
            DAILY_SPEND_CAP_USD=1.0,
            MODEL_PRICING_JSON=pricing,
        )
        from app.main import get_synthesis_pipeline

        # Process 1 before restart
        redis_1 = fakeredis.FakeRedis(server=shared_server, decode_responses=True)
        app_1 = create_app(settings, redis_client=redis_1)
        llm_1 = TokenTrackingLLM(
            [(_simple_mapping_plan_json(), 100, 50), (VALID_TEMPLATE_BODY, 200, 100)]
        )
        app_1.dependency_overrides[get_synthesis_pipeline] = lambda: ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=llm_1,
            settings=settings,
            redis_client=redis_1,
        )
        first = TestClient(app_1).post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert first.status_code == 200
        assert first.json()["cache_hit"] is False
        spend_after_p1 = Decimal("0.006000000")
        assert len(llm_1.calls) == 2

        # Discard app_1 completely -> boot fresh app_2 against same Redis store
        del app_1, redis_1

        redis_2 = fakeredis.FakeRedis(server=shared_server, decode_responses=True)
        app_2 = create_app(settings, redis_client=redis_2)
        llm_2 = TokenTrackingLLM([])
        pipe_2 = ConnectorSynthesisPipeline(
            sandbox_runner=_mock_batch_runner(),
            llm=llm_2,
            settings=settings,
            redis_client=redis_2,
        )
        app_2.dependency_overrides[get_synthesis_pipeline] = lambda: pipe_2
        client_2 = TestClient(app_2)

        # Spend survived restart, verified code cache hit skips LLM, and quota consumes 2/2
        second = client_2.post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert second.status_code == 200
        assert second.json()["cache_hit"] is True
        assert len(llm_2.calls) == 0
        assert pipe_2.spend_guard.get_daily_spend_usd() == spend_after_p1

        # 3rd call hits 402 because quota=1 from Process 1 + quota=1 from Process 2 == 2
        third = client_2.post("/api/v1/connectors/generate", json=_simple_request_dict())
        assert third.status_code == 402
        assert third.json()["detail"]["error_type"] == "FreeTierLimitExceeded"


# ---------------------------------------------------------------------------
# 5. Live redis:7-alpine Container Integration, Concurrency & Restart Test
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _live_docker_ready(),
    reason="Docker daemon or 'redis:7-alpine' image is unavailable.",
)
class TestLiveRedisContainerIntegration:
    def test_real_redis_7_alpine_rate_limit_quota_cache_spend_concurrency_restart_and_fail_closed(
        self,
    ) -> None:
        docker_bin = shutil.which("docker")
        assert docker_bin is not None
        port = _free_tcp_port()
        password = "syncforge-test-redis-secret"
        container_name = f"syncforge-test-redis-{port}"

        subprocess.run(
            [
                docker_bin,
                "run",
                "-d",
                "--rm",
                "--name",
                container_name,
                "-p",
                f"127.0.0.1:{port}:6379",
                "redis:7-alpine",
                "redis-server",
                "--requirepass",
                password,
                "--maxmemory",
                "64mb",
                "--maxmemory-policy",
                "noeviction",
            ],
            check=True,
            capture_output=True,
            timeout=15.0,
        )

        redis_url = f"redis://:{password}@127.0.0.1:{port}/0"
        raw_client = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=2.0)
        try:
            # Wait up to 10s for redis:7-alpine readiness
            for _ in range(50):
                try:
                    if raw_client.ping():
                        break
                except Exception:
                    time.sleep(0.2)
            else:
                pytest.fail("redis:7-alpine container failed to accept connections.")

            from app.main import get_synthesis_pipeline

            settings = Settings(
                _env_file=None,
                REDIS_URL=redis_url,
                REDIS_FAIL_CLOSED=True,
                FREE_DAILY_GENERATION_LIMIT=2,
                RATE_LIMIT_MAX_REQUESTS=10,
                RATE_LIMIT_WINDOW_SECONDS=60,
                DAILY_SPEND_CAP_USD=5.0,
                TRUSTED_PROXY_IPS="172.28.0.2",
            )

            # 1. Boot API instance 1 connected to real redis:7-alpine
            app_before = create_app(settings)
            llm_before = TokenTrackingLLM(
                [(_simple_mapping_plan_json(), 150, 50), (VALID_TEMPLATE_BODY, 200, 80)]
            )
            pipe_before = ConnectorSynthesisPipeline(
                sandbox_runner=_mock_batch_runner(),
                llm=llm_before,
                settings=settings,
            )
            app_before.dependency_overrides[get_synthesis_pipeline] = lambda: pipe_before
            r1 = TestClient(app_before).post(
                "/api/v1/connectors/generate",
                json=_simple_request_dict(),
            )
            assert r1.status_code == 200
            assert r1.json()["cache_hit"] is False
            recorded_spend = pipe_before.spend_guard.get_daily_spend_usd()
            assert recorded_spend > Decimal("0")
            del app_before, pipe_before

            # 2. Boot fresh API instance 2 -> verify cache hit, quota & spend survived restart!
            app_after = create_app(settings)
            llm_after = TokenTrackingLLM([])
            pipe_after = ConnectorSynthesisPipeline(
                sandbox_runner=_mock_batch_runner(),
                llm=llm_after,
                settings=settings,
            )
            app_after.dependency_overrides[get_synthesis_pipeline] = lambda: pipe_after
            client_after = TestClient(app_after)

            r2 = client_after.post("/api/v1/connectors/generate", json=_simple_request_dict())
            assert r2.status_code == 200
            assert r2.json()["cache_hit"] is True
            assert len(llm_after.calls) == 0
            assert pipe_after.spend_guard.get_daily_spend_usd() == recorded_spend

            # 3rd call hits daily quota 402 across restart
            r3 = client_after.post("/api/v1/connectors/generate", json=_simple_request_dict())
            assert r3.status_code == 402

            # 3. 100 parallel requests against real redis:7-alpine respect atomic Lua rate limit (limit=7)
            raw_client.flushdb()
            conc_settings = Settings(
                _env_file=None,
                REDIS_URL=redis_url,
                FREE_DAILY_GENERATION_LIMIT=500,
                RATE_LIMIT_MAX_REQUESTS=7,
                RATE_LIMIT_WINDOW_SECONDS=60,
                DAILY_SPEND_CAP_USD=50.0,
            )
            conc_app = create_app(conc_settings)
            conc_pipe = ConnectorSynthesisPipeline(
                sandbox_runner=_mock_batch_runner(),
                llm=_ThreadSafeDualPhaseLLM(),
                settings=conc_settings,
            )
            conc_app.dependency_overrides[get_synthesis_pipeline] = lambda: conc_pipe
            conc_client = TestClient(conc_app)
            req_payload = _simple_request_dict()

            with ThreadPoolExecutor(max_workers=20) as pool:
                conc_statuses = list(
                    pool.map(
                        lambda _i: conc_client.post(
                            "/api/v1/connectors/generate", json=req_payload
                        ).status_code,
                        range(100),
                    )
                )
            assert conc_statuses.count(200) == 7
            assert conc_statuses.count(429) == 93
        finally:
            raw_client.close()
            subprocess.run([docker_bin, "rm", "-f", container_name], capture_output=True, check=False)

        # 4. After real Redis stops, public endpoint fails CLOSED with HTTP 503
        down_resp = TestClient(app_after).post(
            "/api/v1/connectors/generate", json=_simple_request_dict()
        )
        assert down_resp.status_code == 503
        assert down_resp.json()["detail"]["error_type"] == "RedisUnavailable"
