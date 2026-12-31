# SyncForge UI & Architecture Design Prompt

Use this standalone, copy-paste-ready specification to build or regenerate the **SyncForge** Marketing Website (`/`) and **Connector Synthesis Workbench** (`/workbench`) in **React + TypeScript + Tailwind CSS**.

---

```text
Role & Goal:
Act as a Principal Design Engineer & Frontend Architect. Build the complete frontend for **SyncForge**—an Autonomous Customer Onboarding & Zero-Trust Connector Synthesis Platform—using React 18+, Vite, TypeScript (strict), and Tailwind CSS.

1. Aesthetic & Color System (Hybrid Enterprise-Clean):
- Blend dark zero-trust infrastructure bands with crisp Stripe-like light enterprise content sections and Vercel-like code polish:
  - Dark Hero & Security Band Surface: `#090D16` (paired with slate-900 / slate-800 subtle grid/borders)
  - Light Enterprise Surfaces: `#FFFFFF` cards over `#F8FAFC` (slate-50) canvas with hairline `1px` `slate-200` borders and `slate-900` / `slate-600` typography
  - Signature Primary Accent: Emerald / Teal `#10B981` (primary CTAs, verified status indicators, Decimal precision badges)
  - Code, Terminal & Diff Wells: High-contrast `#090D16` dark developer containers with monospaced `tabular-nums` alignment and ligatures disabled (`font-variant-ligatures: none`)

2. Client-Side Routing & Deployment:
- Implement clean, dependency-free browser History API navigation (`pushState` / `popstate`) between `/` (Marketing Landing Page) and `/workbench` (Connector Synthesis Workbench).
- Support smooth anchor scrolling to `#how-it-works`, `#live-demo`, `#security`, and `#pricing`, including cross-route navigation from `/workbench` back to `/#pricing` or `/#security`.
- Include `frontend/vercel.json` with `{"rewrites": [{"source": "/(.*)", "destination": "/index.html"}]}` so direct refreshes on `/workbench` resolve cleanly on Vercel.

3. Sticky Top Navigation Bar (`Header`):
- Dark translucent `#090D16` bar present across `/` and `/workbench`:
  - SyncForge geometric mark + wordmark (links to `/`)
  - Center section links: `How It Works`, `Live Demo`, `Security`, `Pricing`
  - Interactive `Zero-Trust` posture inspector popover showing Layer 1 Sanitizer, Layer 2 Default-Deny AST, Layer 3 Docker UID 65532 (`--network=none`), and Zero-PII LLM guarantee
  - Live `GET /health` backend telemetry pill (`Sandbox Ready` / `Docker Offline` / `API Offline` with response latency and manual refresh)
  - Session `History` restore dropdown on `/workbench`
  - `"Upgrade to Pro"` CTA linking to `VITE_CHECKOUT_URL`
  - Primary `"Open the Workbench"` CTA button (`-> /workbench`)

4. Marketing Landing Page (`/`):
- Section A — Dark Hero (`#090D16`):
  - Headline: "Customer exports in. Verified transform functions out."
  - Subheadline: Explains how B2B SaaS engineering & integrations teams turn messy customer `.csv` and `.json` exports into deterministic, `Decimal`-safe Python `transform(payload)` functions without exposing customer PII to an LLM or running untrusted code on their host.
  - Trust badges: `Zero-PII LLM Isolation`, `Non-Root Docker Sandbox (--network=none)`, `100% Pure Stdlib Python`.
  - CTAs: `"Open the Workbench"` (`/workbench`) and `"View Pricing"` (`#pricing`).
- Section B — Light How It Works (`#how-it-works`):
  - Horizontal 4-step pipeline grid:
    1. `Sanitize` — Strips raw PII and normalizes field identifiers against injection & homoglyphs.
    2. `Zero-PII Map` — Infers semantic field mappings from structural metadata only (`<untrusted_structural_profile>`).
    3. `Code Synth` — Generates deterministic pure-stdlib Python with `Decimal` + `ROUND_HALF_UP` financial precision.
    4. `Docker Verify` — Validates AST safety and executes inside an ephemeral, network-isolated container (`UID 65532`).
