"""Authenticated HTTP client calling the isolated sandbox-runner service."""

from __future__ import annotations

from typing import Any

import httpx

from app.sandbox.docker_runner import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_BATCH_ROWS,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    SandboxBusyError,
    SandboxExecutionError,
    SandboxExecutionResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
)
from app.security.ast_guard import ASTSecurityError, validate_code
from app.security.sanitizer import SanitizationError, sanitize_identifier, sanitize_payload


class RemoteSandboxClient:
    """Drop-in SandboxRunner client delegating execution over HTTP to sandbox-runner."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        default_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_timeout: float = MAX_TIMEOUT_SECONDS,
        http_client: httpx.Client | None = None,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if not (cleaned_url.startswith("http://") or cleaned_url.startswith("https://")):
            raise ValueError("SANDBOX_RUNNER_URL must start with http:// or https://.")
        cleaned_token = token.strip()
        if not cleaned_token:
            raise ValueError("SANDBOX_RUNNER_TOKEN is required when calling sandbox-runner.")
        self.base_url = cleaned_url
        self._token = cleaned_token
        self.default_timeout = default_timeout
        self.max_timeout = max_timeout
        self._http_client = http_client

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def is_docker_available(self) -> bool:
        """Query the remote sandbox-runner health endpoint."""
        try:
            if self._http_client is not None:
                resp = self._http_client.get(f"{self.base_url}/health", timeout=2.0)
            else:
                with httpx.Client(timeout=2.0) as client:
                    resp = client.get(f"{self.base_url}/health")
            if resp.status_code != 200:
                return False
            data = resp.json()
            return bool(data.get("docker_available", False))
        except Exception:
            return False

    def _post_execution(
        self,
        path: str,
        body: dict[str, Any],
        *,
        timeout_seconds: float | None,
    ) -> SandboxExecutionResult:
        raw_timeout = self.default_timeout if timeout_seconds is None else float(timeout_seconds)
        bounded_timeout = max(MIN_TIMEOUT_SECONDS, min(raw_timeout, self.max_timeout))
        request_timeout = httpx.Timeout(
            connect=3.0,
            read=bounded_timeout + 5.0,
            write=5.0,
            pool=3.0,
        )
        payload = {**body, "timeout_seconds": bounded_timeout}

        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    f"{self.base_url}{path}",
                    headers=self._auth_headers(),
                    json=payload,
                    timeout=request_timeout,
                )
            else:
                with httpx.Client(timeout=request_timeout) as client:
                    resp = client.post(
                        f"{self.base_url}{path}",
                        headers=self._auth_headers(),
                        json=payload,
                    )
        except httpx.TimeoutException as exc:
            raise SandboxTimeoutError(
                f"Remote sandbox execution timed out after {bounded_timeout:.2f}s."
            ) from exc
        except httpx.RequestError as exc:
            raise SandboxUnavailableError(
                f"Sandbox runner service is unreachable: {type(exc).__name__}"
            ) from exc

        detail: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict) and isinstance(parsed.get("detail"), dict):
                detail = parsed["detail"]
        except ValueError:
            parsed = {}

        if resp.status_code == 200:
            return SandboxExecutionResult.model_validate(parsed)

        if resp.status_code == 408:
            raise SandboxTimeoutError(detail.get("message") or "Sandbox execution timed out.")

        if resp.status_code == 400:
            err_type = detail.get("error_type")
            if err_type == "ASTSecurityError":
                raise ASTSecurityError(
                    str(detail.get("message") or "AST security check failed."),
                    rule=str(detail.get("code") or detail.get("rule") or "ast_blocked"),
                    lineno=detail.get("lineno"),
                    col_offset=detail.get("col_offset"),
                )
            raise SanitizationError(
                str(detail.get("message") or "Input sanitization failed."),
                field=str(detail.get("field") or "payload"),
                reason=str(detail.get("reason") or "sanitization_error"),
            )

        if resp.status_code in (401, 403):
            raise SandboxUnavailableError("Sandbox runner authentication failed.")

        if resp.status_code == 429:
            retry_header = resp.headers.get("Retry-After", "1")
            try:
                retry_after = max(1, int(retry_header))
            except ValueError:
                retry_after = 1
            raise SandboxBusyError(
                str(detail.get("message") or "Sandbox runner concurrency limit reached; retry shortly."),
                retry_after_seconds=retry_after,
            )

        if resp.status_code == 413:
            raise SandboxUnavailableError(
                str(detail.get("message") or "Sandbox runner rejected oversized payload (413).")
            )

        if resp.status_code == 503:
            raise SandboxUnavailableError(
                str(detail.get("message") or "Sandbox runner daemon unavailable.")
            )

        raise SandboxExecutionError(
            str(detail.get("message") or f"Sandbox runner error (HTTP {resp.status_code}).")
        )

    def run_in_sandbox(
        self,
        code: str,
        payload: dict[str, Any],
        *,
        entrypoint: str = "transform",
        timeout_seconds: float | None = None,
    ) -> SandboxExecutionResult:
        """Validate locally first, then dispatch single-row execution to sandbox-runner."""
        clean_entrypoint = sanitize_identifier(entrypoint, field_name="entrypoint")
        clean_payload = sanitize_payload(payload)
        validate_code(code, entrypoint=clean_entrypoint)
        return self._post_execution(
            "/v1/run",
            {"code": code, "payload": clean_payload, "entrypoint": clean_entrypoint},
            timeout_seconds=timeout_seconds,
        )

    def run_batch_in_sandbox(
        self,
        code: str,
        rows: list[dict[str, Any]],
        *,
        entrypoint: str = "transform",
        timeout_seconds: float | None = None,
    ) -> SandboxExecutionResult:
        """Validate locally first, then dispatch batch execution to sandbox-runner."""
        clean_entrypoint = sanitize_identifier(entrypoint, field_name="entrypoint")
        if type(rows) is not list or not rows:
            raise SanitizationError(
                "Batch rows must be a non-empty list of row objects.",
                field="rows",
                reason="invalid_batch_rows",
            )
        if len(rows) > MAX_BATCH_ROWS:
            raise SanitizationError(
                f"Batch exceeds maximum allowed row count of {MAX_BATCH_ROWS}.",
                field="rows",
                reason="max_rows_exceeded",
            )
        clean_rows = [sanitize_payload(row) for row in rows]
        validate_code(code, entrypoint=clean_entrypoint)
        return self._post_execution(
            "/v1/run-batch",
            {"code": code, "rows": clean_rows, "entrypoint": clean_entrypoint},
            timeout_seconds=timeout_seconds,
        )


__all__ = ["RemoteSandboxClient"]
