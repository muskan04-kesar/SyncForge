# SyncForge Frontend Redesign Plan

**Status:** Draft for owner review (no UI code edited yet)  
**Target surface:** Marketing landing page (`/`), application shell (`Header`), and `/workbench`  
**Design references applied:** `.agents/skills/frontend-design/SKILL.md`, `.agents/skills/emil-design-eng/SKILL.md` (`initial-response.md`, `component-building-principles.md`, `accessibility.md`)

---

## 1. Subject, Audience, and Primary Job

- **Subject:** SyncForge turns messy customer `.csv`, `.json`, and `.jsonl` exports into deterministic Python `transform(rows, h)` functions verified against data-integrity invariants (`I1`–`I4`) inside an isolated Docker sandbox.
- **Audience:** B2B SaaS engineers and customer-onboarding leads who normally maintain brittle one-off import scripts or review ambiguous client spreadsheets (`AMBIGUOUS_DATE`, `LOSSY_SCI_NOTATION`, duplicate columns, encoding damage) under deadline pressure.
- **Primary 30-second job of `/`:** Convince a skeptical engineer—without hiding server boundaries behind marketing slogans—that:
  1. column **headers, inferred paths, type counts, and format hints** go to Gemini while **raw cell values** are screened out before the prompt leaves our API, and
  2. generated code executes inside a networkless non-root container and surfaces unrecoverable values explicitly with flags instead of silently dropping them.

---

## 2. Visual Concept: Redaction and Audit Working Papers

The visual language comes from **compliance and financial-audit working papers**—cool archival paper, hairline rules, dark carbon ink, stamped outcomes, and physical redaction bars—rather than developer-tool dark neon gradients.

### Boldness Budget (One Focal Element)

All visual drama goes into **one place**: the **interactive Hero redaction-and-verification scrubber**. Every surrounding section (pipeline ledger, data-boundary specification, pilot engagement ledger, and `/workbench` intake) stays calm, typographic, and ruled.

### Where Each Working-Paper Device Appears and What It Carries

| Visual Device | Where It Appears | Information It Carries |
| --- | --- | --- |
| **Solid Redaction Bar** (`#0A0A0A`) | Hero scrubber center layer ("What Gemini receives") | Covers every cell value (`"  AP.FINANCE@HELIOSCAP.COM "`, `"  Elena Vance  "`, `"$1,619.945"`) pixel-for-pixel so an engineer can scrub left-to-right and see which tokens stay exposed (headers + inferred type/hint strings) vs. withheld from the model. Never used as a page background or decorative block. |
| **Ruled Ledger Lines** (`1px` ink hairline) | Pipeline stages (`01`–`04`), Security/Data-Boundary table, Engagement ledger, Workbench mapping & diff tables | Separates sequential stages, rows, and table columns without repeating shadowed rounded boxes (`rounded-2xl shadow-sm`). |
| **Tick Mark & `Verified` Stamp** (`#166534`) | Output cells that passed `I1`–`I4`, Hero verified output column, Workbench `verified` run header | Signals deterministic sandbox completion with zero silent drops and zero human-review flags. Removed from decorative bullet lists. |
| **`Needs review` Stamp** (`#B45309`) | `verified_with_flags` output cells and Workbench diff/mapping rows (`07_excel_damaged.csv` sci-notation phones) | Signals where the pipeline preserved `None` and emitted a machine reason code (`LOSSY_SCI_NOTATION`, `AMBIGUOUS_DATE`, `COALESCE_CONFLICT`, `PADDING_UNKNOWN`) rather than guessing digits. |
| **Marginal Notes** | Narrow left column beside pipeline stages and Hero boundary readout | Brief engineering cross-references (module file path, invariant ID `I1`–`I4`, or actual eval behavior) anchored to the body copy row they clarify. |

---

## 3. Design System Tokens

### Named Color Palette (6 Core Hex Colors)

Neutral hairline rules, secondary ink, and subtle paper washes derive solely via alpha transparency from `Carbon Ink` (`#17191C`)—not a dark canvas with neon accents and not warm cream with terracotta.

