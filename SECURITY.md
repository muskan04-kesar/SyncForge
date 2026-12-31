# SyncForge Security Architecture & Threat Model

SyncForge is designed to synthesize and verify data transformation pipelines over messy customer exports (`.csv`, `.json`, `.jsonl`) without exposing raw customer PII to external LLMs, giving the public web API direct Docker socket access, or running untrusted LLM-generated code on any application host.

---

## 1. Trust Boundaries & Deployment Topology

```text
Internet / Browsers
   │  HTTPS (80/443 only; request body <= 2 MB; overwrites X-Forwarded-For)
   ▼
[ caddy ] (172.28.0.2, syncforge_internal)
   │  HTTP + verified client IP
   ▼
[ api ] (UID 10001, read-only rootfs, cap-drop ALL, NO docker binary, NO docker.sock)
   │  ├──▶ [ redis ] (syncforge_internal only, password auth, noeviction)
   │  ├──▶ External Gemini HTTPS API (structural metadata + canary-scanned prompts ONLY)
   │  └──▶ HTTP + Bearer SANDBOX_RUNNER_TOKEN over syncforge_sandbox (internal: true)
   ▼
[ sandbox-runner ] (UID 10002, read-only rootfs, cap-drop ALL, NO internet access, semaphore <= 4)
   │  DOCKER_HOST=tcp://docker-socket-proxy:2375 over syncforge_docker_proxy (internal: true)
   ▼
[ docker-socket-proxy ] (tecnativa/docker-socket-proxy, EXEC=0, BUILD=0, IMAGES=0, VOLUMES=0, NETWORKS=0)
   │  /var/run/docker.sock:ro
   ▼
[ Host Docker Daemon / Optional Rootless + gVisor (--runtime=runsc) ]
   └──▶ Ephemeral syncforge-sandbox@sha256:... (UID 65532, --network=none, --read-only,
        --cap-drop=ALL, no-new-privileges, --ipc=none, --pids-limit 32, --memory 128m, --cpus 0.5)
```

### Core Privilege Separation Guarantees
1. **No Docker Socket or Docker CLI on Web API (`api`)**: `api` runs as non-root `10001:10001`, has no `/var/run/docker.sock` mount, no `DOCKER_GID`, and no Docker CLI binary in `backend/Dockerfile.api`. Compromising `api` cannot spawn privileged containers or mount host filesystems.
2. **Internal-Only Sandbox & Proxy Networks**: Both `syncforge_sandbox` and `syncforge_docker_proxy` are declared `internal: true` (no internet egress). `api` cannot reach `docker-socket-proxy` directly because they share no network.
3. **Restricted Socket Proxy ACLs**: `docker-socket-proxy` denies image pulls/builds (`IMAGES=0`, `BUILD=0`), volume mounts (`VOLUMES=0`), network changes (`NETWORKS=0`), daemon introspection (`SYSTEM=0`), swarm/secrets (`SWARM=0`, `SERVICES=0`, `SECRETS=0`), and exec sessions (`EXEC=0`), allowing only container lifecycle operations (`CONTAINERS=1`, `POST=1`, `ALLOW_START=1`, `ALLOW_STOP=1`, `PING=1`, `INFO=1`, `VERSION=1`).
4. **Immutable Digest Pinning**: `SANDBOX_IMAGE` is pinned by SHA-256 digest (`@sha256:...`) with `SANDBOX_REQUIRE_DIGEST=true`, eliminating mutable `:latest` tag substitution.

---

## 2. Threat Model & Layer-by-Layer Defenses

