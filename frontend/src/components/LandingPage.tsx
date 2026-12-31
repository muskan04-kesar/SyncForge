import {
  ArrowRight,
  Check,
  CheckCircle2,
  Code2,
  Container,
  Copy,
  EyeOff,
  FileCheck2,
  FileSpreadsheet,
  Lock,
  ShieldCheck,
  Sparkles,
  Terminal,
  Zap,
} from "lucide-react";
import { useState } from "react";
import { CHECKOUT_URL } from "../lib/api";
import { renderPythonLineTokens } from "../lib/pythonSyntax";
import type { AppRoute } from "./Header";
import { SegmentedTabs, type SegmentedTabItem } from "./ui/SegmentedTabs";
import { ZeroPiiScrubber, type DemoFieldMeta } from "./ui/ZeroPiiScrubber";

interface LandingPageProps {
  onNavigate: (route: AppRoute, sectionId?: string) => void;
  onTryDemoInWorkbench: () => void;
}

const PIPELINE_STEPS = [
  {
    step: "01",
    title: "Sanitize",
    icon: ShieldCheck,
    badge: "Layer 1 · Fail-Closed",
    description:
      "Strips raw PII and normalizes field identifiers against injection payloads, prototype pollution, and Unicode homoglyphs.",
  },
  {
    step: "02",
    title: "Zero-PII Map",
    icon: EyeOff,
    badge: "<untrusted_structural_profile>",
    description:
      "Infers semantic field mappings from structural metadata only—column types, nullability, and safe regex format hints.",
  },
  {
    step: "03",
    title: "Code Synth",
    icon: Code2,
    badge: "Decimal + ROUND_HALF_UP",
    description:
      "Generates deterministic pure-stdlib Python with Decimal and ROUND_HALF_UP financial precision across a 10-module allowlist.",
  },
  {
    step: "04",
    title: "Docker Verify",
    icon: Container,
    badge: "UID 65532 · --network=none",
    description:
      "Validates AST safety and executes inside an ephemeral, network-isolated container (UID 65532), auto-healing up to 3x.",
  },
] as const;

type DemoSampleId = "inv-01" | "inv-02";

const DEMO_TABS: readonly SegmentedTabItem<DemoSampleId>[] = [
  { id: "inv-01", label: "Invoice #1 · Helios Capital" },
  { id: "inv-02", label: "Invoice #2 · Northstar Treasury" },
] as const;

const DEMO_SAMPLES: Record<
  DemoSampleId,
  {
    rawPayload: Record<string, string>;
    outputPreview: Record<string, string | number>;
  }
> = {
  "inv-01": {
    rawPayload: {
      invoice_no: "INV-2026-001",
      customer_email: "  AP.FINANCE@HELIOSCAP.COM ",
      billing_contact: "  Elena Vance  ",
      gross_amt_str: "$1,619.945",
      issued_date: "2026-12-05",
    },
    outputPreview: {
      invoice_id: "INV-2026-001",
      billing_email: "ap.finance@helioscap.com",
      contact_name: "Elena Vance",
      amount_cents: 161995,
      issued_year: 2026,
    },
  },
  "inv-02": {
    rawPayload: {
      invoice_no: "INV-2026-002",
      customer_email: "billing@northstar.io",
      billing_contact: "Marcus Chen",
      gross_amt_str: "270.00",
      issued_date: "2025-11-18",
    },
    outputPreview: {
      invoice_id: "INV-2026-002",
      billing_email: "billing@northstar.io",
      contact_name: "Marcus Chen",
      amount_cents: 27000,
      issued_year: 2025,
    },
  },
};

const SANITIZED_PROFILE: readonly DemoFieldMeta[] = [
  {
    field_name: "invoice_no",
    inferred_type: "string",
    format_hints: ["alphanumeric-ref"],
  },
  {
    field_name: "customer_email",
    inferred_type: "string",
    format_hints: ["email-format", "whitespace-padded"],
  },
  {
    field_name: "billing_contact",
    inferred_type: "string",
    format_hints: ["whitespace-padded"],
  },
  {
    field_name: "gross_amt_str",
    inferred_type: "string",
    format_hints: ["currency-string"],
  },
  {
    field_name: "issued_date",
    inferred_type: "string",
    format_hints: ["ISO-date"],
  },
];

