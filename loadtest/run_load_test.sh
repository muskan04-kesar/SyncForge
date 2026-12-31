#!/usr/bin/env bash
set -euo pipefail

export MSYS_NO_PATHCONV=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
PROJECT_NAME="${LOADTEST_COMPOSE_PROJECT:-syncforge_load}"
K6_VUS="${K6_VUS:-20}"
K6_DURATION="${K6_DURATION:-2m}"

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

TMP_DIR="$(mktemp -d "./.loadtest_tmp.XXXXXX")"
STATS_PID=""

cleanup() {
  local rc=$?
  if [ -n "$STATS_PID" ]; then
    kill "$STATS_PID" >/dev/null 2>&1 || true
    wait "$STATS_PID" >/dev/null 2>&1 || true
  fi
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

echo "=== Building syncforge-sandbox and starting 2 GB VPS profile stack ==="
docker build -f backend/sandbox_image/Dockerfile.sandbox -t syncforge-sandbox:latest backend >/dev/null
SANDBOX_IMAGE_DIGEST="$(docker inspect syncforge-sandbox:latest --format '{{.Id}}')"

cat > "$TMP_DIR/backend.env" <<'EOF'
GEMINI_API_KEY=
LLM_MODE=deterministic
EOF

cat > "$TMP_DIR/root.env" <<EOF
API_DOMAIN=localhost
SYNCFORGE_BACKEND_ENV_FILE=$TMP_DIR/backend.env
SANDBOX_IMAGE=$SANDBOX_IMAGE_DIGEST
SANDBOX_REQUIRE_DIGEST=true
REDIS_PASSWORD=loadtest-redis-secret
SANDBOX_RUNNER_TOKEN=loadtest-runner-secret
CONNECTOR_TOKEN_SECRET=loadtest-hmac-secret
TEST_SANDBOX_ENABLED=true
TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=1000
TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS=60
TEST_SANDBOX_MAX_CONCURRENCY=2
TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=16
RATE_LIMIT_MAX_REQUESTS=1000
FREE_DAILY_GENERATION_LIMIT=100000
DAILY_SPEND_CAP_USD=100.00
CORS_ORIGINS=https://app.syncforge.example
TRUSTED_PROXY_IPS=172.28.0.2
LLM_MODE=deterministic
CADDY_MEM_LIMIT=128m
API_MEM_LIMIT=384m
RUNNER_MEM_LIMIT=192m
SOCKET_PROXY_MEM_LIMIT=64m
REDIS_MEM_LIMIT=96m
REDIS_MAXMEMORY=64mb
RUNNER_MAX_CONCURRENCY=2
RUNNER_QUEUE_TIMEOUT_SECONDS=0.0
EOF

dc up -d --build

echo "=== Waiting for stack healthchecks ==="
HEALTH_OK=0
for _ in $(seq 1 45); do
  if curl -skf --max-time 2 --resolve localhost:443:127.0.0.1 https://localhost/health >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  if docker run --rm --network host curlimages/curl:latest -skf --max-time 2 --resolve localhost:443:127.0.0.1 https://localhost/health >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  sleep 2
done
if [ "$HEALTH_OK" != "1" ]; then
  echo "ERROR: stack did not become healthy in time" >&2
  dc ps >&2 || true
  dc logs --tail 40 api sandbox-runner >&2 || true
  exit 1
fi

mkdir -p "$TMP_DIR/results"
chmod 777 "$TMP_DIR/results"

CIDS="$(dc ps -q)"
: > "$TMP_DIR/mem_samples.csv"
(
  while true; do
    docker stats --no-stream --format "{{.Name}},{{.MemUsage}}" $CIDS >> "$TMP_DIR/mem_samples.csv" 2>/dev/null || true
    sleep 5
  done
) &
STATS_PID=$!

HOST_K6_SCRIPT="$(to_docker_host_path "$REPO_ROOT/loadtest/k6_smoke.js")"
HOST_RESULTS_DIR="$(to_docker_host_path "$REPO_ROOT/${TMP_DIR#./}/results")"

echo "=== Running k6 ($K6_VUS concurrent VUs for $K6_DURATION) against https://localhost ==="
docker run --rm --network host \
  --add-host=localhost:127.0.0.1 \
  -e BASE_URL=https://localhost \
  -e K6_VUS="$K6_VUS" \
  -e K6_DURATION="$K6_DURATION" \
  -v "$HOST_K6_SCRIPT:/scripts/k6_smoke.js:ro" \
  -v "$HOST_RESULTS_DIR:/results" \
  grafana/k6:latest run --summary-export=/results/summary.json /scripts/k6_smoke.js

kill "$STATS_PID" >/dev/null 2>&1 || true
STATS_PID=""

echo "=== Checking OOM killer state across all 5 containers ==="
OOM_FIRED=0
for svc in caddy api sandbox-runner docker-socket-proxy redis; do
  cid="$(dc ps -q "$svc")"
  oom="$(docker inspect "$cid" --format '{{.State.OOMKilled}}')"
  echo "  $svc: OOMKilled=$oom"
  if [ "$oom" != "false" ]; then
    OOM_FIRED=1
  fi
done

"$PYTHON_BIN" - "$TMP_DIR/results/summary.json" "$TMP_DIR/mem_samples.csv" "$OOM_FIRED" <<'PY'
import json, re, sys
summary = json.load(open(sys.argv[1], encoding="utf-8"))
metrics = summary.get("metrics", {})
dur = metrics.get("http_req_duration", {}).get("values", metrics.get("http_req_duration", {}))
p95 = dur.get("p(95)")
unexp = metrics.get("unexpected_errors", {}).get("values", metrics.get("unexpected_errors", {}))
err_rate = float(unexp.get("rate", 0.0)) * 100.0
reqs = metrics.get("http_reqs", {}).get("values", metrics.get("http_reqs", {}))
total_reqs = reqs.get("count", 0)
m200 = metrics.get("http_status_200", {})
m429 = metrics.get("http_status_429", {})
m5xx = metrics.get("http_status_5xx", {})
c200 = m200.get("values", m200).get("count", 0)
c429 = m429.get("values", m429).get("count", 0)
c5xx = m5xx.get("values", m5xx).get("count", 0)

def parse_mib(raw):
    m = re.match(r"([0-9.]+)\s*(KiB|MiB|GiB|KB|MB|GB|B)", raw.strip())
    if not m:
        return 0.0
    val, unit = float(m.group(1)), m.group(2)
    scale = {"B": 1/1048576, "KB": 1/1000, "KiB": 1/1024, "MB": 1.0, "MiB": 1.0, "GB": 1000.0, "GiB": 1024.0}
    return val * scale.get(unit, 1.0)

peaks = {}
with open(sys.argv[2], encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if "," not in line:
            continue
        name, usage = line.split(",", 1)
        used = usage.split("/")[0].strip()
        mib = parse_mib(used)
        peaks[name] = max(peaks.get(name, 0.0), mib)

oom_fired = int(sys.argv[3])
print("\n=== Load Test Summary ===")
print(f"Total Requests: {total_reqs} (200={c200}, 429_backpressure={c429}, 5xx={c5xx})")
print(f"p95 Latency: {p95:.2f} ms" if isinstance(p95, (int, float)) else f"p95 Latency: {p95}")
print(f"Unexpected Error Rate: {err_rate:.2f}%")
print("Peak Container Memory:")
for name, mib in sorted(peaks.items()):
    print(f"  - {name}: {mib:.1f} MiB")
print(f"OOM Killer Fired: {'YES' if oom_fired else 'NO'}")
if oom_fired:
    sys.exit(1)
PY
