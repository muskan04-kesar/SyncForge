"""SyncForge ephemeral container sandbox package."""

from typing import TYPE_CHECKING, Any

from app.sandbox.docker_runner import (
    DockerSandboxRunner,
    SandboxBusyError,
    SandboxExecutionError,
    SandboxExecutionResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
    is_digest_pinned_image,
)

if TYPE_CHECKING:
    from app.sandbox.remote_client import RemoteSandboxClient


def __getattr__(name: str) -> Any:
    if name == "RemoteSandboxClient":
        from app.sandbox.remote_client import RemoteSandboxClient

        return RemoteSandboxClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DockerSandboxRunner",
    "RemoteSandboxClient",
    "SandboxBusyError",
    "SandboxExecutionError",
    "SandboxExecutionResult",
    "SandboxTimeoutError",
    "SandboxUnavailableError",
    "is_digest_pinned_image",
]