| Token Name | Hex Value | CSS Custom Property | Strict Usage Rule |
| --- | --- | --- | --- |
| **Ledger Paper** | `#F6F7F5` | `--sf-paper` | Cool mineral off-white page background across `/` and `/workbench`. |
| **Working Sheet** | `#FFFFFF` | `--sf-sheet` | Interactive scrubber sheets, code viewer frame, tables, and Workbench intake sheet. |
| **Carbon Ink** | `#17191C` | `--sf-ink` | Primary headings, body prose, primary buttons, and active borders. Secondary prose uses `rgba(23, 25, 28, 0.72)`; hairline ledger rules use `rgba(23, 25, 28, 0.14)`. |
| **Redaction Black** | `#0A0A0A` | `--sf-redaction` | **Strictly** physical redaction bars over withheld PII cells in the Hero scrubber and redaction previews. Never used as a dark section band or card fill. |
| **Audit Verified** | `#166534` | `--sf-verified` | Deep archival green used strictly for `"Verified"` stamps, tick marks, and verified row-highlight rules. |
| **Audit Review** | `#9A3412` | `--sf-review` | Archival burnt rust-amber used strictly for `"Needs review"` stamps, `verified_with_flags` notices, and input error states (`6.80:1` on `#F6F7F5`, `7.31:1` on `#FFFFFF`). |

*(Syntax highlighting inside Python `connector.py` uses quiet ink contrast on `#FFFFFF` or subtle `#F0F1EE` paper well with accessible ANSI ink hues—no glowing dark `#090D16` terminal blocks dotted across marketing copy.)*

### Typography Pairing, Scale, and Measure

Two distinct families carry the hierarchy, with monospace strictly scoped:

- **Display / Headings:** **`Newsreader`** (`500`, `600`) — editorial serif with crisp optical contrast that evokes audit working papers without stylized display quirks. Never italicize a single word inside an `<h1>` as an accent.
- **UI & Prose Sans:** **`IBM Plex Sans`** (`400`, `500`, `600`) — neutral, plain-spoken engineering UI font. All labels and buttons use **sentence case** (zero tracked ALL-CAPS eyebrow labels above headings).
- **Monospace (Restricted):** **`IBM Plex Mono`** (`400`, `500`, `font-variant-numeric: tabular-nums`) — **strictly** inside actual Python code (`connector.py`), filenames (`07_excel_damaged.csv`), Docker flags (`--network=none`), and helper flag codes (`AMBIGUOUS_DATE`, `SILENT_DATA_LOSS`). Never used for section eyebrows, step numbers, or generic marketing subtitles.

| Role | Family | Size / Line-Height | Weight & Tracking | Line Length Limit |
| --- | --- | --- | --- | --- |
| `h1` (Hero headline) | `Newsreader` | `clamp(2.125rem, 3.2vw, 2.75rem)` / `1.12` | `500`, `-0.025em` | `max-width: 24ch` |
| `h2` (Section heading) | `Newsreader` | `clamp(1.5rem, 2.1vw, 1.875rem)` / `1.2` | `500`, `-0.02em` | `max-width: 44ch` |
| `h3` / Ledger heading | `IBM Plex Sans` | `1.0625rem` (`17px`) / `1.35` | `600`, `-0.01em` | `max-width: 60ch` |
| Body & marginal notes | `IBM Plex Sans` | `0.9375rem`–`1rem` / `1.6` | `400`, `0` | **`max-width: 66ch`** (`< 80ch` everywhere) |
| Buttons, tabs, table headers | `IBM Plex Sans` | `0.8125rem`–`0.875rem` / `1.4` | `500` (active tab `500`—zero width shift) | Single line |
| Code, file names, reason codes | `IBM Plex Mono` | `0.75rem`–`0.8125rem` / `1.55` | `400` / `500`, `tabular-nums` | Horizontal scroll inside frame |

### Radius & Elevation System

Two explicit geometric radii replace uniform `rounded-xl`/`rounded-2xl` everywhere:

1. **`--radius-sheet: 2px`** — Working-paper sheets, ruled tables, input fields, stamp tags, and code frames.
2. **`--radius-control: 6px`** — Action buttons, segmented tabs, file picker button, and scrubber handle.

