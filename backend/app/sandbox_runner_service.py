"""Isolated internal FastAPI service dedicated strictly to Docker sandbox orchestration.

Runs in its own container/VM, authenticates callers via ``SANDBOX_RUNNER_TOKEN``,
bounds request sizes and concurrency, enforces container hardening flags (and optional
``--runtime=runsc`` gVisor), and runs a startup + periodic orphan container reaper.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import hmac
import threading
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.sandbox.docker_runner import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_BATCH_ROWS,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    DockerSandboxRunner,
    SandboxExecutionError,
    SandboxExecutionResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
)
from app.security.ast_guard import ASTSecurityError
from app.security.sanitizer import SanitizationError


class RunnerSingleRequest(BaseModel):
    """Strict internal API payload for single-record execution."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=32_768)
    payload: dict[str, Any]
    entrypoint: str = Field(default="transform", min_length=1, max_length=64)
    timeout_seconds: float = Field(
        default=DEFAULT_TIMEOUT_SECONDS,
        ge=MIN_TIMEOUT_SECONDS,
        le=MAX_TIMEOUT_SECONDS,
    )


class RunnerBatchRequest(BaseModel):
    """Strict internal API payload for batch execution."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=32_768)
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_BATCH_ROWS)
    entrypoint: str = Field(default="transform", min_length=1, max_length=64)
    timeout_seconds: float = Field(
        default=DEFAULT_TIMEOUT_SECONDS,
        ge=MIN_TIMEOUT_SECONDS,
        le=MAX_TIMEOUT_SECONDS,
    )


class RunnerHealthResponse(BaseModel):
    """Health response reported by the isolated sandbox-runner service."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    service: str
    docker_available: bool
    image: str
    runtime: str
    max_concurrency: int


class _RequestBodyTooLarge(Exception):
    """Raised when incoming request body bytes exceed RUNNER_MAX_REQUEST_BYTES."""


class _MaxBodySizeMiddleware:
    """Pure ASGI middleware bounding request payload bytes without Starlette BaseHTTPMiddleware buffering."""

    def __init__(self, inner_app: Any, *, max_bytes: int) -> None:
        self.inner_app = inner_app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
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
                                    "message": f"Request exceeds maximum allowed size of {self.max_bytes} bytes.",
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
                    raise _RequestBodyTooLarge()
            return message

        await self.inner_app(scope, _bounded_receive, send)


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return token.strip()


def require_runner_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    """Enforce constant-time Bearer token authentication against SANDBOX_RUNNER_TOKEN."""
    settings: Settings = request.app.state.settings
    if not settings.has_valid_runner_token() or settings.sandbox_runner_token is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error_type": "RunnerMisconfigured",
                "message": "SANDBOX_RUNNER_TOKEN is not configured on sandbox-runner.",
            },
        )
    expected = settings.sandbox_runner_token.get_secret_value().strip()
    supplied = _extract_bearer_token(authorization)
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
            detail={
                "error_type": "Unauthorized",
                "message": "Missing or invalid sandbox-runner bearer token.",
            },
        )


def _acquire_concurrency_slot(
    semaphore: threading.BoundedSemaphore,
    queue_timeout: float,
) -> bool:
    if queue_timeout <= 0:
        return semaphore.acquire(blocking=False)
    return semaphore.acquire(blocking=True, timeout=queue_timeout)


