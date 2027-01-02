import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { SYNCFORGE_FACTS } from "../lib/facts";
import { renderPythonLineTokens } from "../lib/pythonSyntax";
import type { AppRoute } from "./Header";
import { SegmentedTabs, type SegmentedTabItem } from "./ui/SegmentedTabs";
import { ZeroPiiScrubber, type DemoFieldMeta } from "./ui/ZeroPiiScrubber";

interface LandingPageProps {
  onNavigate: (route: AppRoute, sectionId?: string) => void;
  onTryDemoInWorkbench: () => void;
}

type DemoSampleId = "netsuite" | "excel";

interface HeroDemoSpec {
  id: DemoSampleId;
  fileName: string;
  status: "verified" | "verified_with_flags";
  rawPayload: Record<string, string>;
  outputRows: Array<{
    outputKey: string;
    sourceKey: string;
    value: string;
    needsReview?: boolean;
    reasonCode?: string;
  }>;
  profile: readonly DemoFieldMeta[];
  codeLines: string[];
  fieldCodeLines: Record<string, number[]>;
}

const DEMO_TABS: readonly SegmentedTabItem<DemoSampleId>[] = [
  { id: "netsuite", label: "netsuite_invoices.json" },
  { id: "excel", label: "07_excel_damaged.csv" },
] as const;