- **Shadows:** **`none` at rest** across all sheets, tables, stage rows, and code blocks (visual separation relies on `#F6F7F5` vs. `#FFFFFF` surface contrast and `1px rgba(23,25,28,0.14)` rules). Elevation shadows appear **exclusively on floating elements** (`Header` dropdown popovers, tooltips, and the scrubber thumb during active drag): `0 10px 24px -8px rgba(23, 25, 28, 0.14)`.

### Motion & Interaction Contract (`emil-design-eng`)

- **Custom easings:** `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)` for press feedback and drawer transitions; zero `ease-in` curves.
- **No decorative entrance stagger or card hover lift:** Remove `.sf-hero-stagger`, `.sf-card-hover`, and hero/section `@keyframes`.
- **Responsive controls:** `.sf-btn:active:not(:disabled) { transform: scale(0.97); }` (`140ms var(--ease-out)`), plus `150ms` `filter: blur(1.5px)` + opacity crossfade when `Copy Python` changes to `Copied`. Hover states are gated behind `@media (hover: hover) and (pointer: fine)`.
- **Hero scrubber (`ZeroPiiScrubber`):** Pointer-captured divider drag (`transform: translateX(...)` + `clip-path: inset(...)`) with instant keyboard stepping (`ArrowLeft` / `ArrowRight`) that disables transition duration on keydown so keyboard navigation feels zero-latency. Clicking any row highlights its source cell, redaction bar, verified output row, and matching `connector.py` line.
- **Reduced motion:** `@media (prefers-reduced-motion: reduce)` keeps opacity/color feedback (`150ms ease`) and strips transforms and blurs.

---

## 4. Architecture & Layout Wireframes