// 1-indexed line mapping for synchronized hover/click highlighting in the code card
const FIELD_CODE_LINES: Record<string, number[]> = {
  invoice_no: [16],
  customer_email: [17],
  billing_contact: [18],
  gross_amt_str: [7, 8, 9, 10, 11, 12, 19],
  issued_date: [13, 20],
};

const DEMO_PYTHON_CODE = [
  "import re",
  "from datetime import date",
  "from decimal import Decimal, ROUND_HALF_UP",
  "",
  "",
  "def transform(payload: dict) -> dict:",
  '    cleaned_amt = re.sub(r"[^0-9.-]", "", str(payload.get("gross_amt_str", "0")))',
  "    amount_cents = int(",
  '        (Decimal(cleaned_amt) * Decimal("100")).quantize(',
  '            Decimal("1"), rounding=ROUND_HALF_UP',
  "        )",
  "    )",
  '    issued = str(payload.get("issued_date", "")).strip()',
  "",
  "    return {",
  '        "invoice_id": str(payload.get("invoice_no", "")).strip(),',
  '        "billing_email": str(payload.get("customer_email", "")).strip().lower(),',
  '        "contact_name": str(payload.get("billing_contact", "")).strip(),',
  '        "amount_cents": amount_cents,',
  '        "issued_year": date.fromisoformat(issued[:10]).year,',
  "    }",
].join("\n");

const SECURITY_CARDS = [
  {
    icon: Lock,
    title: "Raw PII Never Leaves Your Control Plane",
    detail:
      "Sample rows stay strictly in memory for local container verification. Gemini receives only sanitized schemas and regex format hints inside fenced <untrusted_structural_profile> tags.",
    meta: "0 raw values sent to LLM",
  },
  {
    icon: Container,
    title: "Untrusted Code Never Touches Your Host",
    detail:
      "Every generated function runs inside an ephemeral non-root container enforced with --read-only, --cap-drop=ALL, --network=none, --pids-limit=32, and UID 65532.",
    meta: "Ephemeral Docker Sandbox",
  },
  {
    icon: FileCheck2,
    title: "Deterministic & Audit-Ready Output",
    detail:
      "Static AST verification blocks ClassDef, dynamic imports, reflection, and host builtins while enforcing exact integer minor units with Decimal + ROUND_HALF_UP.",
    meta: "10 Pure Stdlib Modules Only",
  },
  {
    icon: FileSpreadsheet,
    title: "In-Browser File Parsing",
    detail:
      "Customer .csv and .json exports dropped into the Workbench are parsed and inferred strictly inside browser memory—raw files never touch third-party storage.",
    meta: "5 MiB Local Browser Parser",
  },
] as const;

