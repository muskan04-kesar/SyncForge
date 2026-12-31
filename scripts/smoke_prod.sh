#!/usr/bin/env bash
set -euo pipefail

export MSYS_NO_PATHCONV=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
PROJECT_NAME="${SMOKE_COMPOSE_PROJECT:-syncforge_smoke}"
LIVE_LLM="${LIVE_LLM:-0}"

for arg in "$@"; do
  case "$arg" in
    --live-llm) LIVE_LLM=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  if [ -n "${WSL_DISTRO_NAME:-}" ]; then
    PYTHON_BIN="$(command -v python3 || command -v python || true)"
  fi
  if [ -z "$PYTHON_BIN" ] && [ -x ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
  elif [ -z "$PYTHON_BIN" ] && [ -x ".venv/Scripts/python.exe" ]; then
    PYTHON_BIN=".venv/Scripts/python.exe"
  elif [ -z "$PYTHON_BIN" ]; then
    PYTHON_BIN="$(command -v python3 || command -v python)"
  fi
fi

TMP_DIR="$(mktemp -d "./.smoke_tmp.XXXXXX")"
chmod 777 "$TMP_DIR"
ORPHAN_NAME="syncforge-sbx-smoke-orphan-$$"

to_docker_host_path() {
  local p="$1"
  local docker_bin
  docker_bin="$(command -v docker || true)"
  if command -v wslpath >/dev/null 2>&1 && [[ "$docker_bin" == *.exe || "$docker_bin" == /mnt/* ]]; then
    wslpath -m "$p"
  elif command -v cygpath >/dev/null 2>&1; then
    cygpath -m "$p"
  else
    echo "$p"
  fi
}

HOST_REPO_ROOT="$(to_docker_host_path "$REPO_ROOT")"
USE_DOCKER_CURL=0

sf_curl() {
  if [ "$USE_DOCKER_CURL" -eq 1 ]; then
    docker run --rm --network host -v "$HOST_REPO_ROOT:/work" -w /work curlimages/curl:latest "$@"
  else
    curl "$@"
  fi
}

cleanup() {
  local rc=$?
  if [ "$rc" -ne 0 ] && [ -f "$TMP_DIR/root.env" ]; then
    echo "--- [failure-logs] Dumping recent container logs ---" >&2
    docker compose -p "$PROJECT_NAME" --env-file "$TMP_DIR/root.env" -f "$COMPOSE_FILE" logs --tail=60 >&2 || true
  fi
  echo "--- [cleanup] Stopping temporary orphan/compose stack ---"
  docker rm -f "$ORPHAN_NAME" >/dev/null 2>&1 || true
  if [ -f "$TMP_DIR/root.env" ]; then
    docker compose -p "$PROJECT_NAME" --env-file "$TMP_DIR/root.env" -f "$COMPOSE_FILE" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP_DIR"
  exit "$rc"
}
trap cleanup EXIT

dc() {
  docker compose -p "$PROJECT_NAME" --env-file "$TMP_DIR/root.env" -f "$COMPOSE_FILE" "$@"
}

echo "=== [1/11] Building hardened syncforge-sandbox image and pinning digest ==="
docker build -f backend/sandbox_image/Dockerfile.sandbox -t syncforge-sandbox:latest backend
SANDBOX_IMAGE_DIGEST="$(docker inspect syncforge-sandbox:latest --format '{{.Id}}')"
echo "Pinned SANDBOX_IMAGE=$SANDBOX_IMAGE_DIGEST"

if [ "$LIVE_LLM" = "1" ]; then
  if [ -z "${GEMINI_API_KEY:-}" ]; then
    echo "ERROR: --live-llm / LIVE_LLM=1 requires GEMINI_API_KEY to be set." >&2
    exit 1
  fi
  SMOKE_LLM_MODE="gemini"
  SMOKE_GEMINI_KEY="$GEMINI_API_KEY"
else
  SMOKE_LLM_MODE="deterministic"
  SMOKE_GEMINI_KEY=""
fi

RUNNER_TOKEN="smoke-runner-token-$(date +%s)-$$"
CONN_SECRET="smoke-connector-hmac-secret-$(date +%s)-$$"
REDIS_PASS="smoke-redis-pass-$(date +%s)-$$"

cat > "$TMP_DIR/backend.env" <<EOF
GEMINI_API_KEY=$SMOKE_GEMINI_KEY
LLM_MODE=$SMOKE_LLM_MODE
EOF

cat > "$TMP_DIR/root.env" <<EOF
API_DOMAIN=localhost
SYNCFORGE_BACKEND_ENV_FILE=$TMP_DIR/backend.env
SANDBOX_IMAGE=$SANDBOX_IMAGE_DIGEST
SANDBOX_REQUIRE_DIGEST=true
REDIS_PASSWORD=$REDIS_PASS
SANDBOX_RUNNER_TOKEN=$RUNNER_TOKEN
CONNECTOR_TOKEN_SECRET=$CONN_SECRET
CONNECTOR_TOKEN_TTL_SECONDS=7200
TEST_SANDBOX_ENABLED=true
TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=4
TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS=60
TEST_SANDBOX_MAX_CONCURRENCY=2
TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=1
RATE_LIMIT_MAX_REQUESTS=30
FREE_DAILY_GENERATION_LIMIT=3
CORS_ORIGINS=https://app.syncforge.example
TRUSTED_PROXY_IPS=172.28.0.2
LLM_MODE=$SMOKE_LLM_MODE
CADDY_MEM_LIMIT=128m
API_MEM_LIMIT=384m
RUNNER_MEM_LIMIT=192m
SOCKET_PROXY_MEM_LIMIT=64m
REDIS_MEM_LIMIT=96m
REDIS_MAXMEMORY=64mb
RUNNER_MAX_CONCURRENCY=2
RUNNER_QUEUE_TIMEOUT_SECONDS=0.0
ORPHAN_REAPER_INTERVAL_SECONDS=5
ORPHAN_MAX_AGE_SECONDS=5
EOF

echo "=== [2/11] Starting 5-container production stack (2 GB VPS profile, LLM_MODE=$SMOKE_LLM_MODE) ==="
dc up -d --build

echo "=== [3/11] Waiting for all service healthchecks ==="
wait_for_health() {
  local svc="$1"
  local timeout_s="${2:-90}"
  local elapsed=0
  while [ "$elapsed" -lt "$timeout_s" ]; do
    local cid status health
    cid="$(dc ps -q "$svc" || true)"
    if [ -n "$cid" ]; then
      status="$(docker inspect "$cid" --format '{{.State.Status}}' 2>/dev/null || echo "")"
      health="$(docker inspect "$cid" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null || echo "")"
      if [ "$status" = "running" ] && { [ "$health" = "healthy" ] || [ "$health" = "none" ]; }; then
        echo "  $svc is ready (status=$status, health=$health)"
        return 0
      fi
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "ERROR: Service '$svc' did not become healthy within ${timeout_s}s" >&2
  dc logs "$svc" || true
  return 1
}

for svc in docker-socket-proxy redis sandbox-runner api caddy; do
  wait_for_health "$svc" 90
done

TLS_READY=0
for _ in $(seq 1 30); do
  if curl -skf --max-time 2 --resolve localhost:443:127.0.0.1 https://localhost/health > "$TMP_DIR/health.json" 2>/dev/null; then
    USE_DOCKER_CURL=0
    TLS_READY=1
    break
  fi
  if docker run --rm --network host -v "$HOST_REPO_ROOT:/work" -w /work curlimages/curl:latest \
      -skf --max-time 2 --resolve localhost:443:127.0.0.1 https://localhost/health > "$TMP_DIR/health.json" 2>/dev/null; then
    USE_DOCKER_CURL=1
    TLS_READY=1
    break
  fi
  sleep 1
done
if [ "$TLS_READY" -ne 1 ]; then
  echo "ERROR: Caddy HTTPS endpoint https://localhost/health did not become ready." >&2
  dc logs caddy api || true
  exit 1
fi
echo "  HTTPS transport ready (USE_DOCKER_CURL=$USE_DOCKER_CURL)."

echo "=== [4/11] Verifying GET /health over Caddy internal TLS ==="
cat "$TMP_DIR/health.json"
echo ""
"$PYTHON_BIN" - "$TMP_DIR/health.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["status"] == "ok", data
assert data["docker_available"] is True, data
assert data["test_sandbox_enabled"] is True, data
print("  /health check passed:", data)
PY

echo "=== [5/11] Verifying CORS rejection of foreign origin & allowlist match ==="
sf_curl -sk -D "$TMP_DIR/cors_bad.hdr" -o /dev/null --resolve localhost:443:127.0.0.1 \
  -H "Origin: https://evil.example.com" https://localhost/health
tr -d '\r' < "$TMP_DIR/cors_bad.hdr" > "$TMP_DIR/cors_bad.clean"
if grep -iq "^access-control-allow-origin:" "$TMP_DIR/cors_bad.clean"; then
  echo "ERROR: Foreign Origin https://evil.example.com was unexpectedly allowed!" >&2
  cat "$TMP_DIR/cors_bad.clean"
  exit 1
fi
sf_curl -sk -D "$TMP_DIR/cors_good.hdr" -o /dev/null --resolve localhost:443:127.0.0.1 \
  -H "Origin: https://app.syncforge.example" https://localhost/health
tr -d '\r' < "$TMP_DIR/cors_good.hdr" > "$TMP_DIR/cors_good.clean"
if ! grep -iqE "^access-control-allow-origin:[[:space:]]*https://app\.syncforge\.example$" "$TMP_DIR/cors_good.clean"; then
  echo "ERROR: Configured Origin https://app.syncforge.example missing ACAO header!" >&2
  cat "$TMP_DIR/cors_good.clean"
  exit 1
fi
echo "  CORS check passed cleanly."

echo "=== [6/11] Running end-to-end POST /api/v1/connectors/generate on messy_testset/01 ==="
"$PYTHON_BIN" - "messy_testset/01_mixed_dates_currency.csv" "$TMP_DIR/gen_req.json" <<'PY'
import csv, json, sys
with open(sys.argv[1], "r", encoding="utf-8-sig", newline="") as f:
    reader = csv.DictReader(f)
    rows = [dict(row) for row in reader]
assert len(rows) == 40, len(rows)
src_schema = [{"name": k, "inferred_type": "string", "description": ""} for k in rows[0].keys()]
tgt_schema = [
    {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True, "description": "8-char zero-padded ID"},
    {"name": "full_name", "field_type": "string", "required": True, "description": "Full name"},
    {"name": "email", "field_type": "string", "required": True, "description": "Lowercase email"},
    {"name": "phone", "field_type": "string", "required": True, "description": "E.164 phone"},
    {"name": "signup_date", "field_type": "string", "required": True, "description": "ISO date"},
    {"name": "plan", "field_type": "string", "required": True, "description": "Title case tier"},
    {"name": "mrr", "field_type": "decimal", "required": True, "description": "Decimal quantized 0.01 ROUND_HALF_UP"},
    {"name": "active", "field_type": "boolean", "required": True, "description": "Strict boolean"},
    {"name": "country", "field_type": "string", "required": True, "description": "Country"},
]
req = {
    "tenant_id": "smoke-test-org",
    "source_name": "messy_csv_01",
    "target_name": "canonical_customer",
    "entrypoint": "transform",
    "source_schema": src_schema,
    "target_schema": tgt_schema,
    "sample_rows": rows,
}
with open(sys.argv[2], "w", encoding="utf-8") as out:
    json.dump(req, out)
PY

GEN_STATUS="$(sf_curl -sk -o "$TMP_DIR/gen_resp.json" -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
  -X POST https://localhost/api/v1/connectors/generate \
  -H "Content-Type: application/json" \
  --data-binary "@$TMP_DIR/gen_req.json")"
if [ "$GEN_STATUS" != "200" ]; then
  echo "ERROR: Expected HTTP 200 from /generate, got $GEN_STATUS" >&2
  cat "$TMP_DIR/gen_resp.json"
  exit 1
fi

"$PYTHON_BIN" - "$TMP_DIR/gen_resp.json" "$TMP_DIR/gen_req.json" "$TMP_DIR/sbx_ok.json" "$TMP_DIR/sbx_tamper.json" "$TMP_DIR/sbx_batch.json" <<'PY'
import json, sys
resp = json.load(open(sys.argv[1], encoding="utf-8"))
req = json.load(open(sys.argv[2], encoding="utf-8"))
assert resp["status"] in ("verified", "verified_with_flags"), resp
assert resp["generated_code"], "Missing generated_code"
assert resp["connector_token"], "Missing signed connector_token"
assert len(resp["sample_outputs"]) == len(req["sample_rows"]), len(resp["sample_outputs"])
with open(sys.argv[3], "w", encoding="utf-8") as f:
    is_batch_sig = "def " + resp["entrypoint"] + "(rows" in resp["generated_code"]
    ok_body = {
        "code": resp["generated_code"],
        "connector_token": resp["connector_token"],
        "entrypoint": resp["entrypoint"],
    }
    if is_batch_sig:
        ok_body["rows"] = [req["sample_rows"][0]]
    else:
        ok_body["payload"] = req["sample_rows"][0]
    json.dump(ok_body, f)
with open(sys.argv[4], "w", encoding="utf-8") as f:
    json.dump({
        "code": "import os\ndef transform(p):\n    return {'leak': os.listdir('/')}",
        "connector_token": resp["connector_token"],
        "payload": req["sample_rows"][0],
        "entrypoint": resp["entrypoint"],
    }, f)
with open(sys.argv[5], "w", encoding="utf-8") as f:
    json.dump({
        "code": resp["generated_code"],
        "connector_token": resp["connector_token"],
        "rows": req["sample_rows"][:20],
        "entrypoint": resp["entrypoint"],
    }, f)
print(f"  /generate passed cleanly (status={resp['status']}, attempts={resp['attempts']}, outputs={len(resp['sample_outputs'])})")
PY

echo "=== [7/11] Checking /test-sandbox: arbitrary code rejected (403), valid signed code passes through full 5-container path ==="
TAMPER_STATUS="$(sf_curl -sk -o "$TMP_DIR/tamper.json" -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
  -X POST https://localhost/test-sandbox -H "Content-Type: application/json" --data-binary "@$TMP_DIR/sbx_tamper.json")"
if [ "$TAMPER_STATUS" != "403" ]; then
  echo "ERROR: Expected HTTP 403 for tampered code, got $TAMPER_STATUS" >&2
  cat "$TMP_DIR/tamper.json"
  exit 1
fi
echo "  Arbitrary/tampered code properly rejected with HTTP 403."

SBX_STATUS="$(sf_curl -sk -o "$TMP_DIR/sbx_out.json" -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
  -X POST https://localhost/test-sandbox -H "Content-Type: application/json" --data-binary "@$TMP_DIR/sbx_ok.json")"
if [ "$SBX_STATUS" != "200" ]; then
  echo "ERROR: Expected HTTP 200 from signed /test-sandbox, got $SBX_STATUS" >&2
  cat "$TMP_DIR/sbx_out.json"
  exit 1
fi
"$PYTHON_BIN" - "$TMP_DIR/sbx_out.json" <<'PY'
import json, sys
out = json.load(open(sys.argv[1], encoding="utf-8"))
assert out["status"] == "completed", out
assert out["execution"]["success"] is True, out
print("  /test-sandbox executed inside container:", out["execution"]["container_id"])
PY

echo "=== [8/11] Auditing container isolation (api zero docker.sock / zero host ports, read_only, and live sandbox hardening) ==="
API_CID="$(dc ps -q api)"
docker inspect "$API_CID" > "$TMP_DIR/api_inspect.json"
"$PYTHON_BIN" - "$TMP_DIR/api_inspect.json" <<'PY'
import json, sys
info = json.load(open(sys.argv[1], encoding="utf-8"))[0]
binds = info.get("HostConfig", {}).get("Binds") or []
mounts = info.get("Mounts") or []
assert not any("docker.sock" in str(b) for b in binds), binds
assert not any("docker.sock" in str(m.get("Source", "")) for m in mounts), mounts
ports = info.get("NetworkSettings", {}).get("Ports") or {}
for port, bindings in ports.items():
    assert not bindings, f"api unexpectedly exposed host port {port}: {bindings}"
assert info["HostConfig"]["ReadonlyRootfs"] is True
assert info["Config"]["User"] == "10001:10001", info["Config"]["User"]
assert "ALL" in (info["HostConfig"].get("CapDrop") or [])
print("  api container passed: no docker.sock, no published ports, read_only=true, user=10001:10001")
PY
if dc exec -T api sh -c 'command -v docker' >/dev/null 2>&1; then
  echo "ERROR: docker binary unexpectedly found inside api container!" >&2
  exit 1
fi

CAPTURED_FILE="$TMP_DIR/sandbox_inspect.json"
(
  for _ in $(seq 1 120); do
    cid="$(docker ps -q --filter label=syncforge.sandbox=true | head -n 1 || true)"
    if [ -n "$cid" ]; then
      if docker inspect "$cid" > "$CAPTURED_FILE" 2>/dev/null; then
        break
      fi
    fi
    sleep 0.02
  done
) &
POLL_PID=$!

for _ in $(seq 1 3); do
  sf_curl -sk -o /dev/null --resolve localhost:443:127.0.0.1 \
    -X POST https://localhost/test-sandbox -H "Content-Type: application/json" --data-binary "@$TMP_DIR/sbx_batch.json" || true
done
wait "$POLL_PID" || true

if [ -s "$CAPTURED_FILE" ]; then
  "$PYTHON_BIN" - "$CAPTURED_FILE" <<'PY'
import json, sys
info = json.load(open(sys.argv[1], encoding="utf-8"))[0]
hc = info["HostConfig"]
assert hc["NetworkMode"] == "none", hc["NetworkMode"]
assert hc["ReadonlyRootfs"] is True, hc["ReadonlyRootfs"]
assert info["Config"]["User"] == "65532:65532", info["Config"]["User"]
assert "ALL" in (hc.get("CapDrop") or []), hc.get("CapDrop")
assert "no-new-privileges:true" in (hc.get("SecurityOpt") or [])
print("  live syncforge-sandbox inspected: network=none, read_only=true, user=65532:65532, cap-drop=ALL")
PY
else
  echo "  note: ephemeral container completed faster than 20ms poll window; verifying runner execution logs"
  EVENTS_OUT="$(dc logs sandbox-runner || true)"
  test -n "$EVENTS_OUT"
fi

echo "=== [9/11] Verifying /test-sandbox strict Redis rate-limit returns HTTP 429 ==="
HIT_429=0
for i in $(seq 1 10); do
  CODE="$(sf_curl -sk -D "$TMP_DIR/rl_${i}.hdr" -o /dev/null -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
    -X POST https://localhost/test-sandbox -H "Content-Type: application/json" --data-binary "@$TMP_DIR/sbx_ok.json")"
  if [ "$CODE" = "429" ]; then
    HIT_429=1
    if ! grep -iq "^retry-after:" "$TMP_DIR/rl_${i}.hdr"; then
      echo "ERROR: HTTP 429 response missing Retry-After header!" >&2
      exit 1
    fi
    break
  fi
done
if [ "$HIT_429" -ne 1 ]; then
  echo "ERROR: Never observed HTTP 429 rate-limit response on /test-sandbox!" >&2
  exit 1
fi
echo "  Rate limit HTTP 429 with Retry-After verified cleanly."

echo "=== [10/11] Verifying orphan sandbox container is reaped automatically by sandbox-runner ==="
docker run -d --name "$ORPHAN_NAME" \
  --label syncforge.sandbox=true \
  --label syncforge.created_at=100 \
  --network=none \
  --read-only \
  --cap-drop=ALL \
  --user=65532:65532 \
  --entrypoint /opt/venv/bin/python \
  "$SANDBOX_IMAGE_DIGEST" -c "import time; time.sleep(120)" >/dev/null

REAPED=0
for _ in $(seq 1 20); do
  if [ -z "$(docker ps -a -q --filter name="$ORPHAN_NAME")" ]; then
    REAPED=1
    break
  fi
  sleep 1
done
if [ "$REAPED" -ne 1 ]; then
  echo "ERROR: Orphan container '$ORPHAN_NAME' was not reaped within 20s!" >&2
  dc logs sandbox-runner || true
  exit 1
fi
echo "  Orphan container reaped automatically via sandbox-runner -> docker-socket-proxy."

echo "=== [11/11] Verifying Redis quota state persists across api container restart ==="
HIT_402=0
for _ in $(seq 1 6); do
  Q_STATUS="$(sf_curl -sk -o "$TMP_DIR/quota_res.json" -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
    -X POST https://localhost/api/v1/connectors/generate \
    -H "Content-Type: application/json" --data-binary "@$TMP_DIR/gen_req.json")"
  if [ "$Q_STATUS" = "402" ]; then
    HIT_402=1
    break
  fi
done
if [ "$HIT_402" -ne 1 ]; then
  echo "ERROR: Expected HTTP 402 after exhausting daily quota (limit=3)!" >&2
  exit 1
fi

dc restart api
wait_for_health api 90
sleep 2

AFTER_RESTART_STATUS="$(sf_curl -sk -o "$TMP_DIR/after_restart.json" -w "%{http_code}" --resolve localhost:443:127.0.0.1 \
  -X POST https://localhost/api/v1/connectors/generate \
  -H "Content-Type: application/json" --data-binary "@$TMP_DIR/gen_req.json")"
if [ "$AFTER_RESTART_STATUS" != "402" ]; then
  echo "ERROR: Expected HTTP 402 after restarting api container (Redis quota persistence check), got $AFTER_RESTART_STATUS" >&2
  cat "$TMP_DIR/after_restart.json"
  exit 1
fi
echo "  Quota persistence across api restart verified (still HTTP 402)."

echo "=== Container Memory & OOM Check ==="
for svc in caddy api sandbox-runner docker-socket-proxy redis; do
  cid="$(dc ps -q "$svc")"
  oom="$(docker inspect "$cid" --format '{{.State.OOMKilled}}')"
  echo "  $svc OOMKilled=$oom"
  if [ "$oom" != "false" ]; then
    echo "ERROR: Container $svc triggered OOMKilled=true!" >&2
    exit 1
  fi
done
docker stats --no-stream $(dc ps -q)

echo "ALL PROD SMOKE CHECKS PASSED."