### Threat A — Malicious or Crafted Input Files (`.csv`, `.json`, `.jsonl`, API Payloads)
| Attack Vector | Layer / Control | What Is Blocked |
|---|---|---|
| Prototype pollution (`__proto__`, `constructor`, `prototype`), NoSQL operators (`$where`, `$regex`), invalid field identifiers | Layer 1 ([`sanitizer.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/security/sanitizer.py)) + Pydantic `extra="forbid"` | Rejected fail-closed before LLM or sandbox execution (`HTTP 400` / `422`). |
| Trojan Source / Bidi override control characters (`U+202E`, etc.) and control bytes | Layer 1 `sanitizer.py` | Rejected in schemas, keys, strings, and headers. |
| Oversized payload / zip-bomb / JSON bomb / deep nesting DoS | Caddy (`max_size 2MB`), `sanitizer.py` (256 KiB payload, depth 16, 10k nodes), runner `_MaxBodySizeMiddleware` (`HTTP 413`) | Rejected at edge proxy and service boundaries before parsing/execution. |
| `NaN` / `Infinity` JSON smuggling | `sanitizer.py` + `DockerSandboxRunner` `allow_nan=False` + sandbox Pydantic envelope | Rejected before and after container execution. |
| Raw customer PII exfiltrated to LLM (`map_schema`, `synthesize_code`, or repair tracebacks) | [`extract_structural_profile`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/agents/prompts.py) + [`llm_gateway.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/security/llm_gateway.py) `ValueCanaryIndex` | Zero raw cell values reach prompts; header values matching PII patterns (`SENSITIVE_HEADER_*`) and any canary substring match abort LLM dispatch (`PiiLeakError`), and traceback messages with data are replaced with `[REDACTED_SAMPLE_VALUE]`. |
| Abuse of synthesis quota, XFF header spoofing, LLM billing exhaustion | [`get_client_ip`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/main.py) + [`Caddyfile`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/Caddyfile) (`header_up X-Forwarded-For {remote_host}`) + Redis `SlidingWindowRateLimiter`, `DailyFreeQuotaGuard`, `GlobalSpendGuard` (`DAILY_SPEND_CAP_USD`, `GENERATION_ENABLED`) | Spoofed `X-Forwarded-For` from untrusted peers ignored; limits atomic via Redis Lua; Redis downtime fails closed (`HTTP 503`); spend & token caps stop runaway jobs. |
| Arbitrary caller-supplied code execution or slot exhaustion via `/test-sandbox` | [`connector_token.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/security/connector_token.py) + [`SandboxConcurrencyGuard`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/redis_store.py) + `TEST_SANDBOX_ENABLED` (prod default `false`) | Disabled routes return `HTTP 404`; when enabled, enforces HMAC-SHA256 `connector_token` over `{sha256(code), entrypoint, schema_fingerprint, exp}` (`HTTP 403` on missing/expired/tampered), `GENERATION_ENABLED` kill-switch (`HTTP 503`), 64 KiB body cap (`HTTP 413`), row cap (`20`), separate Redis rate limit, per-client concurrency `1`, and immediate non-waiting global concurrency rejection (`HTTP 429` + `Retry-After`). |

### Threat B — Untrusted LLM-Generated Code & Prompt Injection
| Attack Vector | Layer / Control | What Is Blocked |
|---|---|---|
| Prompt injection inside headers, field descriptions, or cached runtime errors | XML delimiters (`<untrusted_source_schema>`, `<untrusted_structural_profile>`, `<untrusted_runtime_error>`) + delimiter escaping + non-data structural feedback | Model sees sanitized metadata and invariant reason codes only, never raw sample values. |
| Forbidden imports (`os`, `sys`, `subprocess`, `socket`, `pydantic`), dynamic code (`eval`, `exec`, `compile`), dunder attribute escapes (`__class__`, `__subclasses__`, `.__globals__`), helper shadowing | Layer 2 [`ast_guard.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/security/ast_guard.py) + Layer 0 [`preflight.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/security/preflight.py) (re-verified on cache hits and inside `sandbox-runner`) | Blocked cleanly with structured `{code, line, message}` errors before any Docker container starts. |
| Container escape, network exfiltration, disk fill, fork bomb, privilege escalation inside Python sandbox | Layer 3 [`docker_runner.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/sandbox/docker_runner.py) + [`Dockerfile.sandbox`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/sandbox_image/Dockerfile.sandbox) | Ephemeral container runs as UID `65532`, `--network=none`, `--read-only`, `--tmpfs /tmp:noexec,nosuid,nodev,size=16m`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--ipc=none`, `--pids-limit 32`, `--memory 128m`, `--cpus 0.5`, `--ulimit`, optional `--runtime=runsc` (gVisor), plus in-process `_restricted_import`, `_MODULE_PROXIES`, `resource.setrlimit`, and Pydantic output validation. |
| Infinite CPU loop / container leak on runner crash | Hard wall-clock timeout -> `docker rm -f` + `reap_orphaned_containers()` on startup & periodic interval | Timed-out and orphaned `syncforge.sandbox=true` containers are force-killed and removed. |
| Silent data loss, financial rounding bugs, bogus PII guessing | Data-integrity verifier [`verifier.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/agents/verifier.py) (`I1`–`I4`) + pure-stdlib [`sandbox_helpers.py`](file:///c:/Users/H%20P/OneDrive/Desktop/SyncForge/backend/app/sandbox/sandbox_helpers.py) (`Decimal`, `ROUND_HALF_UP`) | Drops/blanks without matching `flags` / `dropped_rows` fail verification cleanly instead of silently corrupting customer data. |

---

## 3. Residual Risks & Operator Mitigations

1. **Shared Host Linux Kernel (Default `runc` Runtime)**:
   - *Risk*: While `syncforge-sandbox` strips all capabilities, blocks networking, mounts read-only, and runs inside AST + restricted-builtins + seccomp isolation, an unpatched Linux kernel syscall zero-day could allow escape from container to host.
   - *Mitigation*: Enable **gVisor** by setting `SANDBOX_RUNTIME=runsc`, run Docker in **rootless mode**, and/or isolate `sandbox-runner` + `docker-socket-proxy` on a dedicated sandbox VM with no secrets.
2. **Compromise of `sandbox-runner` Container**:
   - *Risk*: `tecnativa/docker-socket-proxy` grants `CONTAINERS=1` and `POST=1` (needed for `/containers/create`, `/attach`, `/start`, `/wait`, and `DELETE`). If `sandbox-runner` itself were compromised (e.g., via a uvicorn/FastAPI vulnerability), an attacker on `sandbox-runner` could create non-sandbox containers through the socket proxy.
   - *Mitigation*: `sandbox-runner` exposes no public port (`internal: true` networks only), requires Bearer `SANDBOX_RUNNER_TOKEN`, rejects requests >1 MiB, bounds concurrency, runs non-root read-only, holds zero API/DB secrets, and can be moved onto a dedicated ephemeral worker VM or rootless Docker daemon.
3. **Header Text Sent to LLM**:
   - *Risk*: Column headers and target field descriptions are treated as schema metadata and sent to Gemini (after XML escaping and PII-pattern scanning). If a customer puts sensitive plain text in a column header that does not match a regex PII detector (and looks like an ordinary identifier), that column header string is visible to the LLM.
   - *Mitigation*: `ValueCanaryIndex` checks headers against PII regexes (`SENSITIVE_HEADER_*`) and structural sanitizer rejects invalid characters; avoid embedding secrets or full customer strings in column header names.
4. **External Webhook / Browser Download Surface**:
   - *Risk*: Client-side CSV/JSON parsing happens locally in the browser; generated `.py` scripts are meant for customer review and deployment inside the customer's own Python/ETL environment.
   - *Mitigation*: UI renders code safely via React text nodes (no `dangerouslySetInnerHTML`) and outputs verified invariant metrics and flag reports (`verified_with_flags`) for human inspection before production rollout.
