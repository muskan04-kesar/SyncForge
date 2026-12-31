# SyncForge Production Deployment Guide (Ubuntu VPS + Vercel)

Deploy the complete SyncForge stack—**Caddy (Auto-HTTPS)** + **Non-Root FastAPI API** + **Ephemeral Docker Sandbox (`syncforge-sandbox:latest`)** + **Redis**—on a **2 GB Ubuntu 24.04 VPS** (2 vCPU / 2 GB RAM + 1 GB swap minimum recommended), paired with the React Studio hosted on **Vercel** (`\$0/mo` hobby or team plan).

---

## Architecture Overview

- **Frontend (`frontend/`)**: Static React + Vite SPA deployed on Vercel (`https://app.yourdomain.com`). Parses `.csv` and `.json` exports strictly inside the user's browser—raw files are never uploaded to external storage.
- **Edge Proxy (`Caddyfile`)**: Terminates TLS automatically via Let's Encrypt for `https://api.yourdomain.com`, enforces `2MB` max request size and security headers, overwrites `X-Forwarded-For` with `{remote_host}` so client-supplied proxy headers cannot spoof rate limits, and forwards traffic over the internal bridge network (`172.28.0.2`) to unpublished `api:8000`.
- **Backend API (`backend/Dockerfile.api`)**: Non-root UID `10001` FastAPI container (with **no Docker CLI binary and no `/var/run/docker.sock` mount**) enforcing Layer 1 Sanitizer, Layer 2 AST Guard, Redis rate limits, daily free-tier quotas (`HTTP 402`), daily spend caps (`HTTP 503`), and forwarding verified execution jobs over an internal Docker network (`syncforge_sandbox`) with `SANDBOX_RUNNER_TOKEN` authentication.
- **Isolated Sandbox Runner (`backend/Dockerfile.runner`) & Socket Proxy (`tecnativa/docker-socket-proxy`)**: Non-root UID `10002` internal HTTP runner (`sandbox-runner`) communicating over an internal-only bridge network (`syncforge_docker_proxy`) through an allowlisting Docker socket proxy (`CONTAINERS=1`, `POST=1`, `ALLOW_START=1`, `ALLOW_STOP=1`, `EXEC=0`, `IMAGES=0`, `VOLUMES=0`, `NETWORKS=0`) to spawn ephemeral, digest-pinned `--network=none --read-only --cap-drop=ALL` `syncforge-sandbox` containers (plus optional `--runtime=runsc` gVisor) and reap any orphaned containers on startup and periodically.

---

## Step 1: DNS, Memory Sizing Profile & 2 GB Ubuntu VPS Setup (2 minutes)

1. Create an **Ubuntu 24.04 LTS** droplet/VPS (**2 GB RAM minimum recommended**, 1–2 vCPU, 25 GB SSD). *A 1 GB VPS is insufficient because the 5 service containers plus active sandboxes exceed 1 GB under burst traffic.*
2. Point an **A record** in your DNS provider:
   - `api.yourdomain.com` &rarr; `<YOUR_VPS_PUBLIC_IP>`
3. Configure UFW firewall and a **1 GB swap file** (provides clean safety headroom against OOM during image builds and burst sandbox runs):
   ```bash
   sudo fallocate -l 1G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   sudo sysctl vm.swappiness=10
   echo 'vm.swappiness=10' | sudo tee -a /etc/sysctl.conf

   sudo ufw allow OpenSSH
   sudo ufw allow 80/tcp
   sudo ufw allow 443/tcp
   sudo ufw --force enable
   ```

### Documented VPS Memory & Concurrency Profiles

`docker-compose.prod.yml` derives container `mem_limit` values and sandbox concurrency from your VPS profile (defaulting safely to the **2 GB VPS Profile**):

| Profile | `CADDY` | `API` | `RUNNER` | `PROXY` | `REDIS` (`maxmemory`) | `RUNNER_MAX_CONCURRENCY` | Peak Sandboxes (`128m` each) | Worst-Case Container Sum |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **2 GB VPS (Default / Recommended)** | `128m` | `384m` | `192m` | `64m` | `96m` (`64mb`) | `2` | `256m` | **1,120 MB** (+ ~928 MB OS/headroom + 1 GB swap) |
| **4 GB VPS** | `128m` | `768m` | `256m` | `64m` | `256m` (`192mb`) | `4` | `512m` | **1,984 MB** (< 2 GB out of 4 GB) |

To switch a `4 GB` host to the larger profile in your root `.env`:
```dotenv
CADDY_MEM_LIMIT=128m
API_MEM_LIMIT=768m
RUNNER_MEM_LIMIT=256m
SOCKET_PROXY_MEM_LIMIT=64m
REDIS_MEM_LIMIT=256m
REDIS_MAXMEMORY=192mb
RUNNER_MAX_CONCURRENCY=4
TEST_SANDBOX_MAX_CONCURRENCY=4
```

---

