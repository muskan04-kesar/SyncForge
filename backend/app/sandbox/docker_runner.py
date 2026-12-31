"""Ephemeral, locked-down Docker container executor for untrusted mapping scripts.

This module forms Layer 3 of SyncForge's defense-in-depth pipeline. Before
invoking Docker, it unconditionally re-validates inputs via Layer 1
(``sanitizer``) and Layer 2 (``ast_guard``), ensuring fail-closed isolation
even when called outside the HTTP API layer.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.security.ast_guard import validate_code
from app.security.sanitizer import SanitizationError, sanitize_identifier, sanitize_payload

DEFAULT_SANDBOX_IMAGE = "syncforge-sandbox:latest"
SANDBOX_HELPERS_PATH = Path(__file__).resolve().with_name("sandbox_helpers.py")
IMAGE_NAME_PATTERN = re.compile(
    r"^(?:[a-zA-Z0-9][a-zA-Z0-9_.-]*(?::\d+)?(?:/[a-zA-Z0-9_.-]+)*"
    r"(?::[a-zA-Z0-9_.-]+|@sha256:[a-f0-9]{64})?|sha256:[a-f0-9]{64})$"
)
DIGEST_PINNED_PATTERN = re.compile(r"(?:^sha256:[a-f0-9]{64}$|@sha256:[a-f0-9]{64}$)")
RUNTIME_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
SANDBOX_LABEL_KEY = "syncforge.sandbox"
SANDBOX_CREATED_AT_LABEL_KEY = "syncforge.created_at"
MAX_TIMEOUT_SECONDS = 15.0
MIN_TIMEOUT_SECONDS = 0.1
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_OUTPUT_BYTES = 262_144  # 256 KiB
MAX_BATCH_ROWS = 500


class SandboxExecutionError(RuntimeError):
    """Base error for sandbox orchestration failures."""


class SandboxTimeoutError(SandboxExecutionError):
    """Raised when container execution exceeds its wall-clock deadline."""


class SandboxUnavailableError(SandboxExecutionError):
    """Raised when the Docker CLI or daemon is unavailable."""


class SandboxBusyError(SandboxUnavailableError):
    """Raised without waiting when all sandbox runner concurrency slots are saturated."""

    def __init__(self, message: str, *, retry_after_seconds: int = 1) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class SandboxExecutionResult(BaseModel):
    """Structured outcome returned from an ephemeral sandbox run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    success: bool
    output: dict[str, Any] | None = None
    error: str | None = None
    error_type: str | None = None
    error_line: int | None = None
    error_code_line: str | None = None
    duration_ms: float
    container_id: str
    stdout_log: str = ""


def is_digest_pinned_image(image_name: str) -> bool:
    """Return True if an image reference is pinned to an immutable SHA-256 digest."""
    return bool(DIGEST_PINNED_PATTERN.search(image_name.strip()))