def create_runner_app(
    settings: Settings | None = None,
    *,
    runner: DockerSandboxRunner | None = None,
) -> FastAPI:
    """Build the isolated sandbox-runner FastAPI service with auth, size caps, semaphore & reaper."""
    active_settings = settings or get_settings()
    active_runner = runner or DockerSandboxRunner(
        image_name=active_settings.sandbox_image,
        default_timeout=active_settings.sandbox_timeout_seconds,
        runtime=active_settings.sandbox_runtime,
        mount_helpers=active_settings.sandbox_mount_helpers,
        require_digest=active_settings.sandbox_require_digest,
    )
    semaphore = threading.BoundedSemaphore(active_settings.runner_max_concurrency)
    stop_event = threading.Event()
    reaper_thread: threading.Thread | None = None

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal reaper_thread
        active_runner.reap_orphaned_containers(max_age_seconds=0)

        def _reaper_loop() -> None:
            while not stop_event.wait(active_settings.orphan_reaper_interval_seconds):
                active_runner.reap_orphaned_containers(
                    max_age_seconds=active_settings.orphan_max_age_seconds
                )

        reaper_thread = threading.Thread(
            target=_reaper_loop,
            name="syncforge-orphan-reaper",
            daemon=True,
        )
        reaper_thread.start()
        try:
            yield
        finally:
            stop_event.set()
            if reaper_thread is not None and reaper_thread.is_alive():
                reaper_thread.join(timeout=2.0)

    runner_app = FastAPI(
        title="SyncForge Isolated Docker Sandbox Runner",
        version="0.1.0",
        lifespan=_lifespan,
    )
    runner_app.state.settings = active_settings
    runner_app.state.runner = active_runner
    runner_app.state.semaphore = semaphore

    max_bytes = active_settings.runner_max_request_bytes
    runner_app.add_middleware(_MaxBodySizeMiddleware, max_bytes=max_bytes)

    @runner_app.exception_handler(_RequestBodyTooLarge)
    async def _handle_body_too_large(_request: Request, _exc: _RequestBodyTooLarge) -> Response:
        return JSONResponse(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            content={
                "detail": {
                    "error_type": "PayloadTooLarge",
                    "message": f"Request body exceeds maximum allowed size of {max_bytes} bytes.",
                }
            },
        )

    def _run_guarded(fn: Any) -> SandboxExecutionResult:
        if not _acquire_concurrency_slot(
            semaphore, active_settings.runner_queue_timeout_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": "1"},
                detail={
                    "error_type": "RunnerBusy",
                    "message": "Sandbox runner concurrency limit reached; retry shortly.",
                },
            )
        try:
            return fn()
        except SanitizationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error_type": "SanitizationError",
                    "reason": exc.reason,
                    "field": exc.field,
                    "message": exc.message,
                },
            ) from exc
        except ASTSecurityError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error_type": "ASTSecurityError", **exc.to_dict(), "rule": exc.rule},
            ) from exc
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
            semaphore.release()

    @runner_app.get("/health", response_model=RunnerHealthResponse, tags=["system"])
    def runner_health() -> RunnerHealthResponse:
        return RunnerHealthResponse(
            status="ok",
            service="syncforge-sandbox-runner",
            docker_available=active_runner.is_docker_available(),
            image=active_runner.image_name,
            runtime=active_runner.runtime or "default",
            max_concurrency=active_settings.runner_max_concurrency,
        )

    @runner_app.post(
        "/v1/run",
        response_model=SandboxExecutionResult,
        tags=["sandbox"],
        dependencies=[Depends(require_runner_token)],
    )
    def run_single(req: RunnerSingleRequest) -> SandboxExecutionResult:
        return _run_guarded(
            lambda: active_runner.run_in_sandbox(
                req.code,
                req.payload,
                entrypoint=req.entrypoint,
                timeout_seconds=req.timeout_seconds,
            )
        )

    @runner_app.post(
        "/v1/run-batch",
        response_model=SandboxExecutionResult,
        tags=["sandbox"],
        dependencies=[Depends(require_runner_token)],
    )
    def run_batch(req: RunnerBatchRequest) -> SandboxExecutionResult:
        return _run_guarded(
            lambda: active_runner.run_batch_in_sandbox(
                req.code,
                req.rows,
                entrypoint=req.entrypoint,
                timeout_seconds=req.timeout_seconds,
            )
        )

    return runner_app


app = create_runner_app()
