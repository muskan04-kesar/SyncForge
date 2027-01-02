"""FastAPI service exposing health, zero-trust sandbox, quotas, and connector synthesis."""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Sequence
from functools import partial
from typing import Any

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.agents.cache import VerifiedCodeCache
from app.agents.graph import (
    ConnectorSynthesisPipeline,
    LLMConfigurationError,
    LLMOutputInvalidError,
    SynthesisPipelineError,
)
from app.agents.state import ConnectorGenerateRequest, ConnectorGenerateResponse
from app.config import Settings, get_settings, parse_trusted_proxy_networks
from app.redis_store import (
    DailyFreeQuotaGuard,
    DailySpendCapExceededError,
    GenerationDisabledError,
    GlobalSpendGuard,
    RedisUnavailableError,
    SandboxConcurrencyGuard,
    SlidingWindowRateLimiter,
    create_redis_client,
)
from app.sandbox.docker_runner import (
    DockerSandboxRunner,
    SandboxBusyError,
    SandboxExecutionError,
    SandboxExecutionResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
)
from app.sandbox.remote_client import RemoteSandboxClient
from app.security.ast_guard import ASTSecurityError, validate_code
from app.security.connector_token import ConnectorTokenError, verify_connector_token
from app.security.llm_gateway import PiiLeakError, TokenBudgetExceededError
from app.security.sanitizer import (
    SanitizationError,
    sanitize_identifier,
    sanitize_payload,
    sanitize_schema,
)


class HealthResponse(BaseModel):
    """Health and readiness status payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    service: str
    security_gates: dict[str, str]
    docker_available: bool
    test_sandbox_enabled: bool = False


class SandboxTestRequest(BaseModel):
    """Strict input contract for re-running signed verified connectors in the sandbox."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=32_768)
    connector_token: str | None = Field(default=None, max_length=2048)
    payload: dict[str, Any] | None = None
    rows: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=500)
    entrypoint: str = Field(default="transform", min_length=1, max_length=64)
    schema_contract: dict[str, Any] | None = None
    timeout_seconds: float = Field(default=5.0, ge=0.1, le=15.0)

    @model_validator(mode="after")
    def _validate_payload_or_rows(self) -> SandboxTestRequest:
        if self.payload is None and self.rows is None:
            raise ValueError("Provide either 'payload' or 'rows'.")
        if self.payload is not None and self.rows is not None:
            raise ValueError("Provide either 'payload' or 'rows', not both.")
        return self


class SandboxTestResponse(BaseModel):
    """Structured execution response after passing all zero-trust gates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    sanitized: bool
    ast_verified: bool
    ast_node_count: int
    execution: SandboxExecutionResult


def _sanitization_http_error(exc: SanitizationError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "error_type": "SanitizationError",
            "reason": exc.reason,
            "field": exc.field,
            "message": exc.message,
        },
    )


def get_app_settings(request: Request) -> Settings:
    """Provide cached or freshly loaded Settings from app state."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        settings = get_settings()
        request.app.state.settings = settings
    return settings