## Step 2: Install Docker Engine & Compose Plugin (2 minutes)

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker
docker --version
docker compose version
```

---

## Step 3: Clone & Configure Environment (2 minutes)

```bash
git clone https://github.com/your-org/SyncForge.git
cd SyncForge
cp backend/.env.example backend/.env
nano backend/.env
```

Set your production values in `backend/.env`:
```dotenv
APP_ENV=production
GEMINI_API_KEY=your_real_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash
LLM_TEMPERATURE=0.0
MAX_SYNTHESIS_RETRIES=3
SANDBOX_TIMEOUT_SECONDS=5.0
SANDBOX_IMAGE=syncforge-sandbox@sha256:d35cff2b012953b1a156d9f5a84e4149df3a8dbd69bbea0c28517ae1f01bce8b
SANDBOX_REQUIRE_DIGEST=true
SANDBOX_RUNTIME=
TEST_SANDBOX_ENABLED=false
CONNECTOR_TOKEN_SECRET=
CONNECTOR_TOKEN_TTL_SECONDS=7200
TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS=5
TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS=60
TEST_SANDBOX_MAX_CONCURRENCY=4
TEST_SANDBOX_MAX_CLIENT_CONCURRENCY=1
TEST_SANDBOX_MAX_BODY_BYTES=65536
TEST_SANDBOX_MAX_ROWS=20
RATE_LIMIT_MAX_REQUESTS=10
RATE_LIMIT_WINDOW_SECONDS=60
FREE_DAILY_GENERATION_LIMIT=5
UPGRADE_CHECKOUT_URL=https://checkout.dodopayments.com/syncforge-pro
CORS_ORIGINS=https://app.yourdomain.com
TRUSTED_PROXY_IPS=172.28.0.2
REDIS_FAIL_CLOSED=true
GENERATION_ENABLED=true
DAILY_SPEND_CAP_USD=5.00
MODEL_PRICING_JSON={"gemini-2.5-flash":{"input_per_1m_usd":"0.30","output_per_1m_usd":"2.50"},"default":{"input_per_1m_usd":"0.30","output_per_1m_usd":"2.50"}}
MAX_TOKENS_PER_REQUEST=32000
MAX_OUTPUT_TOKENS=4096
MAX_TOKENS_PER_RUN=64000
CACHE_TTL_SECONDS=86400
CACHE_MAX_ENTRIES=512
CACHE_SCHEMA_VERSION=v1
```

Export your domain, strong Redis password, shared `SANDBOX_RUNNER_TOKEN`, and optional `CONNECTOR_TOKEN_SECRET` (required if setting `TEST_SANDBOX_ENABLED=true`):
```bash
export API_DOMAIN=api.yourdomain.com
export REDIS_PASSWORD=<generate-a-long-random-password>
export SANDBOX_RUNNER_TOKEN=<generate-a-long-random-bearer-secret>
export CONNECTOR_TOKEN_SECRET=<generate-a-long-random-hmac-secret>
```
*(Optional: write `API_DOMAIN=...`, `REDIS_PASSWORD=...`, `SANDBOX_RUNNER_TOKEN=...`, `CONNECTOR_TOKEN_SECRET=...`, `TEST_SANDBOX_ENABLED=false`, and optional `SANDBOX_RUNTIME=runsc` into a root `.env` file next to `docker-compose.prod.yml` so `docker compose` loads them automatically across reboots.)*

---

## Step 4: Build the Hardened Sandbox Image, Pin Digest & Launch Stack (3 minutes)

1. Build `syncforge-sandbox` directly on the host daemon (using `backend/` build context so `sandbox_helpers.py` is baked read-only inside the image) and print its immutable SHA-256 digest:
   ```bash
   docker build -f backend/sandbox_image/Dockerfile.sandbox -t syncforge-sandbox:latest backend
   docker inspect syncforge-sandbox:latest --format '{{.Id}}'
   ```
   Set `SANDBOX_IMAGE=syncforge-sandbox@sha256:<digest>` (or the printed `sha256:...` ID) in your `.env` / `docker-compose.prod.yml`.
2. Build and start Caddy, API, `sandbox-runner`, `docker-socket-proxy`, and Redis:
   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   ```
3. Verify services and automatic HTTPS:
   ```bash
   docker compose -f docker-compose.prod.yml ps
   curl -fsS https://api.yourdomain.com/health
   ```
   Expected response includes `"status": "ok"` and `"docker_available": true`.

---

## Rootless Docker Host Hardening (Optional Alternative / Defense-in-Depth)

On Ubuntu 24.04, you can also run Docker daemon in **rootless mode** (`dockerd-rootless-setuptool.sh install`) so even `docker-socket-proxy` talks to a non-root user-namespace Docker daemon (`~/.docker/run/docker.sock` mounted in `docker-compose.prod.yml` instead of `/var/run/docker.sock`), paired with gVisor (`SANDBOX_RUNTIME=runsc`) for user-space kernel syscall interception.

---

## Step 5: Deploy Frontend on Vercel (1 minute)

1. Import the repository in **Vercel** and set **Root Directory** to `frontend`.
2. Framework Preset: **Vite** (`npm run build`, Output Directory: `dist`).
3. Add Environment Variables in Vercel:
   - `VITE_API_BASE_URL=https://api.yourdomain.com`
   - `VITE_CHECKOUT_URL=https://checkout.dodopayments.com/syncforge-pro`
4. Deploy and confirm your Vercel domain matches `CORS_ORIGINS` in `backend/.env`.

---

## Operations & Maintenance

- **View API & runner logs**: `docker compose -f docker-compose.prod.yml logs -f api sandbox-runner`
- **Verify container memory & CPU utilization**: `docker stats --no-stream`
- **Verify zero OOM kills**: `docker inspect $(docker compose -f docker-compose.prod.yml ps -q) --format '{{.Name}} OOMKilled={{.State.OOMKilled}}'`
- **Run full 5-container stack smoke verification**: `bash scripts/smoke_prod.sh` (or `LIVE_LLM=1 GEMINI_API_KEY=... bash scripts/smoke_prod.sh` for live Gemini verification)
- **Run 20-user load benchmark (`k6`)**: `bash loadtest/run_load_test.sh`
- **Verify zero orphaned sandbox containers**: `docker ps -a --filter label=syncforge.sandbox=true`
- **Update & zero-downtime rebuild**:
  ```bash
  git pull
  docker build -f backend/sandbox_image/Dockerfile.sandbox -t syncforge-sandbox:latest backend
  docker compose -f docker-compose.prod.yml up -d --build
  ```