export function LandingPage({
  onNavigate,
  onTryDemoInWorkbench,
}: LandingPageProps) {
  const [selectedSampleId, setSelectedSampleId] = useState<DemoSampleId>("inv-01");
  const [activeField, setActiveField] = useState<string | null>("gross_amt_str");
  const [copiedDemoCode, setCopiedDemoCode] = useState(false);

  const activeSample = DEMO_SAMPLES[selectedSampleId];
  const demoLines = DEMO_PYTHON_CODE.split("\n");
  const highlightedLines = new Set(
    activeField ? (FIELD_CODE_LINES[activeField] ?? []) : []
  );

  const handleCopyDemoCode = async () => {
    try {
      await navigator.clipboard.writeText(DEMO_PYTHON_CODE);
      setCopiedDemoCode(true);
      window.setTimeout(() => setCopiedDemoCode(false), 1800);
    } catch {
      // Clipboard API may be blocked in non-HTTPS contexts.
    }
  };

  return (
    <div className="flex flex-col">
      {/* 1. Dark Hero Section */}
      <section className="bg-hero-grid border-b border-slate-800/80 px-4 pb-20 pt-16 text-white sm:px-6 sm:pb-24 sm:pt-24 lg:px-8">
        <div className="mx-auto max-w-5xl text-center">
          <div className="sf-hero-stagger sf-stagger-1 inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-1 text-xs font-medium text-emerald-300">
            <Sparkles className="h-3.5 w-3.5" />
            <span>Zero-Trust Onboarding &amp; Connector Synthesis</span>
          </div>

          <h1 className="sf-hero-stagger sf-stagger-2 mx-auto mt-6 max-w-4xl text-4xl font-bold tracking-[-0.03em] text-white sm:text-5xl lg:text-[3.5rem] lg:leading-[1.06]">
            Customer exports in.{" "}
            <span className="bg-gradient-to-r from-emerald-400 via-teal-300 to-emerald-300 bg-clip-text text-transparent">
              Verified transform functions out.
            </span>
          </h1>

          <p className="sf-hero-stagger sf-stagger-3 mx-auto mt-6 max-w-[62ch] text-base leading-relaxed text-slate-300 sm:text-lg">
            B2B SaaS engineering and integrations teams convert messy customer{" "}
            <code className="rounded bg-slate-800/90 px-1.5 py-0.5 text-sm text-emerald-300">
              .csv
            </code>{" "}
            and{" "}
            <code className="rounded bg-slate-800/90 px-1.5 py-0.5 text-sm text-teal-300">
              .json
            </code>{" "}
            exports into deterministic,{" "}
            <code className="rounded bg-slate-800/90 px-1.5 py-0.5 text-sm text-slate-100">
              Decimal
            </code>
            -safe Python{" "}
            <code className="rounded bg-slate-800/90 px-1.5 py-0.5 text-sm text-emerald-300">
              transform(payload)
            </code>{" "}
            functions—without exposing customer PII to an LLM or running untrusted code on
            your host.
          </p>

          {/* Trust Badges */}
          <div className="sf-hero-stagger sf-stagger-3 mt-8 flex flex-wrap items-center justify-center gap-2.5 text-xs">
            {[
              "Zero-PII LLM Isolation",
              "Non-Root Docker Sandbox (--network=none)",
              "100% Pure Stdlib Python",
            ].map((badge) => (
              <span
                key={badge}
                className="inline-flex items-center gap-1.5 rounded-full border border-slate-700/80 bg-slate-900/75 px-3 py-1.5 font-mono text-[11px] text-slate-200"
              >
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                <span>{badge}</span>
              </span>
            ))}
          </div>

          {/* Primary & Secondary CTAs */}
          <div className="sf-hero-stagger sf-stagger-4 mt-9 flex flex-wrap items-center justify-center gap-3.5">
            <button
              type="button"
              onClick={() => onNavigate("/workbench")}
              className="sf-btn inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-6 py-3 text-sm font-semibold text-slate-950 shadow-lg shadow-emerald-500/20 hover:bg-emerald-400"
            >
              <Terminal className="h-4 w-4" />
              <span>Open the Workbench</span>
              <ArrowRight className="h-4 w-4" />
            </button>

            <a
              href="#pricing"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/", "pricing");
              }}
              className="sf-btn inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900/80 px-6 py-3 text-sm font-semibold text-slate-100 hover:border-slate-500 hover:bg-slate-800"
            >
              <span>View Pricing</span>
            </a>
          </div>

          {/* Quiet Telemetry Baseline */}
          <div className="mx-auto mt-14 grid max-w-3xl grid-cols-1 gap-3 border-t border-slate-800/80 pt-8 text-left sm:grid-cols-3">
            <div className="rounded-xl border border-slate-800/80 bg-slate-900/45 px-4 py-3">
              <div className="font-mono text-xs font-semibold text-emerald-400 tabular-nums">
                0 raw values
              </div>
              <div className="mt-0.5 text-xs text-slate-400">
                Structural profile isolation prevents PII egress to Gemini
              </div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-slate-900/45 px-4 py-3">
              <div className="font-mono text-xs font-semibold text-emerald-400 tabular-nums">
                Up to 3x auto-heal
              </div>
              <div className="mt-0.5 text-xs text-slate-400">
                LangGraph repairs AST and container errors autonomously
              </div>
            </div>
            <div className="rounded-xl border border-slate-800/80 bg-slate-900/45 px-4 py-3">
              <div className="font-mono text-xs font-semibold text-emerald-400">
                ROUND_HALF_UP
              </div>
              <div className="mt-0.5 text-xs text-slate-400">
                Deterministic integer cents via Decimal financial precision
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 2. Light Section — How It Works (The 4-Phase Pipeline) */}
      <section id="how-it-works" className="border-b border-slate-200 bg-white py-20 sm:py-24">
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6 lg:px-8">
          <div className="max-w-2xl">
            <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-600">
              How It Works
            </div>
            <h2 className="mt-2 text-3xl font-bold tracking-[-0.02em] text-slate-900 sm:text-4xl">
              Four fail-closed phases from messy schema to verified code.
            </h2>
            <p className="mt-3 max-w-[60ch] text-base text-slate-600">
              Every customer onboarding run flows through an auditable state machine designed
              so raw customer data and untrusted AI code never intersect unsafely.
            </p>
          </div>

          <div className="mt-12 grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-4">
            {PIPELINE_STEPS.map((item, index) => {
              const Icon = item.icon;
              return (
                <div
                  key={item.step}
                  className="sf-card-hover relative flex flex-col justify-between rounded-2xl border border-slate-200 bg-slate-50/75 p-6 shadow-xs hover:border-emerald-500/45 hover:bg-white"
                >
                  <div>
                    <div className="flex items-center justify-between">
                      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-500/20 bg-emerald-500/10 text-emerald-600">
                        <Icon className="h-5 w-5" />
                      </div>
                      <span className="font-mono text-xs font-semibold text-slate-400 tabular-nums">
                        {item.step} / 04
                      </span>
                    </div>

                    <h3 className="mt-5 text-lg font-semibold text-slate-900">
                      {item.title}
                    </h3>
                    <p className="mt-2 text-sm leading-relaxed text-slate-600">
                      {item.description}
                    </p>
                  </div>

                  <div className="mt-5 flex items-center justify-between border-t border-slate-200/80 pt-3">
                    <span className="font-mono text-[11px] font-medium text-emerald-700">
                      {item.badge}
                    </span>
                    {index < PIPELINE_STEPS.length - 1 && (
                      <ArrowRight className="hidden h-4 w-4 text-slate-300 lg:block" />
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* 3. Light Section — Interactive Live Code & Demo Showcase */}
      <section id="live-demo" className="border-b border-slate-200 bg-slate-50 py-20 sm:py-24">
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6 lg:px-8">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div className="max-w-2xl">
              <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-600">
                Interactive Demo Showcase
              </div>
              <h2 className="mt-2 text-3xl font-bold tracking-[-0.02em] text-slate-900 sm:text-4xl">
                Scrub between raw PII and what the LLM actually sees.
              </h2>
              <p className="mt-3 max-w-[60ch] text-base text-slate-600">
                Drag the divider across the incoming NetSuite invoice or click any field to
                trace its pure-stdlib <code className="font-mono text-slate-900">Decimal</code>{" "}
                implementation in the verified output.
              </p>
            </div>

            <SegmentedTabs
              items={DEMO_TABS}
              value={selectedSampleId}
              onChange={setSelectedSampleId}
              tone="light"
              accent="emerald"
              ariaLabel="Select NetSuite invoice sample"
            />
          </div>

          {/* 3-Column Interactive Showcase */}
          <div className="mt-8 grid grid-cols-1 gap-5 lg:grid-cols-12">
            {/* Column 1-2 (Span 5): Pointer-Captured Clip-Path PII Scrubber */}
            <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-5">
              <div>
                <div className="mb-3 flex items-center justify-between gap-2">
                  <div>
                    <h3 className="text-xs font-semibold text-slate-900">
                      1. Customer Export &amp; Zero-PII Boundary
                    </h3>
                    <p className="text-[11px] text-slate-500">
                      Contains <code className="font-mono">customer_email</code>,{" "}
                      <code className="font-mono">billing_contact</code>,{" "}
                      <code className="font-mono">gross_amt_str</code>
                    </p>
                  </div>
                </div>

                <ZeroPiiScrubber
                  rawPayload={activeSample.rawPayload}
                  structuralProfile={SANITIZED_PROFILE}
                  activeField={activeField}
                  onSelectField={setActiveField}
                />
              </div>

              <div className="mt-3 rounded-xl border border-slate-200 bg-slate-50 p-3">
                <div className="mb-1 flex items-center justify-between text-[11px] font-semibold text-slate-700">
                  <span>Verified Container Output Preview</span>
                  <span className="font-mono text-[10px] text-emerald-700">
                    Docker UID 65532
                  </span>
                </div>
                <pre className="overflow-x-auto font-mono text-[11px] leading-relaxed text-slate-800">
                  {JSON.stringify(activeSample.outputPreview, null, 2)}
                </pre>
              </div>
            </div>

            {/* Column 2 (Span 3): Sanitized Structural Field Map Selector */}
            <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-3">
              <div>
                <div className="flex items-center justify-between gap-2 border-b border-slate-200 pb-3">
                  <div>
                    <h3 className="text-xs font-semibold text-slate-900">
                      2. Sanitized Field Map
                    </h3>
                    <p className="text-[11px] text-slate-500">
                      Select field to trace code
                    </p>
                  </div>
                  <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-700">
                    <EyeOff className="h-3 w-3" />
                    0 PII
                  </span>
                </div>

                <div className="mt-3 space-y-2">
                  {SANITIZED_PROFILE.map((field) => {
                    const isSelected = activeField === field.field_name;
                    return (
                      <button
                        key={field.field_name}
                        type="button"
                        onClick={() =>
                          setActiveField(isSelected ? null : field.field_name)
                        }
                        className={`sf-btn flex w-full flex-col gap-1.5 rounded-xl border px-3 py-2 text-left ${
                          isSelected
                            ? "border-emerald-500 bg-emerald-50/70"
                            : "border-slate-200 bg-slate-50/70 hover:border-slate-300 hover:bg-white"
                        }`}
                      >
                        <div className="flex w-full items-center justify-between gap-2">
                          <span className="font-mono text-xs font-semibold text-slate-900">
                            {field.field_name}
                          </span>
                          <span className="rounded bg-slate-200/80 px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-700">
                            {field.inferred_type}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1">
                          {field.format_hints.map((hint) => (
                            <span
                              key={hint}
                              className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 font-mono text-[10px] text-emerald-700"
                            >
                              {hint}
                            </span>
                          ))}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="mt-3 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-[11px] text-slate-600">
                Wrapped inside{" "}
                <span className="font-semibold text-slate-900">
                  &lt;untrusted_structural_profile&gt;
                </span>{" "}
                delimiters.
              </div>
            </div>

            {/* Column 3 (Span 4): Clean Verified Python Output */}
            <div className="flex flex-col rounded-2xl border border-slate-800 bg-[#090d16] text-slate-100 shadow-lg lg:col-span-4">
              <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
                <div>
                  <h3 className="text-xs font-semibold text-white">
                    3. Verified Python Transform
                  </h3>
                  <div className="font-mono text-[11px] text-emerald-400">
                    AST verified &middot; pure stdlib
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void handleCopyDemoCode()}
                  className="sf-btn inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-slate-600 hover:bg-slate-800"
                >
                  {copiedDemoCode ? (
                    <>
                      <Check className="h-3.5 w-3.5 text-emerald-400" />
                      <span className="text-emerald-300">Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy className="h-3.5 w-3.5" />
                      <span>Copy</span>
                    </>
                  )}
                </button>
              </div>

              <div className="flex-1 overflow-auto p-4">
                <pre className="font-mono text-xs leading-relaxed">
                  <code>
                    {demoLines.map((line, idx) => {
                      const lineNumber = idx + 1;
                      const isHighlighted = highlightedLines.has(lineNumber);
                      return (
                        <div
                          key={lineNumber}
                          className={`table-row transition-colors duration-150 ${
                            isHighlighted ? "bg-emerald-500/15" : ""
                          }`}
                        >
                          <span
                            className={`table-cell select-none pr-3 text-right tabular-nums ${
                              isHighlighted
                                ? "font-semibold text-emerald-400"
                                : "text-slate-600"
                            }`}
                          >
                            {lineNumber}
                          </span>
                          <span className="table-cell whitespace-pre">
                            {renderPythonLineTokens(line)}
                          </span>
                        </div>
                      );
                    })}
                  </code>
                </pre>
              </div>

              <div className="border-t border-slate-800 px-4 py-3">
                <button
                  type="button"
                  onClick={onTryDemoInWorkbench}
                  className="sf-btn inline-flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-2.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400"
                >
                  <span>Try this in the Workbench</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 4. Dark Band — Zero-Trust Security Architecture */}
      <section
        id="security"
        className="bg-security-band border-b border-slate-800 px-4 py-20 text-white sm:px-6 sm:py-24 lg:px-8"
      >
        <div className="mx-auto max-w-[1440px]">
          <div className="max-w-2xl">
            <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-400">
              Zero-Trust Architecture
            </div>
            <h2 className="mt-2 text-3xl font-bold tracking-[-0.02em] text-white sm:text-4xl">
              Engineered for teams that cannot gamble with tenant data.
            </h2>
            <p className="mt-3 max-w-[60ch] text-base text-slate-300">
              Defense-in-depth enforcement across input sanitization, AST verification,
              ephemeral kernel containment, and browser-local file handling.
            </p>
          </div>

          <div className="mt-12 grid grid-cols-1 gap-5 md:grid-cols-2">
            {SECURITY_CARDS.map((card) => {
              const Icon = card.icon;
              return (
                <div
                  key={card.title}
                  className="sf-card-hover flex flex-col justify-between rounded-2xl border border-slate-800 bg-slate-900/60 p-6 backdrop-blur-sm hover:border-emerald-500/40"
                >
                  <div>
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
                        <Icon className="h-5 w-5" />
                      </div>
                      <span className="rounded-full border border-slate-700 bg-slate-950 px-3 py-1 font-mono text-[11px] text-emerald-300">
                        {card.meta}
                      </span>
                    </div>

                    <h3 className="mt-5 text-lg font-semibold text-white">
                      {card.title}
                    </h3>
                    <p className="mt-2 text-sm leading-relaxed text-slate-300">
                      {card.detail}
                    </p>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* 5. Light Section — Transparent Pricing */}
      <section id="pricing" className="border-b border-slate-200 bg-white py-20 sm:py-24">
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-2xl text-center">
            <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-600">
              Transparent Pricing
            </div>
            <h2 className="mt-2 text-3xl font-bold tracking-[-0.02em] text-slate-900 sm:text-4xl">
              Start verifying connectors free. Scale cleanly at $90/mo.
            </h2>
            <p className="mt-3 text-base text-slate-600">
              No per-seat bloat or unpredictable row taxes. Export portable Python modules
              you own forever.
            </p>
          </div>

          <div className="mt-12 grid grid-cols-1 gap-6 lg:grid-cols-3">
            {/* Starter Tier */}
            <div className="sf-card-hover flex flex-col justify-between rounded-2xl border border-slate-200 bg-slate-50/75 p-7 shadow-xs hover:border-slate-300">
              <div>
                <div className="text-sm font-semibold text-slate-900">Starter</div>
                <div className="mt-3 flex items-baseline gap-1">
                  <span className="text-4xl font-bold tracking-tight text-slate-900 tabular-nums">
                    $0
                  </span>
                  <span className="text-sm text-slate-500">/mo</span>
                </div>
                <p className="mt-2 text-sm text-slate-600">
                  Evaluate zero-trust connector synthesis against real sample schemas.
                </p>

                <ul className="mt-6 space-y-3 text-sm text-slate-700">
                  {[
                    "5 sandbox connector generations / day",
                    "Client-side CSV & JSON schema inference",
                    "Ephemeral Docker container verification",
                    "Pure stdlib connector.py export",
                  ].map((feat) => (
                    <li key={feat} className="flex items-start gap-2.5">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <button
                type="button"
                onClick={() => onNavigate("/workbench")}
                className="sf-btn mt-8 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-900 hover:bg-slate-100"
              >
                <span>Start in Workbench</span>
                <ArrowRight className="h-4 w-4" />
              </button>
            </div>

            {/* Pro Tier ($90/mo — Most Popular) */}
            <div className="sf-card-hover relative flex flex-col justify-between rounded-2xl border-2 border-emerald-500 bg-white p-7 shadow-xl shadow-emerald-500/10">
              <div className="absolute -top-3.5 right-6 rounded-full bg-emerald-500 px-3 py-1 font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-950">
                Most Popular
              </div>

              <div>
                <div className="text-sm font-semibold text-emerald-700">Pro</div>
                <div className="mt-3 flex items-baseline gap-1">
                  <span className="text-4xl font-bold tracking-tight text-slate-900 tabular-nums">
                    $90
                  </span>
                  <span className="text-sm text-slate-500">/mo</span>
                </div>
                <p className="mt-2 text-sm text-slate-600">
                  For B2B SaaS onboarding teams shipping production customer connectors.
                </p>

                <ul className="mt-6 space-y-3 text-sm text-slate-700">
                  {[
                    "Unlimited connector generations",
                    "Priority LangGraph self-healing synthesis",
                    "Commercial B2B SaaS production usage",
                    "Dedicated engineering support",
                  ].map((feat) => (
                    <li key={feat} className="flex items-start gap-2.5">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <a
                href={CHECKOUT_URL}
                target="_blank"
                rel="noopener noreferrer"
                className="sf-btn mt-8 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-2.5 text-sm font-semibold text-slate-950 shadow-sm hover:bg-emerald-400"
              >
                <Zap className="h-4 w-4 fill-current" />
                <span>Upgrade to Pro ($90/mo)</span>
              </a>
            </div>

            {/* Enterprise Tier */}
            <div className="sf-card-hover flex flex-col justify-between rounded-2xl border border-slate-200 bg-slate-50/75 p-7 shadow-xs hover:border-slate-300">
              <div>
                <div className="text-sm font-semibold text-slate-900">Enterprise</div>
                <div className="mt-3 flex items-baseline gap-1">
                  <span className="text-4xl font-bold tracking-tight text-slate-900">
                    Custom
                  </span>
                </div>
                <p className="mt-2 text-sm text-slate-600">
                  Self-hosted VPC deployment with custom security contracts and SLAs.
                </p>

                <ul className="mt-6 space-y-3 text-sm text-slate-700">
                  {[
                    "Self-hosted Ubuntu / VPC Docker deployment",
                    "Custom schema contracts & validation rules",
                    "Private Gemini / Vertex endpoint routing",
                    "Enterprise security review & SLA",
                  ].map((feat) => (
                    <li key={feat} className="flex items-start gap-2.5">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="mt-8 flex flex-col gap-2">
                <a
                  href="mailto:founders@syncforge.dev?subject=SyncForge%20Enterprise%20Deployment"
                  className="sf-btn inline-flex w-full items-center justify-center gap-2 rounded-xl border border-slate-900 bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-800"
                >
                  <span>Contact Engineering</span>
                  <ArrowRight className="h-4 w-4" />
                </a>
                <button
                  type="button"
                  onClick={() => onNavigate("/workbench")}
                  className="sf-btn inline-flex w-full items-center justify-center rounded-xl py-1.5 text-xs font-medium text-slate-600 hover:text-slate-900"
                >
                  Or test in the Workbench &rarr;
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 6. Minimal Enterprise Footer */}
      <footer className="bg-[#090d16] px-4 py-10 text-slate-400 sm:px-6 lg:px-8">
        <div className="mx-auto flex max-w-[1440px] flex-col items-start justify-between gap-6 sm:flex-row sm:items-center">
          <div>
            <div className="text-sm font-semibold text-white">SyncForge</div>
            <p className="mt-1 text-xs text-slate-400">
              Zero-PII autonomous connector synthesis · Ephemeral Docker sandbox
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-5 text-xs">
            <a
              href="/#how-it-works"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/", "how-it-works");
              }}
              className="transition-colors duration-150 hover:text-white"
            >
              How It Works
            </a>
            <a
              href="/#live-demo"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/", "live-demo");
              }}
              className="transition-colors duration-150 hover:text-white"
            >
              Live Demo
            </a>
            <a
              href="/#security"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/", "security");
              }}
              className="transition-colors duration-150 hover:text-white"
            >
              Security
            </a>
            <a
              href="/#pricing"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/", "pricing");
              }}
              className="transition-colors duration-150 hover:text-white"
            >
              Pricing
            </a>
            <button
              type="button"
              onClick={() => onNavigate("/workbench")}
              className="sf-btn font-semibold text-emerald-400 hover:text-emerald-300"
            >
              Open Workbench
            </button>
          </div>
        </div>
      </footer>
    </div>
  );
}