const HERO_DEMOS: Record<DemoSampleId, HeroDemoSpec> = {
  netsuite: {
    id: "netsuite",
    fileName: "netsuite_invoices.json",
    status: "verified",
    rawPayload: {
      invoice_no: "INV-2026-001",
      customer_email: "  AP@HELIOSCAP.COM ",
      billing_contact: "  Elena Vance  ",
      gross_amt_str: "$1,619.945",
      issued_date: "2026-12-05",
    },
    outputRows: [
      { outputKey: "invoice_id", sourceKey: "invoice_no", value: '"INV-2026-001"' },
      { outputKey: "billing_email", sourceKey: "customer_email", value: '"ap@helioscap.com"' },
      { outputKey: "contact_name", sourceKey: "billing_contact", value: '"Elena Vance"' },
      { outputKey: "amount_cents", sourceKey: "gross_amt_str", value: "161995" },
      { outputKey: "issued_date", sourceKey: "issued_date", value: '"2026-12-05"' },
    ],
    profile: [
      {
        field_name: "invoice_no",
        inferred_type: "string",
        format_hints: ["alphanumeric_ref"],
        masked: false,
      },
      {
        field_name: "customer_email",
        inferred_type: "string",
        format_hints: ["email_like"],
        masked: true,
      },
      {
        field_name: "billing_contact",
        inferred_type: "string",
        format_hints: ["free_text"],
        masked: true,
      },
      {
        field_name: "gross_amt_str",
        inferred_type: "string",
        format_hints: ["numeric_string"],
        masked: true,
      },
      {
        field_name: "issued_date",
        inferred_type: "string",
        format_hints: ["iso_date"],
        masked: true,
      },
    ],
    codeLines: [
      "def transform(rows: list[dict], h) -> dict:",
      '    names_raw = [r.get("billing_contact") for r in rows]',
      '    amts_raw = [r.get("gross_amt_str") for r in rows]',
      '    dates_raw = [r.get("issued_date") for r in rows]',
      '    names, f_nm = h.normalize_text(names_raw, "contact")',
      '    amts, f_amt = h.parse_money(amts_raw, quantize_2dp=True)',
      '    dates, f_dt = h.parse_dates(dates_raw, "issued_date")',
      "    out = []",
      "    for i, r in enumerate(rows):",
      '        c = int((amts[i] * Decimal("100")).quantize(Decimal("1")))',
      "        out.append({",
      '            "invoice_id": str(r.get("invoice_no", "")).strip(),',
      '            "billing_email": str(r.get("customer_email", "")).lower(),',
      '            "contact_name": names[i],',
      '            "amount_cents": c,',
      '            "issued_date": dates[i].isoformat() if dates[i] else None,',
      "        })",
      '    return {"rows": out, "flags": f_nm + f_amt + f_dt}',
    ],
    fieldCodeLines: {
      invoice_no: [12],
      customer_email: [13],
      billing_contact: [2, 5, 14],
      gross_amt_str: [3, 6, 10, 15],
      issued_date: [4, 7, 16],
    },
  },
  excel: {
    id: "excel",
    fileName: "07_excel_damaged.csv",
    status: "verified_with_flags",
    rawPayload: {
      customer_id: "42",
      full_name: "Priya Nair",
      phone: "9.15018E+11",
      signup_date: "05-Mar-24",
      mrr: "1,299.50",
    },
    outputRows: [
      { outputKey: "customer_id", sourceKey: "customer_id", value: '"000042"' },
      { outputKey: "full_name", sourceKey: "full_name", value: '"Priya Nair"' },
      {
        outputKey: "phone",
        sourceKey: "phone",
        value: "null",
        needsReview: true,
        reasonCode: "LOSSY_SCI_NOTATION",
      },
      { outputKey: "signup_date", sourceKey: "signup_date", value: '"2024-03-05"' },
      { outputKey: "mrr", sourceKey: "mrr", value: '"1299.50"' },
    ],
    profile: [
      {
        field_name: "customer_id",
        inferred_type: "string",
        format_hints: ["numeric_string"],
        masked: false,
      },
      {
        field_name: "full_name",
        inferred_type: "string",
        format_hints: ["free_text"],
        masked: true,
      },
      {
        field_name: "phone",
        inferred_type: "string",
        format_hints: ["lossy_sci_notation"],
        masked: true,
      },
      {
        field_name: "signup_date",
        inferred_type: "string",
        format_hints: ["date_token"],
        masked: true,
      },
      {
        field_name: "mrr",
        inferred_type: "string",
        format_hints: ["numeric_string"],
        masked: true,
      },
    ],
    codeLines: [
      "def transform(rows: list[dict], h) -> dict:",
      '    ids_raw = [r.get("customer_id") for r in rows]',
      '    names_raw = [r.get("full_name") for r in rows]',
      '    ph_raw = [r.get("phone") for r in rows]',
      '    dt_raw = [r.get("signup_date") for r in rows]',
      '    mrr_raw = [r.get("mrr") for r in rows]',
      '    ids, f_id = h.restore_id_padding(ids_raw, column="customer_id")',
      '    names, f_nm = h.normalize_text(names_raw, column="full_name")',
      '    phones, f_ph = h.normalize_phone(ph_raw, column="phone")',
      '    dates, f_dt = h.parse_dates(dt_raw, column="signup_date")',
      '    mrrs, f_mrr = h.parse_money(mrr_raw, quantize_2dp=True, column="mrr")',
      "    out = []",
      "    for i, r in enumerate(rows):",
      "        out.append({",
      '            "customer_id": ids[i],',
      '            "full_name": names[i],',
      '            "phone": phones[i],  # LOSSY_SCI_NOTATION on truncation',
      '            "signup_date": dates[i].isoformat() if dates[i] else None,',
      '            "mrr": str(mrrs[i]) if mrrs[i] is not None else None,',
      "        })",
      '    return {"rows": out, "flags": f_id + f_nm + f_ph + f_dt + f_mrr}',
    ],
    fieldCodeLines: {
      customer_id: [2, 7, 15],
      full_name: [3, 8, 16],
      phone: [4, 9, 17],
      signup_date: [5, 10, 18],
      mrr: [6, 11, 19],
    },
  },
};

