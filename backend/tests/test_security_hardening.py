"""Deployment security hardening tests for runner secrets, docs hiding, headers, and size caps."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import MAX_GENERATE_BODY_BYTES, create_app
from app.sandbox_runner_service import create_runner_app


def test_placeholder_runner_token_rejected_by_api_and_runner() -> None:
    prod_settings = Settings(
        _env_file=None,
        APP_ENV="production",
        SANDBOX_RUNNER_URL="http://sandbox-runner:8080",
        SANDBOX_RUNNER_TOKEN="changeme_set_real_runner_token",
        REDIS_FAIL_CLOSED=False,
    )
    assert prod_settings.has_valid_runner_token() is False

    api_client = TestClient(create_app(prod_settings))
    health_resp = api_client.get("/health")
    assert health_resp.status_code == 503

    runner_client = TestClient(create_runner_app(prod_settings))
    run_resp = runner_client.post(
        "/v1/run",
        headers={"Authorization": "Bearer changeme_set_real_runner_token"},
        json={"code": "def transform(p): return p", "payload": {"a": 1}},
    )
    assert run_resp.status_code == 503


def test_interactive_docs_disabled_in_production_and_enabled_in_dev() -> None:
    prod_app = create_app(Settings(_env_file=None, APP_ENV="production", REDIS_FAIL_CLOSED=False))
    prod_client = TestClient(prod_app)
    assert prod_client.get("/docs").status_code == 404
    assert prod_client.get("/redoc").status_code == 404
    assert prod_client.get("/openapi.json").status_code == 404

    dev_app = create_app(Settings(_env_file=None, APP_ENV="development", REDIS_FAIL_CLOSED=False))
    dev_client = TestClient(dev_app)
    assert dev_client.get("/docs").status_code == 200
    assert dev_client.get("/openapi.json").status_code == 200


def test_api_sets_nosniff_deny_no_store_headers() -> None:
    client = TestClient(create_app(Settings(_env_file=None, APP_ENV="production", REDIS_FAIL_CLOSED=False)))
    resp = client.get("/health")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Cache-Control") == "no-store"


def test_generate_endpoint_rejects_oversized_body_before_parsing() -> None:
    client = TestClient(create_app(Settings(_env_file=None, APP_ENV="production", REDIS_FAIL_CLOSED=False)))
    oversized = b'{"x":"' + (b"a" * (MAX_GENERATE_BODY_BYTES + 128)) + b'"}'
    resp = client.post(
        "/api/v1/connectors/generate",
        content=oversized,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413