- Section C — Light Interactive Live Demo Showcase (`#live-demo`):
  - Record selector toggling realistic invoice records.
  - 3-column flow:
    - Left: Messy NetSuite invoice JSON containing PII (`customer_email`, `billing_contact`, `gross_amt_str`) with toggleable PII-guarded highlight annotations and container output preview.
    - Center: Sanitized structural field map showing `0 raw PII values` and XML-delimited format hints before LLM synthesis.
    - Right: Dark `#090D16` terminal showing verified `def transform(payload: dict) -> dict:` pure-stdlib Python code, Copy button, and `"Try this in the Workbench ->"` CTA routing directly to `/workbench`.
- Section D — Dark Zero-Trust Security Band (`#security`, `#090D16`):
  - 4 architectural breakdown cards:
    1. *Raw PII Never Leaves Your Control Plane*
    2. *Untrusted Code Never Touches Your Host* (`--read-only`, `--cap-drop=ALL`, `--network=none`)
    3. *Deterministic & Audit-Ready Output* (AST allowlist + `Decimal` math)
    4. *In-Browser File Parsing* (`.csv`/`.json` parsed locally, never uploaded to third-party storage)
- Section E — Light Transparent Pricing (`#pricing`) + Enterprise Footer:
  - **Starter ($0/mo):** 5 sandbox connector generations/day, client-side CSV/JSON inference, Docker verification, `.py` export -> links to `/workbench`.
  - **Pro ($90/mo — Most Popular):** Unlimited connector generations, priority synthesis, commercial B2B SaaS usage, dedicated support -> links directly to `VITE_CHECKOUT_URL`.
  - **Enterprise (Custom):** Self-hosted VPC deployment, custom schema contracts & SLA -> links to contact email & `/workbench`.

5. Redesigned Connector Synthesis Workbench (`/workbench`):
- Crisp `#F8FAFC` canvas with `bg-white` `border-slate-200` cards paired with `#090D16` code/terminal wells and `#10B981` emerald CTAs.
- Pre-populate on initial load with **NetSuite -> Stripe Ledger** + pre-verified sample mapping, `Decimal` Python code, and expected outputs alongside **Freight Manifest -> Flexport** and **Workday Export -> Rippling** presets.
- Preserve all production functionality:
  - Browser-local `.csv` (RFC-4180) and `.json` drag-and-drop & file-picker parser (`fileParser.ts`, max 5 MiB, max 10 sample rows).
  - Visual Builder + Raw JSON tabs (`Source`, `Target`, `Sample Rows`), metadata slug validation, Zero-PII metadata preview toggle, and prompt-injection sample row tester.
  - Live `POST /api/v1/connectors/generate` integration (`api.ts`), 4-stage pipeline status bar, attempt timeline, Split JSON / Field Table diff, interactive Live Playground (`POST /test-sandbox`), searchable Mapping Plan table, `Edit & Probe AST` + `Simulate import os Attack`, Copy & `Download connector.py`, and HTTP `402` Pro upgrade banner (`VITE_CHECKOUT_URL`).
- Security rule: Render ALL generated Python code, JSON payloads, and error strings strictly via escaped React text/code nodes—NEVER use `dangerouslySetInnerHTML`.

6. Design Engineering & Motion Contract (`emil-design-eng`):
- Use custom easing `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)` (never `ease-in`, never `transition: all`, animations under `250ms` on UI controls).
- Animate ONLY GPU-composited properties (`transform`, `opacity`, `clip-path`). Give every button tactile press feedback (`:active { transform: scale(0.97) }`).
- Implement `SegmentedTabs` using a duplicated active overlay clipped with `clip-path: inset(...)` (`0ms` delay on keyboard arrow switches).
- Implement an interactive pointer-captured `clip-path` comparison slider (`ZeroPiiScrubber`) on `#live-demo` with keyboard `role="slider"` support and synchronized Python line highlighting.
- Anchor popovers (`Zero-Trust`, `History`, mobile menu) to their trigger corner (`transform-origin: top right`) with `@starting-style` (`scale(0.96)` -> `1`), never `scale(0)`.
- Gate hover elevations behind `@media (hover: hover) and (pointer: fine)` and honor `@media (prefers-reduced-motion: reduce)` by removing transform motion while preserving opacity/color transitions.
```