export function LandingPage({
  onNavigate,
  onTryDemoInWorkbench,
}: LandingPageProps) {
  const facts = SYNCFORGE_FACTS;
  const [selectedSampleId, setSelectedSampleId] = useState<DemoSampleId>("netsuite");
  const [activeField, setActiveField] = useState<string | null>("gross_amt_str");
  const [copiedCode, setCopiedCode] = useState(false);

  const demo = HERO_DEMOS[selectedSampleId];
  const highlightedLines = new Set(
    activeField ? (demo.fieldCodeLines[activeField] ?? []) : []
  );

  const handleSelectSample = (nextId: DemoSampleId) => {
    setSelectedSampleId(nextId);
    setActiveField(nextId === "netsuite" ? "gross_amt_str" : "phone");
  };

  const handleCopyCode = async () => {
    try {
      await navigator.clipboard.writeText(demo.codeLines.join("\n"));
      setCopiedCode(true);
      window.setTimeout(() => setCopiedCode(false), 1800);
    } catch {
      // Clipboard API may be blocked outside secure contexts.
    }
  };

  const pipelineStages = [
    {
      num: "01",
      name: "Sanitize",
      marginNote: "app/security/sanitizer.py",
      detail:
        "Rejects bidi control chars, non-ASCII identifiers, and prototype-pollution or NoSQL injection keys before mapping or execution.",
    },
    {
      num: "02",
      name: "Map metadata",
      marginNote: "prompts.py + llm_gateway.py",
      detail:
        "Extracts nested JSON/CSV paths, type distributions, nullability, and regex pattern classes. Column headers go to Gemini; ValueCanaryIndex blocks prompts containing raw cell matches.",
    },
    {
      num: "03",
      name: "Synthesize stdlib Python",
      marginNote: `${facts.stdlib_module_count} modules + ${facts.sandbox_helper_count} helpers`,
      detail: `Generates the transform(rows, h) body using ${facts.sandbox_helper_count} column helpers and Decimal with ROUND_HALF_UP for money math.`,
    },
    {
      num: "04",
      name: "Verify in Docker",
      marginNote: `I1-I4, max ${facts.max_repair_attempts} attempts`,
      detail: `Checks AST safety and executes sample rows in an offline container (${facts.sandbox_memory_mb} MB, ${facts.sandbox_timeout_default_seconds}s deadline). Unparseable values are flagged instead of blanked.`,
    },
  ] as const;

  const dataBoundaryRows = [
    {
      item: `Original upload file (<=${facts.max_client_upload_mib} MiB)`,
      browser: "Parsed in memory",
      api: "Not uploaded as binary",
      gemini: "Not sent",
      docker: "Not mounted",
      proxy: "Hosting dependent",
    },
    {
      item: "Column headers and field descriptions",
      browser: "Editable locally",
      api: "Normalized; PII headers masked",
      gemini: "Sent inside XML tags",
      docker: "Used in code execution",
      proxy: "Passes TLS edge proxy",
    },
    {
      item: `Extracted sample rows (<=${facts.max_extracted_sample_rows} per upload)`,
      browser: "Extracted for run",
      api: "Request memory only; never cached in Redis; returned to caller",
      gemini: "Withheld and scanned by ValueCanaryIndex",
      docker: "Verified via stdin inside ephemeral --rm container",
      proxy: "Inside HTTPS/HTTP POST body",
    },
    {
      item: "Generated transform code and plan",
      browser: "Shown for export",
      api: `Cached without raw rows (${facts.cache_ttl_seconds}s TTL in Redis)`,
      gemini: "Returned by model",
      docker: "Executed as script",
      proxy: "Inside HTTP response",
    },
  ] as const;

  return (
    <div className="flex flex-col bg-[#F6F7F5] text-[#17191C]">
      {/* 1. HERO — The Live Redaction & Verification Working Paper */}
      <section className="border-b border-[rgba(23,25,28,0.14)] px-4 pb-12 pt-8 sm:px-6 lg:px-8 lg:pb-14 lg:pt-10">
        <div className="mx-auto max-w-[1360px]">
          <div className="flex flex-col gap-5 lg:flex-row lg:items-end lg:justify-between">
            <div className="max-w-[66ch]">
              <h1 className="text-[clamp(1.9rem,3vw,2.65rem)] font-medium leading-[1.12] tracking-[-0.025em] text-[#17191C]">
                Turn messy CSV and JSON exports into verified Python transforms.
              </h1>
              <p className="mt-3 max-w-[64ch] text-[15px] leading-relaxed text-[rgba(23,25,28,0.76)] sm:text-base">
                Column headers and structural hints go to Gemini to write deterministic{" "}
                <code className="rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-white px-1 py-0.5 text-[13px] text-[#17191C]">
                  transform(rows, h)
                </code>{" "}
                code. Sample cell values are withheld from prompts and checked inside a networkless Docker container.
              </p>
            </div>

            <div className="flex shrink-0 flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={onTryDemoInWorkbench}
                className="sf-btn rounded-[6px] bg-[#17191C] px-4 py-2.5 text-sm font-medium text-white hover:bg-black focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
              >
                Try a sample export
              </button>
              <a
                href={`mailto:${facts.pilot_email}?subject=SyncForge%20Pilot%20(${facts.pilot_export_count}%20exports)`}
                className="sf-btn rounded-[6px] border border-[rgba(23,25,28,0.22)] bg-white px-4 py-2.5 text-sm font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.42)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
              >
                Book a pilot
              </a>
            </div>
          </div>

          {/* Focal Point: Single Auditable Working-Paper Triptych */}
          <div className="mt-6 rounded-[2px] border border-[rgba(23,25,28,0.22)] bg-white">
            {/* Triptych Header Bar */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[rgba(23,25,28,0.14)] bg-[#F6F7F5]/65 px-4 py-2.5">
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs font-semibold text-[#17191C]">
                  Working paper 01: redaction and output trace
                </span>
                <SegmentedTabs
                  items={DEMO_TABS}
                  value={selectedSampleId}
                  onChange={handleSelectSample}
                  tone="light"
                  accent="slate"
                  ariaLabel="Sample customer export"
                />
              </div>

              <div className="flex items-center gap-2 text-xs">
                {activeField && (
                  <button
                    type="button"
                    onClick={() => setActiveField(null)}
                    className="sf-btn rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white px-2.5 py-1 text-xs font-medium text-[rgba(23,25,28,0.78)] hover:border-[rgba(23,25,28,0.4)]"
                  >
                    Show all lines
                  </button>
                )}
                <span
                  className={`rounded-[2px] border px-2 py-0.5 text-xs font-semibold ${
                    demo.status === "verified"
                      ? "border-[#166534] bg-[#F0FDF4] text-[#166534]"
                      : "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
                  }`}
                >
                  {demo.status === "verified" ? "Verified" : "Needs review"}
                </span>
              </div>
            </div>

            {/* Responsive Working Triptych:
                Left 7 cols (Input vs Redacted Prompt Scrubber) | Right 5 cols (Verified Output + Code Trace)
                Stacks cleanly at 390px and 768px; fits side-by-side at 1024px / 1280x720 / 1366x768 / 1440px */}
            <div className="grid grid-cols-1 divide-y divide-[rgba(23,25,28,0.14)] lg:grid-cols-12 lg:divide-x lg:divide-y-0">
              {/* Left Scrubber Pane (Messy input -> Redacted Gemini view) */}
              <div className="min-w-0 p-4 lg:col-span-7">
                <ZeroPiiScrubber
                  rawPayload={demo.rawPayload}
                  structuralProfile={demo.profile}
                  activeField={activeField}
                  onSelectField={setActiveField}
                />
              </div>

              {/* Right Verified Output + Synthesized Code Pane */}
              <div className="flex min-w-0 flex-col divide-y divide-[rgba(23,25,28,0.14)] lg:col-span-5">
                {/* Verified Output Sheet */}
                <div className="p-4">
                  <div className="mb-2.5 flex items-center justify-between text-xs">
                    <span className="font-semibold text-[#17191C]">
                      3. Sandbox output row
                    </span>
                    <span className="text-[rgba(23,25,28,0.62)]">
                      Click any field to trace code
                    </span>
                  </div>

                  <div className="divide-y divide-[rgba(23,25,28,0.1)] border border-[rgba(23,25,28,0.14)] rounded-[2px]">
                    {demo.outputRows.map((row) => {
                      const isMatch = activeField === row.sourceKey;
                      return (
                        <button
                          key={row.outputKey}
                          type="button"
                          onClick={() =>
                            setActiveField(isMatch ? null : row.sourceKey)
                          }
                          className={`flex w-full flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 text-left text-xs transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[#17191C] ${
                            isMatch
                              ? "bg-[#F0FDF4] text-[#17191C]"
                              : "bg-white hover:bg-[#F6F7F5]"
                          }`}
                        >
                          <span className="font-mono text-[12px] text-[rgba(23,25,28,0.75)]">
                            {row.outputKey}
                          </span>
                          <span className="flex items-center gap-2 font-mono text-[12px] tabular-nums">
                            {row.needsReview && row.reasonCode ? (
                              <>
                                <span className="rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] px-1.5 py-0.5 text-[11px] font-medium text-[#9A3412]">
                                  {row.reasonCode}
                                </span>
                                <span className="text-[#9A3412]">{row.value}</span>
                              </>
                            ) : (
                              <>
                                <Check
                                  className="h-3.5 w-3.5 text-[#166534]"
                                  aria-hidden="true"
                                />
                                <span className="text-[#17191C]">{row.value}</span>
                              </>
                            )}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Synthesized Python Working Sheet */}
                <div className="flex flex-1 flex-col bg-white">
                  <div className="flex items-center justify-between border-b border-[rgba(23,25,28,0.12)] bg-[#F6F7F5]/65 px-4 py-2">
                    <span className="font-mono text-xs text-[#17191C]">
                      connector.py
                    </span>
                    <button
                      type="button"
                      onClick={handleCopyCode}
                      className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white px-2.5 py-1 text-xs font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.4)] focus-visible:outline-2 focus-visible:outline-[#17191C]"
                    >
                      {copiedCode ? (
                        <Check className="h-3.5 w-3.5 text-[#166534]" />
                      ) : (
                        <Copy className="h-3.5 w-3.5 text-[rgba(23,25,28,0.7)]" />
                      )}
                      <span key={copiedCode ? "copied" : "copy"} className="sf-copy-swap">
                        {copiedCode ? "Copied" : "Copy code"}
                      </span>
                    </button>
                  </div>

                  <div className="max-h-56 overflow-x-auto overflow-y-auto py-2 font-mono text-[11.5px] leading-5 tabular-nums">
                    <pre className="m-0">
                      <code>
                        {demo.codeLines.map((line, idx) => {
                          const lineNumber = idx + 1;
                          const isHighlighted = highlightedLines.has(lineNumber);
                          return (
                            <div
                              key={lineNumber}
                              className={`flex px-3 ${
                                isHighlighted
                                  ? "border-l-2 border-[#166534] bg-[#F0FDF4]"
                                  : "border-l-2 border-transparent"
                              }`}
                            >
                              <span className="mr-3 w-5 shrink-0 select-none text-right text-[rgba(23,25,28,0.45)]">
                                {lineNumber}
                              </span>
                              <span className="whitespace-pre">
                                {renderPythonLineTokens(line, "light")}
                              </span>
                            </div>
                          );
                        })}
                      </code>
                    </pre>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 2. PIPELINE SECTION — Real 4-Stage Sequential Audit Ledger */}
      <section
        id="pipeline"
        className="border-b border-[rgba(23,25,28,0.14)] px-4 py-14 sm:px-6 lg:px-8"
      >
        <div className="mx-auto max-w-[1360px]">
          <div className="max-w-[64ch]">
            <h2 className="text-2xl font-medium tracking-[-0.02em] text-[#17191C] sm:text-3xl">
              Four stages from export to verified Python
            </h2>
            <p className="mt-2.5 text-[15px] leading-relaxed text-[rgba(23,25,28,0.75)]">
              Every generation request walks these four sequential backend gates before a transform is marked verified.
            </p>
          </div>

          <ol className="mt-8 grid grid-cols-1 divide-y divide-[rgba(23,25,28,0.14)] rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-white lg:grid-cols-4 lg:divide-x lg:divide-y-0">
            {pipelineStages.map((stage) => (
              <li key={stage.num} className="flex flex-col justify-between p-5">
                <div>
                  <div className="flex items-baseline justify-between gap-2 border-b border-[rgba(23,25,28,0.1)] pb-2.5">
                    <span className="text-sm font-semibold text-[#17191C] tabular-nums">
                      {stage.num} {stage.name}
                    </span>
                  </div>
                  <p className="mt-3 text-sm leading-relaxed text-[rgba(23,25,28,0.78)]">
                    {stage.detail}
                  </p>
                </div>
                <div className="mt-4 pt-2 font-mono text-[11.5px] text-[rgba(23,25,28,0.62)]">
                  {stage.marginNote}
                </div>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* 3. DATA BOUNDARY & RETENTION LEDGER */}
      <section
        id="data-boundary"
        className="border-b border-[rgba(23,25,28,0.14)] px-4 py-14 sm:px-6 lg:px-8"
      >
        <div className="mx-auto max-w-[1360px]">
          <div className="max-w-[66ch]">
            <h2 className="text-2xl font-medium tracking-[-0.02em] text-[#17191C] sm:text-3xl">
              Where export data actually goes
            </h2>
            <p className="mt-2.5 text-[15px] leading-relaxed text-[rgba(23,25,28,0.75)]">
              Local browser parsing avoids uploading raw file binaries. When you click{" "}
              <strong className="font-medium text-[#17191C]">Generate connector</strong>, extracted sample rows (up to {facts.max_extracted_sample_rows}) travel to our FastAPI server for isolated sandbox verification while Gemini receives structural metadata only.
            </p>
          </div>

          <div className="mt-8 overflow-x-auto rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-white">
            <table className="w-full min-w-[760px] border-collapse text-left text-xs leading-relaxed">
              <thead>
                <tr className="border-b border-[rgba(23,25,28,0.16)] bg-[#F6F7F5] text-[#17191C]">
                  <th className="px-4 py-3 font-semibold">Data item</th>
                  <th className="px-4 py-3 font-semibold">Browser</th>
                  <th className="px-4 py-3 font-semibold">SyncForge API</th>
                  <th className="px-4 py-3 font-semibold">Gemini LLM</th>
                  <th className="px-4 py-3 font-semibold">Docker Sandbox</th>
                  <th className="px-4 py-3 font-semibold">Edge / Cloudflare</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[rgba(23,25,28,0.12)] text-[rgba(23,25,28,0.82)]">
                {dataBoundaryRows.map((row) => (
                  <tr key={row.item}>
                    <td className="px-4 py-3 font-medium text-[#17191C]">{row.item}</td>
                    <td className="px-4 py-3">{row.browser}</td>
                    <td className="px-4 py-3">{row.api}</td>
                    <td className="px-4 py-3">{row.gemini}</td>
                    <td className="px-4 py-3">{row.docker}</td>
                    <td className="px-4 py-3 text-[rgba(23,25,28,0.68)]">{row.proxy}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <p className="mt-3 max-w-[72ch] text-xs leading-relaxed text-[rgba(23,25,28,0.66)]">
            Disclosure: SyncForge uses no relational database and blocks raw sample keys from{" "}
            <code className="font-mono text-[#17191C]">VerifiedCodeCache</code>. Cloudflare is not configured in this repository; if an operator fronts the API or frontend with Cloudflare proxy, request TLS termination and edge logging depend on hosting DNS settings. Verified test benchmarks: {facts.backend_test_count} backend tests; {facts.eval_results_accuracy_pct}% cell accuracy on the {facts.eval_file_count}-file deterministic suite ({facts.eval_baseline_accuracy_pct}% on the live canonical baseline, with 1 canary scanner hit noted during multi-seed stress runs).
          </p>
        </div>
      </section>

      {/* 4. ENGAGEMENT & PILOT SCOPE (No Fictional Pricing) */}
      <section
        id="pilot"
        className="border-b border-[rgba(23,25,28,0.14)] px-4 py-14 sm:px-6 lg:px-8"
      >
        <div className="mx-auto max-w-[1360px]">
          <div className="max-w-[64ch]">
            <h2 className="text-2xl font-medium tracking-[-0.02em] text-[#17191C] sm:text-3xl">
              Try a sample export or book a 3-export pilot
            </h2>
            <p className="mt-2.5 text-[15px] leading-relaxed text-[rgba(23,25,28,0.75)]">
              Self-serve billing and team accounts are not live yet. Evaluate the workbench interactively on non-sensitive exports or schedule a pilot run with engineering.
            </p>
          </div>

          <div className="mt-8 grid grid-cols-1 divide-y divide-[rgba(23,25,28,0.14)] rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-white md:grid-cols-2 md:divide-x md:divide-y-0">
            <div className="flex flex-col justify-between p-6">
              <div>
                <h3 className="text-base font-semibold text-[#17191C]">
                  Interactive sample workbench
                </h3>
                <p className="mt-2 max-w-[54ch] text-sm leading-relaxed text-[rgba(23,25,28,0.76)]">
                  Test bundled sample payloads or parse a local file under {facts.max_client_upload_mib} MiB in the browser. Rate-limited to {facts.free_daily_runs_per_ip} runs per IP each UTC day.
                </p>
              </div>
              <div className="mt-6">
                <button
                  type="button"
                  onClick={() => onNavigate("/workbench")}
                  className="sf-btn rounded-[6px] bg-[#17191C] px-4 py-2 text-sm font-medium text-white hover:bg-black focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
                >
                  Try a sample export
                </button>
              </div>
            </div>

            <div className="flex flex-col justify-between p-6">
              <div>
                <h3 className="text-base font-semibold text-[#17191C]">
                  Engineering pilot
                </h3>
                <p className="mt-2 max-w-[54ch] text-sm leading-relaxed text-[rgba(23,25,28,0.76)]">
                  We run SyncForge on {facts.pilot_export_count} of your real exports and deliver verified Python connectors and a verification report detailing any flagged ambiguities.
                </p>
              </div>
              <div className="mt-6">
                <a
                  href={`mailto:${facts.pilot_email}?subject=SyncForge%20Pilot%20(${facts.pilot_export_count}%20real%20exports)`}
                  className="sf-btn inline-block rounded-[6px] border border-[rgba(23,25,28,0.22)] bg-white px-4 py-2 text-sm font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.42)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
                >
                  Book a pilot
                </a>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 5. ARCHIVAL FOOTER */}
      <footer className="px-4 py-10 text-sm text-[rgba(23,25,28,0.72)] sm:px-6 lg:px-8">
        <div className="mx-auto flex max-w-[1360px] flex-col items-start justify-between gap-6 sm:flex-row sm:items-center">
          <div>
            <div className="font-semibold text-[#17191C]">
              SyncForge — Verified transforms from messy CSV and JSON exports
            </div>
            <p className="mt-1 text-xs text-[rgba(23,25,28,0.62)]">
              Demo service without customer accounts or billing enabled.
            </p>
          </div>

          <nav aria-label="Footer" className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs font-medium">
            <a
              href="/privacy"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/privacy");
              }}
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              Privacy
            </a>
            <a
              href="/terms"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/terms");
              }}
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              Terms
            </a>
            <a
              href="/security"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/security");
              }}
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              Security
            </a>
            <a
              href="/data-retention"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/data-retention");
              }}
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              Data retention
            </a>
            <a
              href={facts.github_url}
              target="_blank"
              rel="noopener noreferrer"
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              GitHub
            </a>
            <a
              href={`mailto:${facts.pilot_email}`}
              className="hover:text-[#17191C] hover:underline underline-offset-4"
            >
              Contact
            </a>
          </nav>
        </div>
      </footer>
    </div>
  );
}