class DockerSandboxRunner:
    """Executes validated Python mapping scripts inside ephemeral locked-down containers."""

    def __init__(
        self,
        *,
        image_name: str = DEFAULT_SANDBOX_IMAGE,
        default_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_timeout: float = MAX_TIMEOUT_SECONDS,
        memory_limit: str = "128m",
        cpu_limit: str = "0.5",
        pids_limit: int = 32,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        helpers_path: Path | None = None,
        runtime: str = "",
        mount_helpers: bool = True,
        require_digest: bool = False,
    ) -> None:
        cleaned_image = image_name.strip()
        if not IMAGE_NAME_PATTERN.fullmatch(cleaned_image):
            raise ValueError(f"Invalid sandbox image reference: '{image_name}'.")
        if require_digest and not is_digest_pinned_image(cleaned_image):
            raise ValueError(
                f"Sandbox image '{cleaned_image}' must be pinned by @sha256 digest."
            )
        cleaned_runtime = runtime.strip()
        if cleaned_runtime and not RUNTIME_NAME_PATTERN.fullmatch(cleaned_runtime):
            raise ValueError(f"Invalid sandbox container runtime: '{runtime}'.")
        if pids_limit < 1 or pids_limit > 128:
            raise ValueError("pids_limit must be between 1 and 128.")
        self.image_name = cleaned_image
        self.default_timeout = default_timeout
        self.max_timeout = max_timeout
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.pids_limit = pids_limit
        self.max_output_bytes = max_output_bytes
        self.helpers_path = (helpers_path or SANDBOX_HELPERS_PATH).resolve()
        self.runtime = cleaned_runtime
        self.mount_helpers = mount_helpers
        self.require_digest = require_digest

    @staticmethod
    def is_docker_available() -> bool:
        """Return True if the Docker CLI exists and the daemon responds cleanly."""
        docker_bin = shutil.which("docker")
        if not docker_bin:
            return False
        try:
            proc = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                timeout=2.0,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def build_docker_command(self, container_name: str, *, docker_bin: str = "docker") -> list[str]:
        """Construct the zero-trust ``docker run`` CLI argument vector."""
        cmd = [
            docker_bin,
            "run",
            "--rm",
            "--init",
            "--interactive",
            "--name",
            container_name,
            "--label",
            f"{SANDBOX_LABEL_KEY}=true",
            "--label",
            f"{SANDBOX_CREATED_AT_LABEL_KEY}={int(time.time())}",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=16m",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user=65532:65532",
            "--ipc=none",
            "--pids-limit",
            str(self.pids_limit),
            "--memory",
            self.memory_limit,
            "--memory-swap",
            self.memory_limit,
            "--cpus",
            self.cpu_limit,
            "--ulimit",
            "nofile=64:64",
            "--ulimit",
            "fsize=1048576:1048576",
            "--ulimit",
            "core=0:0",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTHONUNBUFFERED=1",
            "--env",
            "PYTHONNOUSERSITE=1",
        ]
        if self.runtime:
            cmd.append(f"--runtime={self.runtime}")
        if self.mount_helpers:
            cmd.extend(["-v", f"{self.helpers_path}:/app/sandbox_helpers.py:ro"])
        cmd.append(self.image_name)
        return cmd

    def _execute_envelope(
        self,
        envelope: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> SandboxExecutionResult:
        if self.mount_helpers and not self.helpers_path.is_file():
            raise SandboxUnavailableError(
                f"Required read-only sandbox_helpers module not found at '{self.helpers_path}'."
            )

        raw_timeout = self.default_timeout if timeout_seconds is None else float(timeout_seconds)
        timeout = max(MIN_TIMEOUT_SECONDS, min(raw_timeout, self.max_timeout))

        docker_bin = shutil.which("docker")
        if not docker_bin:
            raise SandboxUnavailableError("Docker CLI is not installed or not available on PATH.")

        container_name = f"syncforge-sbx-{uuid.uuid4().hex[:16]}"
        cmd = self.build_docker_command(container_name, docker_bin=docker_bin)
        envelope_bytes = json.dumps(envelope, allow_nan=False).encode("utf-8")

        start = time.perf_counter()
        needs_force_cleanup = True

        try:
            proc = subprocess.run(
                cmd,
                input=envelope_bytes,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            needs_force_cleanup = False
        except subprocess.TimeoutExpired as exc:
            raise SandboxTimeoutError(
                f"Sandbox execution timed out after {timeout:.2f}s (container '{container_name}')."
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise SandboxExecutionError(f"Failed to launch sandbox container: {exc}") from exc
        finally:
            if needs_force_cleanup:
                self._force_remove_container(docker_bin, container_name)

        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        stdout_bytes = (proc.stdout or b"")[: self.max_output_bytes]
        stderr_bytes = (proc.stderr or b"")[: self.max_output_bytes]
        stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()

        stderr_lower = stderr_text.lower()
        if proc.returncode == 125 or (
            proc.returncode != 0
            and any(
                hint in stderr_lower
                for hint in (
                    "failed to connect to the docker api",
                    "cannot connect to the docker daemon",
                    "error during connect",
                    "is the docker daemon running",
                )
            )
        ):
            raise SandboxUnavailableError(
                f"Docker daemon or image error (exit {proc.returncode}): "
                f"{stderr_text[:300] or 'unable to start container'}"
            )
        if proc.returncode == 137:
            return SandboxExecutionResult(
                success=False,
                error="Container terminated by kernel (possible OOM or resource limit breach).",
                error_type="ResourceLimitExceeded",
                duration_ms=duration_ms,
                container_id=container_name,
            )
        if proc.returncode != 0 and not stdout_text:
            return SandboxExecutionResult(
                success=False,
                error=stderr_text[:300] or f"Container exited with non-zero status {proc.returncode}.",
                error_type="ContainerRuntimeError",
                duration_ms=duration_ms,
                container_id=container_name,
            )

        try:
            parsed = json.loads(stdout_text)
        except json.JSONDecodeError:
            return SandboxExecutionResult(
                success=False,
                error="Sandbox returned malformed non-JSON output.",
                error_type="InvalidSandboxOutput",
                duration_ms=duration_ms,
                container_id=container_name,
            )

        if not isinstance(parsed, dict) or "success" not in parsed:
            return SandboxExecutionResult(
                success=False,
                error="Sandbox response envelope missing required fields.",
                error_type="InvalidSandboxOutput",
                duration_ms=duration_ms,
                container_id=container_name,
            )

        return SandboxExecutionResult(
            success=bool(parsed.get("success")),
            output=parsed.get("output") if isinstance(parsed.get("output"), dict) else None,
            error=parsed.get("error"),
            error_type=parsed.get("error_type"),
            error_line=parsed.get("error_line") if isinstance(parsed.get("error_line"), int) else None,
            error_code_line=(
                parsed.get("error_code_line")[:200]
                if isinstance(parsed.get("error_code_line"), str)
                else None
            ),
            duration_ms=duration_ms,
            container_id=container_name,
            stdout_log=str(parsed.get("stdout_log", ""))[:8_192],
        )

    def run_in_sandbox(
        self,
        code: str,
        payload: dict[str, Any],
        *,
        entrypoint: str = "transform",
        timeout_seconds: float | None = None,
    ) -> SandboxExecutionResult:
        """Validate code & single-row payload, then run inside an isolated ephemeral container."""
        clean_entrypoint = sanitize_identifier(entrypoint, field_name="entrypoint")
        clean_payload = sanitize_payload(payload)
        validate_code(code, entrypoint=clean_entrypoint)
        return self._execute_envelope(
            {
                "code": code,
                "payload": clean_payload,
                "entrypoint": clean_entrypoint,
            },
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
        """Validate code & full batch of rows, then execute column helpers in one isolated container."""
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
        return self._execute_envelope(
            {
                "code": code,
                "rows": clean_rows,
                "entrypoint": clean_entrypoint,
            },
            timeout_seconds=timeout_seconds,
        )

    @staticmethod
    def _force_remove_container(docker_bin: str, container_name: str) -> None:
        """Best-effort forced removal of any lingering timed-out container."""
        # Retry briefly if docker rm runs while the daemon is still committing ContainerCreate.
        for delay in (0.0, 0.3, 0.6, 1.0):
            if delay > 0.0:
                time.sleep(delay)
            try:
                proc = subprocess.run(
                    [docker_bin, "rm", "-f", container_name],
                    capture_output=True,
                    timeout=5.0,
                    check=False,
                )
                if proc.returncode == 0:
                    return
            except (OSError, subprocess.SubprocessError):
                return

    @classmethod
    def reap_orphaned_containers(
        cls,
        *,
        max_age_seconds: int = 30,
        docker_bin: str | None = None,
        now_epoch: int | None = None,
    ) -> list[str]:
        """Kill and remove lingering containers labeled ``syncforge.sandbox=true`` past max age."""
        resolved_docker = docker_bin or shutil.which("docker")
        if not resolved_docker:
            return []

        current_epoch = int(time.time()) if now_epoch is None else int(now_epoch)
        try:
            proc = subprocess.run(
                [
                    resolved_docker,
                    "ps",
                    "-a",
                    "--filter",
                    f"label={SANDBOX_LABEL_KEY}=true",
                    "--format",
                    "{{.ID}}\t{{.Names}}\t{{.Label \"syncforge.created_at\"}}",
                ],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []

        if proc.returncode != 0:
            return []

        reaped: list[str] = []
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split("\t")
            container_ref = parts[1].strip() if len(parts) > 1 and parts[1].strip() else parts[0].strip()
            created_raw = parts[2].strip() if len(parts) > 2 else ""
            try:
                created_epoch = int(created_raw)
            except ValueError:
                created_epoch = 0

            age_seconds = current_epoch - created_epoch
            if max_age_seconds <= 0 or age_seconds >= max_age_seconds:
                cls._force_remove_container(resolved_docker, container_ref)
                reaped.append(container_ref)
        return reaped
