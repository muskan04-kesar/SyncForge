"""Tests for split sandbox-runner service, RemoteSandboxClient, socket-proxy Compose topology,
digest pinning, optional gVisor --runtime=runsc, orphan reaper, and end-to-end eval via runner.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest
import uvicorn
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import DEFAULT_SANDBOX_IMAGE_DIGEST, Settings, is_digest_pinned_image
from app.sandbox.docker_runner import (
    DockerSandboxRunner,
    SandboxExecutionResult,
    SandboxTimeoutError,
)
from app.sandbox.remote_client import RemoteSandboxClient
from app.sandbox_runner_service import create_runner_app

MESSY_TESTSET_DIR = REPO_ROOT / "messy_testset"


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


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _LiveUvicornRunnerServer:
    """In-process ephemeral uvicorn HTTP server for testing RemoteSandboxClient over real loopback TCP."""

    def __init__(self, runner_app: Any) -> None:
        self.port = _free_tcp_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(
            runner_app,
            host="127.0.0.1",
            port=self.port,
            log_level="error",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> _LiveUvicornRunnerServer:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self._server.started:
            raise RuntimeError("Ephemeral sandbox-runner uvicorn server failed to start.")
        return self

    def __exit__(self, *_args: Any) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


# ---------------------------------------------------------------------------
# 1. Compose & Dockerfile Architecture Isolation Tests
# ---------------------------------------------------------------------------


class TestComposeAndDockerfileIsolation:
    def test_compose_has_no_docker_sock_on_api_and_isolates_socket_proxy(self) -> None:
        compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
        )
        services = compose["services"]
        networks = compose["networks"]

        # 1. api MUST have zero docker.sock mount, zero group_add, zero host ports, and use sandbox-runner URL
        api_cfg = services["api"]
        assert "ports" not in api_cfg
        assert "group_add" not in api_cfg
        for vol in api_cfg.get("volumes", []):
            assert "docker.sock" not in str(vol)
        api_env = api_cfg["environment"]
        runner_url_default = str(api_env["SANDBOX_RUNNER_URL"]).split(":-")[-1].rstrip("}")
        assert runner_url_default == "http://sandbox-runner:8080"
        assert "SANDBOX_RUNNER_TOKEN" in api_env
        assert is_digest_pinned_image(str(api_env["SANDBOX_IMAGE"]).split(":-")[-1].rstrip("}"))
        assert str(api_env["SANDBOX_REQUIRE_DIGEST"]).lower().endswith("true}") or api_env[
            "SANDBOX_REQUIRE_DIGEST"
        ] is True

        # api can reach internal + sandbox nets, NEVER docker-socket-proxy network
        api_nets = set(api_cfg["networks"])
        assert "syncforge_sandbox" in api_nets
        assert "syncforge_docker_proxy" not in api_nets

        # 2. sandbox-runner has NO direct docker.sock, calls docker-socket-proxy, and pins digest
        runner_cfg = services["sandbox-runner"]
        assert "ports" not in runner_cfg
        for vol in runner_cfg.get("volumes", []):
            assert "docker.sock" not in str(vol)
        runner_env = runner_cfg["environment"]
        assert runner_env["DOCKER_HOST"] == "tcp://docker-socket-proxy:2375"
        assert "SANDBOX_RUNNER_TOKEN" in runner_env
        assert "SANDBOX_RUNTIME" in runner_env
        runner_img_default = str(runner_env["SANDBOX_IMAGE"]).split(":-")[-1].rstrip("}")
        assert is_digest_pinned_image(runner_img_default)
        assert ":latest" not in runner_img_default
        assert set(runner_cfg["networks"]) == {"syncforge_sandbox", "syncforge_docker_proxy"}

        # 3. docker-socket-proxy is the ONLY service with docker.sock:ro, strictly restricted & internal
        proxy_cfg = services["docker-socket-proxy"]
        assert "ports" not in proxy_cfg
        assert "@sha256:" in proxy_cfg["image"]
        assert "/var/run/docker.sock:/var/run/docker.sock:ro" in proxy_cfg["volumes"]
        proxy_env = proxy_cfg["environment"]
        assert str(proxy_env["CONTAINERS"]) == "1"
        assert str(proxy_env["POST"]) == "1"
        assert str(proxy_env["ALLOW_START"]) == "1"
        assert str(proxy_env["ALLOW_STOP"]) == "1"
        for blocked_cap in ("EXEC", "BUILD", "COMMIT", "IMAGES", "NETWORKS", "VOLUMES", "SYSTEM", "SWARM", "SECRETS"):
            assert str(proxy_env[blocked_cap]) == "0"
        assert set(proxy_cfg["networks"]) == {"syncforge_docker_proxy"}

        # 4. Sandbox and socket-proxy networks are strictly internal: true (no internet egress)
        assert networks["syncforge_sandbox"]["internal"] is True
        assert networks["syncforge_docker_proxy"]["internal"] is True

    def test_dockerfile_api_removes_docker_cli_while_dockerfile_runner_is_isolated(self) -> None:
        api_df = (REPO_ROOT / "backend" / "Dockerfile.api").read_text(encoding="utf-8")
        assert "docker:27-cli" not in api_df
        assert "/usr/local/bin/docker" not in api_df
        assert "USER 10001:10001" in api_df

        runner_df = (REPO_ROOT / "backend" / "Dockerfile.runner").read_text(encoding="utf-8")
        assert "docker:27-cli" in runner_df
        assert "app.sandbox_runner_service:app" in runner_df
        assert "USER 10002:10002" in runner_df
        assert "agents" not in runner_df
        assert "redis_store" not in runner_df

        assert (REPO_ROOT / "SECURITY.md").is_file()


# ---------------------------------------------------------------------------
# 2. Runner Auth, Size Caps, Semaphore, gVisor Flag, Digest Pinning & Reaper
# ---------------------------------------------------------------------------


class TestRunnerSecurityAndRuntimeControls:
    def test_config_pins_sandbox_image_by_digest_and_validates_runtime(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("SANDBOX_IMAGE", raising=False)
        monkeypatch.delenv("SANDBOX_RUNTIME", raising=False)

        settings = Settings(_env_file=None)
        assert settings.sandbox_image == DEFAULT_SANDBOX_IMAGE_DIGEST
        assert is_digest_pinned_image(settings.sandbox_image) is True
        assert ":latest" not in settings.sandbox_image

        ci_digest = "sha256:" + ("a" * 64)
        monkeypatch.setenv("SANDBOX_IMAGE", ci_digest)
        ci_settings = Settings(_env_file=None, SANDBOX_REQUIRE_DIGEST=True)
        assert ci_settings.sandbox_image == ci_digest
        assert is_digest_pinned_image(ci_settings.sandbox_image) is True

        strict_ok = Settings(
            _env_file=None,
            SANDBOX_REQUIRE_DIGEST=True,
            SANDBOX_IMAGE=DEFAULT_SANDBOX_IMAGE_DIGEST,
        )
        assert is_digest_pinned_image(strict_ok.sandbox_image)

        with pytest.raises(ValueError, match="pinned by @sha256 digest"):
            Settings(
                _env_file=None,
                SANDBOX_REQUIRE_DIGEST=True,
                SANDBOX_IMAGE="syncforge-sandbox:latest",
            )

        assert Settings(_env_file=None, SANDBOX_RUNTIME="runsc").sandbox_runtime == "runsc"
        with pytest.raises(ValueError, match="Invalid SANDBOX_RUNTIME"):
            Settings(_env_file=None, SANDBOX_RUNTIME="runsc --privileged")

    def test_build_docker_command_supports_optional_gvisor_runtime_and_labels(self) -> None:
        runner = DockerSandboxRunner(
            image_name=DEFAULT_SANDBOX_IMAGE_DIGEST,
            runtime="runsc",
            mount_helpers=False,
            require_digest=True,
        )
        cmd = runner.build_docker_command("syncforge-sbx-gvisor-1")
        assert "--runtime=runsc" in cmd
        assert "syncforge.sandbox=true" in cmd
        assert any(arg.startswith("syncforge.created_at=") for arg in cmd)
        assert "--network=none" in cmd
        assert "--read-only" in cmd
        assert "--cap-drop=ALL" in cmd
        assert "--security-opt=no-new-privileges:true" in cmd
        assert "--user=65532:65532" in cmd
        assert cmd[-1] == DEFAULT_SANDBOX_IMAGE_DIGEST
        assert not any(":/app/sandbox_helpers.py:ro" in arg for arg in cmd)

    def test_runner_rejects_missing_or_invalid_bearer_token_and_fails_closed_if_unset(
        self,
    ) -> None:
        mock_runner = MagicMock(spec=DockerSandboxRunner)
        mock_runner.image_name = DEFAULT_SANDBOX_IMAGE_DIGEST
        mock_runner.runtime = ""
        mock_runner.is_docker_available.return_value = True
        mock_runner.run_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={"a": 1},
            duration_ms=2.0,
            container_id="syncforge-sbx-auth-ok",
        )

        # Fail CLOSED if runner booted without SANDBOX_RUNNER_TOKEN
        unconfigured = create_runner_app(
            Settings(_env_file=None, SANDBOX_RUNNER_TOKEN=None),
            runner=mock_runner,
        )
        r_unconf = TestClient(unconfigured).post(
            "/v1/run",
            json={"code": "def transform(p):\n    return p", "payload": {"a": 1}},
        )
        assert r_unconf.status_code == 503

        # Reject missing or wrong Bearer token with 401
        secured = create_runner_app(
            Settings(_env_file=None, SANDBOX_RUNNER_TOKEN="runner-secret-xyz"),
            runner=mock_runner,
        )
        client = TestClient(secured)
        assert client.get("/health").status_code == 200

        missing_tok = client.post(
            "/v1/run",
            json={"code": "def transform(p):\n    return p", "payload": {"a": 1}},
        )
        assert missing_tok.status_code == 401

        wrong_tok = client.post(
            "/v1/run",
            headers={"Authorization": "Bearer wrong-token"},
            json={"code": "def transform(p):\n    return p", "payload": {"a": 1}},
        )
        assert wrong_tok.status_code == 401
        mock_runner.run_in_sandbox.assert_not_called()

        # Valid token succeeds cleanly
        valid_tok = client.post(
            "/v1/run",
            headers={"Authorization": "Bearer runner-secret-xyz"},
            json={"code": "def transform(p):\n    return p", "payload": {"a": 1}},
        )
        assert valid_tok.status_code == 200
        assert valid_tok.json()["output"] == {"a": 1}
        mock_runner.run_in_sandbox.assert_called_once()

    def test_runner_enforces_request_size_limit_and_concurrency_semaphore(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def _blocking_run(*_args: Any, **_kwargs: Any) -> SandboxExecutionResult:
            entered.set()
            release.wait(timeout=5.0)
            return SandboxExecutionResult(
                success=True,
                output={"ok": True},
                duration_ms=5.0,
                container_id="syncforge-sbx-sem-1",
            )

        mock_runner = MagicMock(spec=DockerSandboxRunner)
        mock_runner.image_name = DEFAULT_SANDBOX_IMAGE_DIGEST
        mock_runner.runtime = ""
        mock_runner.is_docker_available.return_value = True
        mock_runner.run_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={"a": 1},
            duration_ms=2.0,
            container_id="syncforge-sbx-auth-ok",
        )
        mock_runner.run_in_sandbox.side_effect = _blocking_run

        settings = Settings(
            _env_file=None,
            SANDBOX_RUNNER_TOKEN="runner-secret-sem",
            RUNNER_MAX_REQUEST_BYTES=1024,
            RUNNER_MAX_CONCURRENCY=1,
            RUNNER_QUEUE_TIMEOUT_SECONDS=0.05,
        )
        runner_app = create_runner_app(settings, runner=mock_runner)
        headers = {"Authorization": "Bearer runner-secret-sem"}
        client = TestClient(runner_app)

        # Oversized payload rejected with HTTP 413 before reaching runner
        oversized = {
            "code": "def transform(p):\n    return p",
            "payload": {"blob": "x" * 2048},
        }
        assert client.post("/v1/run", headers=headers, json=oversized).status_code == 413
        mock_runner.run_in_sandbox.assert_not_called()

        # Semaphore limits concurrency to 1; overlapping caller receives HTTP 429
        small_req = {"code": "def transform(p):\n    return p", "payload": {"a": 1}}
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(client.post, "/v1/run", headers=headers, json=small_req)
            assert entered.wait(timeout=3.0)
            fut2 = pool.submit(client.post, "/v1/run", headers=headers, json=small_req)
            resp2 = fut2.result(timeout=3.0)
            release.set()
            resp1 = fut1.result(timeout=3.0)

        assert resp1.status_code == 200
        assert resp2.status_code == 429
        assert resp2.json()["detail"]["error_type"] == "RunnerBusy"

    def test_orphan_reaper_kills_stale_and_unlabeled_age_containers_preserving_fresh(
        self,
    ) -> None:
        ps_stdout = (
            "cid111\tsyncforge-sbx-stale\t900\n"
            "cid222\tsyncforge-sbx-fresh\t990\n"
            "cid333\tsyncforge-sbx-corrupt\tnot-an-int\n"
        )
        removed: list[str] = []

        def _fake_run(cmd: list[str], **_kwargs: Any) -> MagicMock:
            if cmd[1] == "ps":
                return MagicMock(returncode=0, stdout=ps_stdout, stderr="")
            if cmd[1] == "rm":
                removed.append(cmd[3])
                return MagicMock(returncode=0, stdout=cmd[3], stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", side_effect=_fake_run),
        ):
            reaped = DockerSandboxRunner.reap_orphaned_containers(
                max_age_seconds=30,
                now_epoch=1000,
            )

        assert reaped == ["syncforge-sbx-stale", "syncforge-sbx-corrupt"]
        assert removed == ["syncforge-sbx-stale", "syncforge-sbx-corrupt"]

        # On startup (max_age_seconds=0), all labeled containers are reaped
        removed.clear()
        with (
            patch("app.sandbox.docker_runner.shutil.which", return_value="docker"),
            patch("app.sandbox.docker_runner.subprocess.run", side_effect=_fake_run),
        ):
            reaped_all = DockerSandboxRunner.reap_orphaned_containers(
                max_age_seconds=0,
                now_epoch=1000,
            )
        assert reaped_all == [
            "syncforge-sbx-stale",
            "syncforge-sbx-fresh",
            "syncforge-sbx-corrupt",
        ]


# ---------------------------------------------------------------------------
# 3. Live Docker Integration: Remote Client, Timeout Cleanup, Orphan Reaper & Eval
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _live_docker_ready(),
    reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
)
class TestLiveSandboxRunnerService:
    def test_remote_client_executes_rejects_unauth_cleans_timeout_reaps_orphans_and_runs_eval(
        self,
    ) -> None:
        docker_bin = shutil.which("docker")
        assert docker_bin is not None
        image_id = subprocess.run(
            [docker_bin, "image", "inspect", "syncforge-sandbox:latest", "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=True,
        ).stdout.strip()

        token = "live-runner-shared-secret"
        runner_settings = Settings(
            _env_file=None,
            SANDBOX_IMAGE=image_id,
            SANDBOX_REQUIRE_DIGEST=True,
            SANDBOX_MOUNT_HELPERS=False,
            SANDBOX_RUNNER_TOKEN=token,
            RUNNER_MAX_CONCURRENCY=4,
            ORPHAN_REAPER_INTERVAL_SECONDS=30,
            ORPHAN_MAX_AGE_SECONDS=30,
        )
        runner_app = create_runner_app(runner_settings)

        with _LiveUvicornRunnerServer(runner_app) as server:
            remote = RemoteSandboxClient(base_url=server.base_url, token=token)
            assert remote.is_docker_available() is True

            # 1. Unauthorized direct HTTP request without token returns 401
            import httpx

            unauth = httpx.post(
                f"{server.base_url}/v1/run",
                json={"code": "def transform(p):\n    return p", "payload": {"a": 1}},
                timeout=3.0,
            )
            assert unauth.status_code == 401

            # 2. Live execution via RemoteSandboxClient using baked-in sandbox_helpers (mount_helpers=False)
            res = remote.run_batch_in_sandbox(
                (
                    "def transform(rows, h):\n"
                    "    amts, fl = h.parse_money([r.get('amt') for r in rows], quantize_2dp=True, column='amt')\n"
                    "    return {'rows': [{'amt': str(a)} for a in amts], 'flags': fl}\n"
                ),
                [{"amt": "$12.345"}],
            )
            assert res.success is True
            assert res.output == {"rows": [{"amt": "12.35"}], "flags": []}

            # 3. Forced-timeout container through RemoteSandboxClient is killed and removed
            with pytest.raises(SandboxTimeoutError):
                remote.run_in_sandbox(
                    "def transform(p):\n    for _ in range(10**9):\n        pass\n    return p",
                    {"x": 1},
                    timeout_seconds=1.0,
                )

            ps_timeout = subprocess.run(
                [
                    docker_bin,
                    "ps",
                    "-a",
                    "--filter",
                    "label=syncforge.sandbox=true",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=True,
            )
            assert ps_timeout.stdout.strip() == ""

            # 4. Live orphan reaper removes stale labeled container
            orphan_name = "syncforge-sbx-live-orphan"
            subprocess.run(
                [
                    docker_bin,
                    "run",
                    "-d",
                    "--name",
                    orphan_name,
                    "--label",
                    "syncforge.sandbox=true",
                    "--label",
                    "syncforge.created_at=100",
                    "--network=none",
                    "--user=65532:65532",
                    "--entrypoint",
                    "/opt/venv/bin/python",
                    image_id,
                    "-c",
                    "import time; time.sleep(120)",
                ],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=True,
            )
            try:
                reaped = DockerSandboxRunner.reap_orphaned_containers(max_age_seconds=30)
                assert orphan_name in reaped
            finally:
                subprocess.run([docker_bin, "rm", "-f", orphan_name], capture_output=True, check=False)

            # 5. End-to-end eval passes cleanly through the isolated sandbox-runner service
            if MESSY_TESTSET_DIR.is_dir():
                from eval.score import run_evaluation

                eval_settings = Settings(
                    _env_file=None,
                    SANDBOX_IMAGE=image_id,
                    SANDBOX_RUNNER_URL=server.base_url,
                    SANDBOX_RUNNER_TOKEN=token,
                )
                report = run_evaluation(
                    testset_dir=MESSY_TESTSET_DIR,
                    mode="deterministic",
                    settings_override=eval_settings,
                )
                summary = report["summary"]
                assert summary["files_verified"] == summary["total_files"] == 12
                assert summary["overall_accuracy_pct"] >= 99.0
                assert summary["total_pii_leaks"] == 0
