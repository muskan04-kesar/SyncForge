# SyncForge

**SyncForge** is a zero-trust autonomous customer-data onboarding engine. It ingests messy `.csv` and `.json` exports, synthesizes deterministic pure-stdlib Python `transform(...)` functions via a LangGraph pipeline, and verifies both security and data integrity inside hardened, networkless Docker containers.

## Architecture Overview

1. **Zero-PII LLM Pipeline (`backend/app/agents/`, `backend/app/security/llm_gateway.py`)**
   - Only recursive structural metadata (field names, inferred types, format classes, nullability, counts, and reason codes) leaves your control plane to the LLM.
   - `ValueCanaryIndex` scans every outbound LLM prompt/feedback payload and aborts with `PiiLeakError` if any raw customer cell value or PII pattern is detected.
   - Supports `LLM_MODE=gemini` (`gemini-2.5-flash`) and offline `LLM_MODE=deterministic` (used in CI smoke and evaluation gates).

2. **Three-Layer Execution Security (`backend/app/security/`, `backend/app/sandbox/`)**
   - **Layer 1 — Input & Schema Sanitizer (`sanitizer.py`):** Rejects NFKC homoglyphs, control/null bytes, path traversal slugs, prototype-pollution/dunder keys, and JSON recursion/size bombs.
   - **Layer 2 — Default-Deny Static AST Gate & Preflight (`ast_guard.py`, `preflight.py`):** Allows only pure stdlib + read-only `sandbox_helpers` (`parse_dates`, `parse_money`, `normalize_nulls`, `parse_bool`, `normalize_text`, `normalize_phone`, `restore_id_padding`, `coalesce`) with `decimal.Decimal` (`ROUND_HALF_UP`) financial precision.
   - **Layer 3 — Isolated Docker Runner (`sandbox_runner_service.py`, `Dockerfile.sandbox`):** The web-facing FastAPI API has **no Docker CLI and no `/var/run/docker.sock` mount**. Code runs inside ephemeral `--network=none`, `--read-only`, `--cap-drop=ALL`, non-root `UID 65532` containers spawned via `sandbox-runner` behind `docker-socket-proxy` with automatic orphan container reaping.

3. **Data Integrity Invariants & Hardened Controls**
   - **Invariants Verifier (`verifier.py`):** Enforces `I1` row accounting, `I2` no silent nulls (`SILENT_DATA_LOSS`), `I3` type/precision validity, and `I4` primary-key uniqueness.
   - **Redis-Backed Protections (`redis_store.py`, `connector_token.py`):** Atomic sliding-window rate limiting, daily free-tier quotas (`HTTP 402`), global UTC-day LLM spend cap + kill switch (`HTTP 503`), `VerifiedCodeCache`, and HMAC-SHA256 signed `connector_token` verification for `/test-sandbox`.

4. **Frontend Studio & Production Stack (`frontend/`, `docker-compose.prod.yml`, `Caddyfile`)**
   - React + TypeScript + Tailwind CSS landing page & connector workbench (`frontend/`) with client-side `.csv`/`.json` parsing (raw files stay in-browser).
   - 5-container production stack (`caddy`, `api`, `sandbox-runner`, `docker-socket-proxy`, `redis`) tuned for a 2 GB VPS profile with `read_only: true` containers and trusted proxy IP extraction.

## Repository Structure

```text
SyncForge/
├── backend/                  # FastAPI API, LangGraph pipeline, sandbox-runner & pytest suite
├── frontend/                 # Vite + React + TypeScript Landing Page & Workbench (Vercel-ready)
├── eval/                     # Reproducible benchmark runner (score.py), baseline & compare.py
├── messy_testset/            # 12 messy CSV/JSON/JSONL test cases + ground truth keys
├── scripts/smoke_prod.sh     # End-to-end 5-container Linux Docker Compose smoke test
├── loadtest/                 # k6 20-VU production load test & memory/OOM checker
├── docker-compose.prod.yml   # 5-container hardened production stack
├── Caddyfile                 # Auto-HTTPS reverse proxy with X-Forwarded-For enforcement
├── DEPLOY.md                 # 2 GB / 4 GB Ubuntu VPS + Vercel deployment runbook
├── SECURITY.md               # Zero-trust threat model and residual risk controls
└── Makefile                  # Local test, eval, hold-out eval, and regression compare targets
```

## Quick Start

### 1. Backend Setup & Sandbox Image
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
copy backend\.env.example backend\.env
docker build -f backend\sandbox_image\Dockerfile.sandbox -t syncforge-sandbox:latest backend
```

### 2. Frontend Setup
```powershell
cd frontend
npm ci
copy .env.example .env
npm run dev
```

### 3. Verify Tests, Evaluation & Production Stack
```bash
# Run full backend pytest suite
make test

# Run reproducible deterministic evaluation and baseline regression gate
python eval/score.py --mode deterministic --out-json eval/results.json --out-md eval/results.md
make eval-compare

# Run 5-container production Compose smoke suite
bash scripts/smoke_prod.sh
```

See [DEPLOY.md](./DEPLOY.md) for production VPS deployment and [SECURITY.md](./SECURITY.md) for the security architecture and threat model.