All pages sit on the same unified `#F6F7F5` Ledger Paper canvas—**no dark/light section striping**. Global top navigation shrinks to brand mark, 3 text links (`Pipeline`, `Data boundary`, `Pilot`), and primary action button `Clean a sample file` (removing the 4 status/security/upgrade pills from the header bar; API/Docker readiness moves cleanly into Workbench's pre-run footer status line only).

### 4A. Hero — The Live Redaction & Verification Scrubber (`/`)

Left-aligned editorial header leading directly into the interactive working-paper triptych (Messy Export -> Redacted Prompt Payload -> Verified Output + `connector.py`). Clicking fields or sliding the redaction scrubber is visible **above the fold at `1440px`**.

```text
+------------------------------------------------------------------------------------------------+
| SyncForge                            Pipeline   Data boundary   Pilot     [Clean a sample file] |
+------------------------------------------------------------------------------------------------+
|                                                                                                |
|  Customer spreadsheets into verified Python, without sending raw cells to an LLM.              |
|  Column headers and structural hints leave to synthesize `transform(rows, h)`. Cell values      |
|  stay redacted from Gemini prompts and execute in an offline container.                        |
|  [Clean a sample file]   [Book a pilot]                                                        |
|                                                                                                |
|  WORKING PAPER #01   Sample: [ netsuite_invoices.json | 07_excel_damaged.csv ]                 |
|  +---------------------------------+---------------------------+-----------------------------+ |
|  | 1. Customer input row           | 2. What Gemini receives   | 3. Verified output / code   | |
|  |---------------------------------+---------------------------+-----------------------------| |
|  | invoice_no     "INV-2026-001"   | invoice_no   [██████████] | invoice_id    "INV-2026-001"| |
|  | customer_email " AP@HELIO..."   | customer_email [████████] | billing_email "ap@helio..." | |
|  | billing_contact " Elena Vance"  | billing_contact [███████] | contact_name  "Elena Vance" | |
|  | gross_amt_str  "$1,619.945"     | gross_amt_str  [████████] | amount_cents  161995        | |
|  | phone          "9.15E+11"       | phone        [██████████] | phone  null  [Needs review] | |
|  +---------------------------------+---------------------------+-----------------------------+ |
|  | Redaction bar slider: [ <==== 52% ====> ]  (Raw Export | Split | LLM Prompt Only)          | |
|  |-------------------------------------------------------------------------------------------| |
|  | Generated snippet (`connector.py` — click any row above to trace line):        [Copy code]| |
|  |  10  amounts, f_mrr = h.parse_money(col_amt, quantize_2dp=True, column="mrr")             | |
|  |  11  phones, f_phone = h.normalize_phone(col_phone, column="phone")  # LOSSY_SCI_NOTATION | |
|  +-------------------------------------------------------------------------------------------+ |
+------------------------------------------------------------------------------------------------+
```

### 4B. Pipeline Section (`#pipeline`) — Horizontal 4-Stage Audit Ledger

Numbered markers (`01`–`04`) live **only** here because the backend pipeline genuinely executes four ordered stages (`Sanitize -> Map -> Synthesize -> Verify/Heal`). Rendered as a single ruled ledger grid (`divide-y lg:divide-x`), never 4 rounded icon boxes.

```text
+------------------------------------------------------------------------------------------------+
|  Four stages from raw upload to verified Python                                                |
|  Every synthesis request passes these stages in sequence; unrecoverable cells remain flagged.  |
|------------------------------------------------------------------------------------------------|
|  01 Sanitize                |  02 Map metadata          |  03 Synthesize code   | 04 Verify   |
|  Strip bidi chars, normalize|  Walk nested JSON/CSV     |  Fill fixed           | Compile &   |
|  headers, reject forbidden  |  paths; infer types and   |  transform(rows, h)   | run in      |
|  keys before processing.    |  format classes. Headers  |  body using 8 column  | --network=  |
|                             |  go to Gemini; raw cells  |  helpers and Decimal  | none Docker;|
|  Margin: Layer 1 fails      |  are screened by canary   |  with ROUND_HALF_UP.  | check I1-I4;|
|  closed on injection keys.  |  scan (`llm_gateway.py`). |                       | max 3 tries.|
+-----------------------------+---------------------------+-----------------------+--------------+
```

### 4C. Security & Honest Data Boundary Section (`#data-boundary`)

Replaces dark marketing cards ("Zero-PII Isolation", "cannot leak") with a **Working-Paper Data-Flow Table** stating precisely what runs in browser memory, what crosses to our FastAPI server, what reaches Gemini, and what executes inside Docker.

```text
+------------------------------------------------------------------------------------------------+
|  Where customer data actually goes                                                             |
|  Browser parsing avoids uploading full raw binaries over 5 MiB exports; clicking Synthesize    |
|  sends extracted sample rows to our API strictly so the sandbox can verify generated code.     |
|------------------------------------------------------------------------------------------------|
|  Data item                   | Browser memory | SyncForge API  | Gemini LLM     | Docker       |
|  ----------------------------+----------------+----------------+----------------+--------------|
|  Original CSV/JSON (>10 rows)| Parsed locally | Never uploaded | Not sent       | Not mounted  |
|  Column headers & schema     | Edited locally | Sanitized      | Sent in XML    | Read-only    |
|  Extracted sample rows (<=10)| Extracted      | In-memory only | Not sent*      | Verified I1-4|
|  Generated transform code    | Displayed      | AST + Pyflakes | Generated      | Executed     |
|  --------------------------------------------------------------------------------------------- |
|  * Boundary caveats (from facts.json): ValueCanaryIndex scans every prompt for leaked values   |
|    or PII patterns; canonical 12-file eval reached 100.00% cell accuracy with 0 canary leaks,  |
|    and hold-out seeds ran 92.51%-100.00% (1 substring canary flag recorded on seed 202).       |
+------------------------------------------------------------------------------------------------+
```

### 4D. Engagement / Pilot Section (`#pilot`)

Replaces the fabricated `$0 / $90/mo / Enterprise` pricing grid because authentication, customer accounts, and subscription billing do **not** exist yet (`UPGRADE_CHECKOUT_URL` points to an unintegrated placeholder URL). Offers two concrete, honest actions.

```text
+------------------------------------------------------------------------------------------------+
|  Evaluating SyncForge                                                                          |
|  Self-serve team accounts and billing are not open yet. Test the engine directly in the        |
|  browser sandbox or arrange an engineering pilot on your own messy exports.                    |
|------------------------------------------------------------------------------------------------|
|  Public Sandbox Workbench                 |  Hosted or VPC Pilot                               |
|  Run schemas or local files up to 5 MiB   |  Multi-file evaluation (`12`-class messy suite     |
|  using up to 10 extracted sample rows.    |  baseline), dedicated sandbox runner container,    |
|  Rate-limited to 5 generations per IP     |  and custom schema contracts for your product.     |
|  each UTC day (`FREE_DAILY_GENERATION_LIMIT`).                                                 |
|                                           |                                                    |
|  [Clean a sample file]  -> /workbench     |  [Book a pilot]  -> mailto:founders@syncforge.dev  |
+------------------------------------------------------------------------------------------------+
```

> **Owner decision note regarding pricing copy:** Your prompt noted replacing `$0 / $90 / Custom` because billing does not exist while keeping any prices identical across every screen. This plan removes the `$90/mo` figure, `"Recommended"` tag, and all `"Upgrade to Pro"` buttons from Landing Page, Header, and the HTTP `402` Workbench alert (replacing the `402` banner CTA with `"Book a pilot"` until Stripe/Dodo billing is implemented). If you explicitly want a `$90/mo` commercial rate displayed anyway, we will drive that single number from `facts.json` so `/` and `/workbench` match word-for-word.

### 4E. Workbench (`/workbench`) — Progressive Working Sheet

Fixes header pill clutter (`Zero-Trust`, `History 0`, `API Offline`, `Upgrade to Pro`), ALL-CAPS template category badges, premature 4-tab view switcher before any run exists, idle 4-box stepper, and pre-use upgrade button.

- **Initial / Pre-run State:** Loads cleanly with **Source Schema / Target Schema / Sample Rows (<=10)** and a quiet inline dropdown/list for the 3 sample datasets (`NetSuite -> Stripe Ledger`, `Freight Manifest -> Flexport`, `Workday Export -> Rippling`) plus local `.csv`/`.json` file drop. Right column starts with an empty **Verification Sheet** ready to run—no fake pre-baked output posing as a live container run, no 4 empty tabs, no premature upgrade banner!
- **Post-run State:** Reveals compact tabs (`Diff`, `Mapping`, `Python Code`), `Verified` / `Needs review` stamps (`attempts/3`, `latency_ms`), and `Download connector.py`.

```text
+------------------------------------------------------------------------------------------------+
| SyncForge   Workbench                                          History (0)   Overview          |
+------------------------------------------------------------------------------------------------+
|  Intake Sheet                            |  Verification Output                                |
|  Sample preset: [NetSuite -> Stripe v]   |                                                     |
|  Drop .csv / .json (parses locally,      |  Click "Clean a sample file" to extract schema      |
|  sends up to 10 rows on run)  [Choose]   |  metadata for Gemini and run Docker verification.    |
|------------------------------------------|                                                     |
|  tenant: acme-fintech   fn: transform    |  Status bar (bottom): API online | Docker ready     |
|  [Source (7)] [Target (6)] [Rows (2)]    |                                                     |
|  invoice_ref      string   ERP invoice.. |  (Tabs [Diff] [Mapping] [connector.py] and          |
|  customer_name    string   Customer na.. |   attempt timeline appear after first run)          |
|  ...                                     |                                                     |
|  [Clean a sample file]      (Ctrl+Enter) |                                                     |
+------------------------------------------------------------------------------------------------+
```

---

## 5. Single Source of Truth (`facts.json`) and Copy Audit Table

### Proposed `frontend/src/data/facts.json` (Shared Config)

All numeric claims, limits, module counts, and test/eval figures live in one JSON file imported by Landing Page and Workbench (and cross-checked by a pytest/build test against backend constants):

```json
{
  "stdlib_module_count": 12,
  "sandbox_helper_count": 8,
  "sandbox_memory_mb": 128,
  "sandbox_default_timeout_seconds": 5,
  "sandbox_max_attempts": 3,
  "max_client_upload_mib": 5,
  "max_extracted_sample_rows": 10,
  "free_daily_runs_per_ip": 5,
  "backend_test_count": 293,
  "eval_file_count": 12,
  "eval_canonical_accuracy_pct": 100.0,
  "eval_canonical_first_try_pct": 91.67,
  "eval_holdout_seed_range_pct": [92.51, 100.0],
  "pilot_email": "founders@syncforge.dev",
  "billing_live": false
}
```

### Verified Copy Audit Table (Current Codebase -> Proposed Honest Replacement)

| Location | Current Copy (Observed) | Why It Fails Audit | Proposed Replacement Copy |
| --- | --- | --- | --- |
| `LandingPage.tsx` Hero H1 | `Customer exports in. Verified transform functions out.` | Generic slogan cadence; no hint of mechanism. | `Customer spreadsheets into verified Python, without sending raw cells to an LLM.` |
| `LandingPage.tsx` Hero panel | Mock `control-plane.spec` (`fields_inspected: 5`, `raw_cells_disclosed: 0`, `INVARIANTS I1-I4 VERIFIED`) | Looks like invented terminal metrics before the user interacts. | **Replaced** by the live 3-column interactive redaction scrubber (`Raw row` / `What Gemini receives` / `Verified output`). |
| `LandingPage.tsx` Security `#security` | `Raw PII never reaches the LLM gateway` / `Built so neither prompts nor generated code can leak data` / `0 raw values in LLM prompts` | Overstates absolute safety ("never" / implied "can't leak"); ignores that column headers/descriptions DO go to Gemini and `live_seed_202` recorded 1 canary scanner flag on `08_null_variants.csv`. | `Headers and inferred types go to Gemini; raw cell values are screened before prompt dispatch` + explicit disclosure of `ValueCanaryIndex` and header PII screening. |
| `LandingPage.tsx` Security row 3 & code footer | `10 pure-stdlib modules + Decimal` / `10 stdlib modules` | **Factually wrong:** `ast_guard.py` `ALLOWED_MODULE_SYMBOLS` actually allows **12** stdlib modules (`collections`, `csv`, `datetime`, `decimal`, `functools`, `itertools`, `json`, `math`, `re`, `typing`, `unicodedata`, `uuid`) plus **8** `sandbox_helpers`. | `{facts.stdlib_module_count} standard-library modules and {facts.sandbox_helper_count} verified column helpers, with Decimal ROUND_HALF_UP for money.` |
| `LandingPage.tsx` Security row 4 & Workbench dropzone | `Raw source files are never uploaded to third-party object storage` / `Drop .csv or .json export to infer locally` | Incomplete honesty: omits that clicking generate **does send extracted `sample_rows` (<=10) to our API** for Docker execution. | `Files under 5 MiB are parsed in your browser; up to 10 sample rows are sent to the SyncForge API strictly for sandbox verification when you run synthesis.` |
| `Header` + CTAs | `[Clean a sample file]` | Replaced by amendment | `Try a sample export` (Landing/Header) and `Generate connector` (Workbench) per owner review amendments. |
| `Header.tsx` | 4 stacked pills (`Zero-Trust v`, `History 0`, `Checking.../API Offline`, `Upgrade to Pro`) + `Overview ->` | Crowded pill clutter in every view; `"Checking..."` / `"API Offline"` looks broken to first-time landing page visitors. | **Landing (`/`)**: Brand + 3 links + `Clean a sample file`. **Workbench (`/workbench`)**: Brand + `Overview` + `History` (plain link, shown once `runHistory.length > 0`). API/Docker readiness lives quietly in Workbench's bottom bar. |
| `LandingPage.tsx` Pricing `#pricing` | `$0 Starter`, `$90/mo Pro (Recommended)`, `Custom Enterprise` | Fictional billing grid (`billing_live: false`, placeholder Dodo URL). | **Section `#pilot` (Evaluating SyncForge):** Free sandbox evaluation (`5 runs/IP/UTC day` via `DailyFreeQuotaGuard`) vs. `Book a pilot` hosted/VPC onboarding. No `Recommended` badge. |
| `SandboxDiffPanel.tsx` HTTP 402 Banner | `Daily Free-Tier Limit Reached (5 / day) ... Upgrade to SyncForge Pro ... [Upgrade to Pro ($90/mo)]` | Points users to a non-existent checkout flow instead of explaining what happened and what to do next. | `Daily evaluation limit reached (5/5 runs used today for this IP). Wait until UTC midnight for automatic reset, or book a pilot for dedicated quota.` + `[Book a pilot]`. |
| `SchemaEditorPanel.tsx` | `ONBOARDING TEMPLATES` + uppercase category tags (`FINTECH / ERP`, `LOGISTICS`, `HRTECH`) + `Synthesize & Verify Connector` | ALL-CAPS eyebrows and labels on cards; long vague button label. | `Sample datasets` (sentence-case `<select>` or ruled list without caps pills) + button `Clean a sample file`. |
| `SandboxDiffPanel.tsx` Error boxes | `HTTP {status} · {errorType}: {message}` | Raw exception/type concatenation; joins with middle dot. | **Actionable engineering copy:** e.g., for `RateLimitExceeded`: `Too many runs in 60s. Wait {retryAfterSeconds}s and retry.`; for `SanitizationError`: `Blocked unsafe key "{field}". Rename the header or remove control characters before retrying.` |

---

## 6. Two-Pass Self-Critique

### Pass 1 Traits Found & Eliminated in Pass 2

1. **Dark/Light Section Alternation:** Pass 1 initially considered keeping dark slate `#090D16` in the top navigation bar or code viewer even after moving the Hero to light paper. **Pass 2 change:** Removed dark striping completely (`Header` sits on `#F6F7F5` with a `1px` bottom rule; `connector.py` renders as an archival crisp white working-paper sheet with `#F6F7F5` line-number gutter so `#0A0A0A` appears *only* for PII redaction bars).
2. **Hero Stat Strip & Mock Control-Plane Card:** Even on light paper, Pass 1's draft hero placed a headline column next to a bordered `"Status Summary"` box. **Pass 2 change:** Killed the summary box completely—the **live privacy-boundary redaction scrubber IS the hero** right under the headline, showing real input vs. redacted prompt vs. verified output immediately.
3. **Hidden Card Chrome in Pipeline, Security, and Engagement:** Pass 1 used `rounded-lg` containers around each stage, security guarantee, and pilot option. **Pass 2 change:** Converted all three sections into `1px` hairline-ruled ledger tables/columns sitting flush on `#F6F7F5` / `#FFFFFF` with zero drop shadows and `2px` architectural sheet geometry.
4. **Crowded Workbench Pre-Run Chrome:** Pass 1 left `SchemaEditorPanel`'s uppercase category preset cards (`FINTECH / ERP`), `Zero-Trust` header popover pill, and `SandboxDiffPanel`'s empty 4-tab view switcher visible on initial `/workbench` load. **Pass 2 change:** Condensed the preset picker into a plain sentence-case selector, moved health diagnostics into Workbench's quiet footer line, and kept result tabs + stepper hidden until the user triggers their first run (or selects a verified preset preview explicitly).

### Emil Kowalski Interaction & Polish Checklist

| Before | After | Why |
| --- | --- | --- |
| `transition-colors duration-150` and `.sf-card-hover:hover { translateY(-2px) }` on static grid boxes | Hover transforms removed from static sheets/rows; `.sf-btn:active` uses `scale(0.97)` over `140ms var(--ease-out)` | Avoids decorative SaaS hover bounce; focuses responsiveness on real buttons. |
| Duplicated active tab label using `font-semibold` over `font-medium` base in `SegmentedTabs` | Same `font-medium` weight in both layers + `[scrollbar-width:none]` | Prevents sub-pixel width overflow and horizontal scrollbars. |
| `.sf-hero-stagger` `@keyframes` cascade hiding Hero copy at `opacity: 0` | Zero entrance animation on Hero or section blocks; `150ms` `filter: blur(1.5px)` crossfade only on `Copy code -> Copied` | Skeptical engineers read above-the-fold proof immediately at frame 0; motion answers explicit user clicks only. |
| Hardcoded magic numbers (`10 modules`, `239`/`266 tests`, `$90/mo`) duplicated across TSX files | Single `frontend/src/data/facts.json` referenced by `/` and `/workbench` | Prevents silent copy/code drift when backend limits or test suites change. |

---

## Next Step (Awaiting Review)

Review this plan and confirm two items before any frontend code changes begin:
1. **Engagement & Billing Copy:** Confirm removing `$90/mo` Pro / `Upgrade to Pro` everywhere in favor of `Clean a sample file` (`5` free daily runs/IP) and `Book a pilot`, or advise if an explicit pilot price should be shown identically across all screens.
2. **Font Pairing & Palette Approval:** Confirm `Newsreader` + `IBM Plex Sans` + restricted `IBM Plex Mono` on `#F6F7F5` Ledger Paper / `#FFFFFF` Sheet / `#0A0A0A` Redaction Black / `#166534` Audit Verified / `#B45309` Audit Review.