def _parse_ip_address(raw_host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IPv4/IPv6 string (stripping optional bracket wrapper), or return None."""
    candidate = raw_host.strip()
    if not candidate:
        return None
    if candidate.startswith("[") and "]" in candidate:
        end_idx = candidate.index("]")
        candidate = candidate[1:end_idx]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_trusted_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    trusted_networks: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    """Return True if the parsed IP falls inside any trusted proxy network."""
    return any(ip_obj.version == net.version and ip_obj in net for net in trusted_networks)


def _resolve_trusted_networks(
    request: Request,
    trusted_proxy_ips: str
    | Sequence[str | ipaddress.IPv4Network | ipaddress.IPv6Network]
    | None,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    if trusted_proxy_ips is None:
        if "app" in request.scope:
            return get_app_settings(request).get_trusted_proxy_networks()
        return get_settings().get_trusted_proxy_networks()

    if isinstance(trusted_proxy_ips, str):
        return parse_trusted_proxy_networks(trusted_proxy_ips)

    raw_items: list[str] = []
    for item in trusted_proxy_ips:
        raw_items.append(str(item))
    return parse_trusted_proxy_networks(",".join(raw_items))


def get_client_ip(
    request: Request,
    trusted_proxy_ips: str
    | Sequence[str | ipaddress.IPv4Network | ipaddress.IPv6Network]
    | None = None,
) -> str:
    """Resolve client IP safely from TCP peer and (only if peer is trusted) X-Forwarded-For."""
    peer_raw = request.client.host.strip() if request.client and request.client.host else ""
    if not peer_raw:
        return "unknown"

    peer_ip = _parse_ip_address(peer_raw)
    trusted_networks = _resolve_trusted_networks(request, trusted_proxy_ips)
    if peer_ip is None or not _is_trusted_ip(peer_ip, trusted_networks):
        return str(peer_ip) if peer_ip is not None else peer_raw

    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for:
        for entry in reversed(forwarded_for.split(",")):
            candidate_ip = _parse_ip_address(entry)
            if candidate_ip is None:
                continue
            if not _is_trusted_ip(candidate_ip, trusted_networks):
                return str(candidate_ip)

    return str(peer_ip)


def get_redis_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> Any:
    """Provide the shared Redis client configured from Settings (None if unconfigured)."""
    client = getattr(request.app.state, "redis_client", None)
    if client is None and settings.redis_url.strip():
        client = create_redis_client(settings.redis_url.strip())
        request.app.state.redis_client = client
    return client


def get_sandbox_runner(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> DockerSandboxRunner | RemoteSandboxClient:
    """Provide RemoteSandboxClient (when SANDBOX_RUNNER_URL is set) or local DockerSandboxRunner."""
    runner = getattr(request.app.state, "sandbox_runner", None)
    if runner is None:
        if settings.sandbox_runner_url.strip():
            token = (
                settings.sandbox_runner_token.get_secret_value().strip()
                if settings.sandbox_runner_token is not None
                else ""
            )
            if not settings.has_valid_runner_token() or not token:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={
                        "error_type": "SandboxUnavailableError",
                        "message": "SANDBOX_RUNNER_TOKEN is missing or placeholder while SANDBOX_RUNNER_URL is configured.",
                    },
                )
            runner = RemoteSandboxClient(
                base_url=settings.sandbox_runner_url,
                token=token,
                default_timeout=settings.sandbox_timeout_seconds,
            )
        else:
            runner = DockerSandboxRunner(
                image_name=settings.sandbox_image,
                default_timeout=settings.sandbox_timeout_seconds,
                runtime=settings.sandbox_runtime,
                mount_helpers=settings.sandbox_mount_helpers,
                require_digest=settings.sandbox_require_digest,
            )
        request.app.state.sandbox_runner = runner
    return runner


def get_rate_limiter(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> SlidingWindowRateLimiter:
    """Provide the Redis-backed sliding-window rate limiter."""
    cached = getattr(request.app.state, "rate_limiter_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    limiter = SlidingWindowRateLimiter(
        max_requests=settings.rate_limit_max_requests,
        window_seconds=settings.rate_limit_window_seconds,
        redis_client=redis_client,
        fail_closed=settings.redis_fail_closed,
    )
    request.app.state.rate_limiter_entry = (settings, redis_client, limiter)
    return limiter


def get_test_sandbox_rate_limiter(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> SlidingWindowRateLimiter:
    """Provide a separate, stricter Redis sliding-window rate limiter for /test-sandbox."""
    cached = getattr(request.app.state, "test_sandbox_rate_limiter_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    limiter = SlidingWindowRateLimiter(
        max_requests=settings.test_sandbox_rate_limit_max_requests,
        window_seconds=settings.test_sandbox_rate_limit_window_seconds,
        redis_client=redis_client,
        fail_closed=settings.redis_fail_closed,
        key_prefix="syncforge:ratelimit:test_sandbox",
    )
    request.app.state.test_sandbox_rate_limiter_entry = (settings, redis_client, limiter)
    return limiter


def get_test_sandbox_concurrency_guard(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> SandboxConcurrencyGuard:
    """Provide the Redis-backed per-client (cap 1) + global non-waiting concurrency guard."""
    cached = getattr(request.app.state, "test_sandbox_concurrency_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    guard = SandboxConcurrencyGuard(
        max_per_client=settings.test_sandbox_max_client_concurrency,
        max_global=settings.test_sandbox_max_concurrency,
        redis_client=redis_client,
        fail_closed=settings.redis_fail_closed,
    )
    request.app.state.test_sandbox_concurrency_entry = (settings, redis_client, guard)
    return guard


def get_daily_quota_guard(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> DailyFreeQuotaGuard:
    """Provide the Redis-backed daily free-tier quota guard."""
    cached = getattr(request.app.state, "daily_quota_guard_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    guard = DailyFreeQuotaGuard(
        daily_limit=settings.free_daily_generation_limit,
        redis_client=redis_client,
        fail_closed=settings.redis_fail_closed,
    )
    request.app.state.daily_quota_guard_entry = (settings, redis_client, guard)
    return guard


def get_spend_guard(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> GlobalSpendGuard:
    """Provide the Redis-backed global daily spend guard and kill-switch."""
    cached = getattr(request.app.state, "spend_guard_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    guard = GlobalSpendGuard(
        settings=settings,
        redis_client=redis_client,
        fail_closed=settings.redis_fail_closed,
    )
    request.app.state.spend_guard_entry = (settings, redis_client, guard)
    return guard


def get_verified_code_cache(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis_client: Any = Depends(get_redis_client),
) -> VerifiedCodeCache:
    """Provide the Redis-backed verified connector cache."""
    cached = getattr(request.app.state, "verified_code_cache_entry", None)
    if cached is not None and cached[0] is settings and cached[1] is redis_client:
        return cached[2]
    vcache = VerifiedCodeCache(
        redis_client=redis_client,
        max_entries=settings.cache_max_entries,
        ttl_seconds=settings.cache_ttl_seconds,
        schema_version=settings.cache_schema_version,
    )
    request.app.state.verified_code_cache_entry = (settings, redis_client, vcache)
    return vcache


def _sandbox_busy_http_error(exc: SandboxBusyError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        detail={
            "error_type": "RunnerBusy",
            "message": str(exc),
            "retry_after_seconds": exc.retry_after_seconds,
        },
    )


def _redis_unavailable_http_error(exc: RedisUnavailableError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "error_type": "RedisUnavailable",
            "message": "Rate limiting, quota, or budget store is temporarily unavailable.",
        },
    )


def _budget_http_error(exc: GenerationDisabledError | DailySpendCapExceededError) -> HTTPException:
    if isinstance(exc, GenerationDisabledError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_type": "GenerationDisabled", "message": str(exc)},
        )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "error_type": "DailySpendCapExceeded",
            "message": str(exc),
            "daily_spend_usd": str(exc.daily_spend_usd),
            "daily_spend_cap_usd": str(exc.cap_usd),
        },
    )


def enforce_generation_budget(
    spend_guard: GlobalSpendGuard = Depends(get_spend_guard),
) -> None:
    """Enforce kill-switch and global UTC-day LLM spend cap before consuming user quota."""
    try:
        spend_guard.assert_within_budget()
    except (GenerationDisabledError, DailySpendCapExceededError) as exc:
        raise _budget_http_error(exc) from exc
    except RedisUnavailableError as exc:
        raise _redis_unavailable_http_error(exc) from exc


def enforce_generate_rate_limit(
    request: Request,
    limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> None:
    """Enforce per-client Redis sliding-window rate limits on connector synthesis."""
    client_host = get_client_ip(request)
    try:
        allowed, retry_after = limiter.check(client_host)
    except RedisUnavailableError as exc:
        raise _redis_unavailable_http_error(exc) from exc
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
            detail={
                "error_type": "RateLimitExceeded",
                "message": "Rate limit exceeded for connector synthesis.",
                "retry_after_seconds": retry_after,
            },
        )


def enforce_daily_free_quota(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    quota_guard: DailyFreeQuotaGuard = Depends(get_daily_quota_guard),
) -> None:
    """Enforce the configurable daily free-tier generation cap per client IP."""
    client_host = get_client_ip(request)
    try:
        allowed, _remaining = quota_guard.consume(client_host)
    except RedisUnavailableError as exc:
        raise _redis_unavailable_http_error(exc) from exc
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            headers={
                "X-Daily-Quota-Limit": str(quota_guard.daily_limit),
                "X-Daily-Quota-Remaining": "0",
            },
            detail={
                "error_type": "FreeTierLimitExceeded",
                "message": (
                    f"Daily free-tier limit of {quota_guard.daily_limit} connector syntheses "
                    "reached. Upgrade to SyncForge Pro for unlimited onboarding runs."
                ),
                "daily_limit": quota_guard.daily_limit,
                "remaining": 0,
                "upgrade_url": settings.upgrade_checkout_url,
            },
        )


def get_synthesis_pipeline(
    request: Request,
    runner: DockerSandboxRunner = Depends(get_sandbox_runner),
    settings: Settings = Depends(get_app_settings),
    cache: VerifiedCodeCache = Depends(get_verified_code_cache),
    spend_guard: GlobalSpendGuard = Depends(get_spend_guard),
    redis_client: Any = Depends(get_redis_client),
) -> ConnectorSynthesisPipeline:
    """Provide the compiled LangGraph ConnectorSynthesisPipeline."""
    cached = getattr(request.app.state, "synthesis_pipeline_entry", None)
    key = (settings, runner, cache, spend_guard, redis_client)
    if cached is not None and cached[0] == key:
        return cached[1]
    pipeline = ConnectorSynthesisPipeline(
        sandbox_runner=runner,
        settings=settings,
        cache=cache,
        spend_guard=spend_guard,
        redis_client=redis_client,
    )
    request.app.state.synthesis_pipeline_entry = (key, pipeline)
    return pipeline


MAX_GENERATE_BODY_BYTES = 1_048_576  # 1 MiB cap aligned with reverse-proxy request limits


class _GenerateBodyLimitMiddleware:
    """Enforce hard streaming byte cap on /api/v1/connectors/generate before JSON buffering."""

    def __init__(self, inner_app: Any, *, max_bytes: int = MAX_GENERATE_BODY_BYTES) -> None:
        self.inner_app = inner_app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("path") != "/api/v1/connectors/generate":
            await self.inner_app(scope, receive, send)
            return

        for hdr_name, hdr_val in scope.get("headers", []):
            if hdr_name.lower() == b"content-length":
                try:
                    if int(hdr_val.decode("latin1").strip()) > self.max_bytes:
                        resp = JSONResponse(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            content={
                                "detail": {
                                    "error_type": "PayloadTooLarge",
                                    "message": f"Request body exceeds maximum size of {self.max_bytes} bytes.",
                                }
                            },
                        )
                        await resp(scope, receive, send)
                        return
                except ValueError:
                    resp = JSONResponse(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        content={
                            "detail": {
                                "error_type": "InvalidContentLength",
                                "message": "Invalid Content-Length header.",
                            }
                        },
                    )
                    await resp(scope, receive, send)
                    return

        received_bytes = 0

        async def _bounded_receive() -> Any:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail={
                            "error_type": "PayloadTooLarge",
                            "message": f"Request body exceeds maximum size of {self.max_bytes} bytes.",
                        },
                    )
            return message

        try:
            await self.inner_app(scope, _bounded_receive, send)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE:
                resp = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
                await resp(scope, receive, send)
                return
            raise


def create_app(settings: Settings | None = None, *, redis_client: Any = None) -> FastAPI:
    """Build and configure a FastAPI instance with Redis backing and dynamic CORS_ORIGINS."""
    active_settings = settings or get_settings()
    is_prod = active_settings.app_env in ("production", "prod")
    fastapi_app = FastAPI(
        title="SyncForge Zero-Trust Sandbox & Synthesis API",
        version="0.3.0",
        description="Zero-trust Docker sandbox, autonomous LangGraph synthesis, and usage controls.",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    fastapi_app.state.settings = active_settings
    if redis_client is not None:
        fastapi_app.state.redis_client = redis_client

    fastapi_app.add_middleware(_GenerateBodyLimitMiddleware, max_bytes=MAX_GENERATE_BODY_BYTES)

    @fastapi_app.middleware("http")
    async def _security_headers_middleware(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.get_cors_origins_list(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Accept"],
    )

    @fastapi_app.get("/health", response_model=HealthResponse, tags=["system"])
    def health_check(
        settings: Settings = Depends(get_app_settings),
        runner: DockerSandboxRunner | RemoteSandboxClient = Depends(get_sandbox_runner),
    ) -> HealthResponse:
        """Return service readiness, feature flag state, and Docker availability."""
        return HealthResponse(
            status="ok",
            service="syncforge-sandbox",
            security_gates={"sanitizer": "active", "ast_guard": "active"},
            docker_available=runner.is_docker_available(),
            test_sandbox_enabled=settings.test_sandbox_enabled,
        )

    @fastapi_app.post("/test-sandbox", response_model=SandboxTestResponse, tags=["sandbox"])
    async def test_sandbox(
        http_request: Request,
        settings: Settings = Depends(get_app_settings),
        runner: DockerSandboxRunner | RemoteSandboxClient = Depends(get_sandbox_runner),
        spend_guard: GlobalSpendGuard = Depends(get_spend_guard),
        rate_limiter: SlidingWindowRateLimiter = Depends(get_test_sandbox_rate_limiter),
        concurrency_guard: SandboxConcurrencyGuard = Depends(get_test_sandbox_concurrency_guard),
    ) -> SandboxTestResponse:
        """Execute signed verified connector code inside Layer 1 -> Layer 2 -> Layer 3 with strict caps."""
        if not settings.test_sandbox_enabled:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error_type": "NotFound", "message": "Playground sandbox endpoint is disabled."},
            )

        max_body_bytes = settings.test_sandbox_max_body_bytes
        raw_content_len = http_request.headers.get("content-length")
        if raw_content_len is not None:
            try:
                if int(raw_content_len.strip()) > max_body_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail={
                            "error_type": "PayloadTooLarge",
                            "message": f"Request body exceeds maximum size of {max_body_bytes} bytes.",
                        },
                    )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"error_type": "InvalidContentLength", "message": "Invalid Content-Length header."},
                ) from exc

        chunks: list[bytes] = []
        total_bytes = 0
        async for chunk in http_request.stream():
            total_bytes += len(chunk)
            if total_bytes > max_body_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={
                        "error_type": "PayloadTooLarge",
                        "message": f"Request body exceeds maximum size of {max_body_bytes} bytes.",
                    },
                )
            chunks.append(chunk)

        try:
            raw_obj = json.loads(b"".join(chunks).decode("utf-8"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error_type": "InvalidJSON", "message": f"Malformed JSON request body: {exc}"},
            ) from exc

        try:
            sandbox_req = SandboxTestRequest.model_validate(raw_obj)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=json.loads(exc.json()),
            ) from exc

        if sandbox_req.rows is not None and len(sandbox_req.rows) > settings.test_sandbox_max_rows:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "error_type": "RowLimitExceeded",
                    "message": (
                        f"rows exceeds maximum allowed count of {settings.test_sandbox_max_rows} "
                        "for /test-sandbox."
                    ),
                },
            )

        # GlobalSpendGuard kill-switch semantics (GENERATION_ENABLED=false disables /test-sandbox too)
        try:
            spend_guard.assert_within_budget()
        except (GenerationDisabledError, DailySpendCapExceededError) as exc:
            raise _budget_http_error(exc) from exc
        except RedisUnavailableError as exc:
            raise _redis_unavailable_http_error(exc) from exc

        # Enforce signed connector_token (HMAC-SHA256, expiry, entrypoint, sha256(code))
        token_secret = (
            settings.connector_token_secret.get_secret_value()
            if settings.connector_token_secret is not None
            else ""
        )
        if not settings.has_valid_connector_token_secret():
            token_secret = ""
        try:
            verify_connector_token(
                token=sandbox_req.connector_token,
                code=sandbox_req.code,
                entrypoint=sandbox_req.entrypoint.strip(),
                secret=token_secret,
            )
        except ConnectorTokenError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error_type": "ConnectorTokenError",
                    "reason": exc.reason,
                    "message": exc.message,
                },
            ) from exc

        # Enforce stricter separate-bucket Redis rate limit on verified requests
        client_host = get_client_ip(http_request)
        try:
            allowed, retry_after = rate_limiter.check(client_host)
        except RedisUnavailableError as exc:
            raise _redis_unavailable_http_error(exc) from exc
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(retry_after)},
                detail={
                    "error_type": "RateLimitExceeded",
                    "message": "Rate limit exceeded for /test-sandbox.",
                    "retry_after_seconds": retry_after,
                },
            )

        # Layer 1 Sanitizer + Layer 2 AST Guard before acquiring a container concurrency lease
        try:
            if sandbox_req.schema_contract is not None:
                sanitize_schema(sandbox_req.schema_contract)
            clean_entrypoint = sanitize_identifier(sandbox_req.entrypoint, field_name="entrypoint")
            clean_payload = (
                sanitize_payload(sandbox_req.payload) if sandbox_req.payload is not None else None
            )
            clean_rows = (
                [sanitize_payload(row) for row in sandbox_req.rows]
                if sandbox_req.rows is not None
                else None
            )
            ast_report = validate_code(sandbox_req.code, entrypoint=clean_entrypoint)
        except SanitizationError as exc:
            raise _sanitization_http_error(exc) from exc
        except ASTSecurityError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error_type": "ASTSecurityError",
                    **exc.to_dict(),
                    "rule": exc.rule,
                    "lineno": exc.lineno,
                    "col_offset": exc.col_offset,
                },
            ) from exc

        # Non-waiting per-client (cap 1) + global runner slot acquisition
        try:
            lease = concurrency_guard.acquire(
                client_host,
                lease_seconds=max(30.0, float(sandbox_req.timeout_seconds) + 15.0),
            )
        except RedisUnavailableError as exc:
            raise _redis_unavailable_http_error(exc) from exc
        if not lease.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(lease.retry_after)},
                detail={
                    "error_type": "ConcurrencyLimitExceeded",
                    "reason": lease.reason,
                    "message": (
                        "Concurrent /test-sandbox execution limit reached; retry shortly."
                        if lease.reason == "client_concurrency"
                        else "All sandbox runner slots are currently busy; retry shortly."
                    ),
                    "retry_after_seconds": lease.retry_after,
                },
            )

        try:
            if clean_rows is not None:
                execution = await anyio.to_thread.run_sync(
                    partial(
                        runner.run_batch_in_sandbox,
                        sandbox_req.code,
                        clean_rows,
                        entrypoint=clean_entrypoint,
                        timeout_seconds=sandbox_req.timeout_seconds,
                    )
                )
            else:
                assert clean_payload is not None
                execution = await anyio.to_thread.run_sync(
                    partial(
                        runner.run_in_sandbox,
                        sandbox_req.code,
                        clean_payload,
                        entrypoint=clean_entrypoint,
                        timeout_seconds=sandbox_req.timeout_seconds,
                    )
                )
        except SandboxBusyError as exc:
            raise _sandbox_busy_http_error(exc) from exc
        except SandboxTimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_408_REQUEST_TIMEOUT,
                detail={"error_type": "SandboxTimeoutError", "message": str(exc)},
            ) from exc
        except SandboxUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error_type": "SandboxUnavailableError", "message": str(exc)},
            ) from exc
        except SandboxExecutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"error_type": "SandboxExecutionError", "message": str(exc)},
            ) from exc
        finally:
            concurrency_guard.release(client_host, lease.lease_id)

        return SandboxTestResponse(
            status="completed" if execution.success else "execution_failed",
            sanitized=True,
            ast_verified=True,
            ast_node_count=ast_report.node_count,
            execution=execution,
        )

    @fastapi_app.post(
        "/api/v1/connectors/generate",
        response_model=ConnectorGenerateResponse,
        tags=["connectors"],
    )
    def generate_connector(
        request: ConnectorGenerateRequest,
        _budget: None = Depends(enforce_generation_budget),
        _rate: None = Depends(enforce_generate_rate_limit),
        _quota: None = Depends(enforce_daily_free_quota),
        pipeline: ConnectorSynthesisPipeline = Depends(get_synthesis_pipeline),
    ) -> ConnectorGenerateResponse:
        """Autonomously map schemas, synthesize Python mapping code, and verify/heal in sandbox."""
        try:
            return pipeline.run(request)
        except SanitizationError as exc:
            raise _sanitization_http_error(exc) from exc
        except (GenerationDisabledError, DailySpendCapExceededError) as exc:
            raise _budget_http_error(exc) from exc
        except RedisUnavailableError as exc:
            raise _redis_unavailable_http_error(exc) from exc
        except TokenBudgetExceededError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "error_type": "TokenBudgetExceeded",
                    "scope": exc.scope,
                    "limit": exc.limit,
                    "observed": exc.observed,
                    "message": str(exc),
                },
            ) from exc
        except PiiLeakError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error_type": "PiiLeakError",
                    "field": exc.field_name,
                    "reason_code": exc.reason_code,
                    "message": str(exc),
                },
            ) from exc
        except LLMConfigurationError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error_type": "LLMConfigurationError", "message": str(exc)},
            ) from exc
        except SandboxBusyError as exc:
            raise _sandbox_busy_http_error(exc) from exc
        except SandboxUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error_type": "SandboxUnavailableError", "message": str(exc)},
            ) from exc
        except LLMOutputInvalidError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={
                    "error_type": "LLMOutputInvalid",
                    "failure_class": exc.failure_class,
                    "attempts": exc.attempts,
                    "message": str(exc),
                },
            ) from exc
        except SynthesisPipelineError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"error_type": "SynthesisPipelineError", "message": str(exc)},
            ) from exc

    return fastapi_app


app = create_app()
