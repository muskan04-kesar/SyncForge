import { AlertOctagon, Check, FlaskConical, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { SyncForgeApiError, runTestSandbox } from "../lib/api";
import { SYNCFORGE_FACTS } from "../lib/facts";
import type {
  ConnectorGenerateResponse,
  HealthResponse,
  SandboxTestResponse,
} from "../types/syncforge";
import { SegmentedTabs, type SegmentedTabItem } from "./ui/SegmentedTabs";

interface SandboxDiffPanelProps {
  sampleRows: Record<string, unknown>[];
  result: ConnectorGenerateResponse | null;
  apiError: SyncForgeApiError | null;
  isRunning: boolean;
  testSandboxEnabled?: boolean;
  viewMode: DiffViewMode;
  onChangeViewMode: (mode: DiffViewMode) => void;
  health: HealthResponse | null;
  healthLoading: boolean;
  healthError: string | null;
  onRefreshHealth: () => void;
}

export type DiffViewMode = "json" | "fields" | "playground";

const DIFF_VIEW_TABS: readonly SegmentedTabItem<DiffViewMode>[] = [
  { id: "json", label: "Split JSON" },
  { id: "fields", label: "Field table" },
  {
    id: "playground",
    label: "Test custom row",
    icon: <FlaskConical className="h-3 w-3" />,
  },
];

function formatActionableApiError(err: SyncForgeApiError): {
  title: string;
  whatHappened: string;
  whatToDo: string;
} {
  if (err.errorType === "SanitizationError") {
    return {
      title: "Blocked unsafe input identifier or value",
      whatHappened: err.message,
      whatToDo:
        "Rename any field using reserved or forbidden characters (for example '__proto__', '.', or control bytes), then click Generate connector again.",
    };
  }
  if (err.status === 429 || err.errorType === "RateLimitExceeded") {
    const wait = err.retryAfterSeconds ? `${err.retryAfterSeconds} seconds` : "1 minute";
    return {
      title: "Rate limit exceeded",
      whatHappened: err.message,
      whatToDo: `Wait ${wait} before triggering another synthesis request.`,
    };
  }
  if (err.status === 503 || err.errorType === "SandboxUnavailableError") {
    return {
      title: "Sandbox or dependency unavailable",
      whatHappened: err.message,
      whatToDo:
        "Ensure Docker and Redis (or the sandbox-runner service) are running, refresh API status, and retry.",
    };
  }
  if (err.status === 0 || err.errorType === "NetworkError") {
    return {
      title: "Cannot reach SyncForge API",
      whatHappened: err.message,
      whatToDo:
        "Verify the FastAPI server is running at the configured API base URL and retry.",
    };
  }
  return {
    title: `Synthesis request failed (${err.errorType})`,
    whatHappened: err.message,
    whatToDo: "Review your schema definitions or sample JSON formatting and retry.",
  };
}

export function SandboxDiffPanel({
  sampleRows,
  result,
  apiError,
  isRunning,
  testSandboxEnabled = false,
  viewMode,
  onChangeViewMode,
  health,
  healthLoading,
  healthError,
  onRefreshHealth,
}: SandboxDiffPanelProps) {
  const facts = SYNCFORGE_FACTS;
  const [selectedRowIdx, setSelectedRowIdx] = useState(0);
  const [customPayloadText, setCustomPayloadText] = useState("");
  const [playgroundResult, setPlaygroundResult] = useState<SandboxTestResponse | null>(
    null
  );
  const [playgroundError, setPlaygroundError] = useState<string | null>(null);
  const [playgroundRunning, setPlaygroundRunning] = useState(false);

  const visibleTabs = testSandboxEnabled
    ? DIFF_VIEW_TABS
    : DIFF_VIEW_TABS.filter((tab) => tab.id !== "playground");

  const safeIdx =
    sampleRows.length === 0 ? 0 : Math.min(selectedRowIdx, sampleRows.length - 1);
  const inputRow = sampleRows[safeIdx] ?? null;
  const outputRow = result?.sample_outputs?.[safeIdx] ?? null;
  const totalDurationMs =
    result?.attempt_history.reduce((acc, item) => acc + (item.duration_ms ?? 0), 0) ?? 0;

  useEffect(() => {
    if (!testSandboxEnabled && viewMode === "playground") {
      onChangeViewMode("json");
    }
  }, [testSandboxEnabled, viewMode, onChangeViewMode]);

  useEffect(() => {
    if (inputRow) {
      setCustomPayloadText(JSON.stringify(inputRow, null, 2));
      setPlaygroundResult(null);
      setPlaygroundError(null);
    }
  }, [safeIdx, result?.generated_code, result?.connector_token]);

  const handleRunPlayground = async () => {
    if (!result?.generated_code || !result?.connector_token) {
      setPlaygroundError(
        "Generate a verified connector first to obtain a signed connector token."
      );
      return;
    }
    let parsedPayload: Record<string, unknown>;
    try {
      const candidate: unknown = JSON.parse(customPayloadText);
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
        setPlaygroundError("Custom row must be a JSON object.");
        return;
      }
      parsedPayload = candidate as Record<string, unknown>;
    } catch (err) {
      setPlaygroundError(
        `Invalid JSON: ${err instanceof Error ? err.message : "Parse error"}`
      );
      return;
    }

    setPlaygroundRunning(true);
    setPlaygroundError(null);
    try {
      const ep = result.entrypoint || "transform";
      const isBatchSig = new RegExp(`def\\s+${ep}\\s*\\(\\s*rows\\b`).test(
        result.generated_code
      );
      const resp = await runTestSandbox(
        isBatchSig
          ? {
              code: result.generated_code,
              connector_token: result.connector_token,
              rows: [parsedPayload],
              entrypoint: ep,
            }
          : {
              code: result.generated_code,
              connector_token: result.connector_token,
              payload: parsedPayload,
              entrypoint: ep,
            }
      );
      setPlaygroundResult(resp);
    } catch (err) {
      setPlaygroundResult(null);
      if (err instanceof SyncForgeApiError) {
        setPlaygroundError(`Blocked (${err.errorType}): ${err.message}`);
      } else {
        setPlaygroundError(
          err instanceof Error ? err.message : "Sandbox execution failed."
        );
      }
    } finally {
      setPlaygroundRunning(false);
    }
  };

  // Pre-run / initial empty state: calm Working Sheet brief (no empty 4 tabs, no idle stepper, no upgrade CTA)
  if (!isRunning && !result && !apiError) {
    const isOnline = health?.status === "ok" && !healthError;
    const dockerReady = Boolean(health?.docker_available);
    return (
      <section className="flex min-w-0 flex-col justify-between gap-5 rounded-[2px] border border-[rgba(23,25,28,0.18)] bg-white p-5">
        <div>
          <h2 className="font-sans text-base font-semibold text-[#17191C]">
            Ready to generate and verify
          </h2>
          <p className="mt-1.5 max-w-[60ch] text-sm leading-relaxed text-[rgba(23,25,28,0.75)]">
            Review or upload a non-sensitive sample export on the left, then click{" "}
            <strong className="font-medium text-[#17191C]">Generate connector</strong>. Results, field mappings, and{" "}
            <code className="font-mono text-xs">connector.py</code> appear here after verification completes.
          </p>

          <dl className="mt-5 grid grid-cols-1 divide-y divide-[rgba(23,25,28,0.12)] border-y border-[rgba(23,25,28,0.14)] text-xs sm:grid-cols-2 sm:divide-x sm:divide-y-0">
            <div className="py-3 sm:pr-4">
              <dt className="font-medium text-[#17191C]">Sent to Gemini</dt>
              <dd className="mt-1 text-[rgba(23,25,28,0.72)]">
                Column headers, field descriptions, inferred paths, type counts, and regex format classes.
              </dd>
            </div>
            <div className="py-3 sm:pl-4">
              <dt className="font-medium text-[#17191C]">Held for Docker sandbox</dt>
              <dd className="mt-1 text-[rgba(23,25,28,0.72)]">
                Up to {sampleRows.length} sample row(s) executed in a {facts.sandbox_memory_mb} MB offline container ({facts.sandbox_timeout_default_seconds}s deadline).
              </dd>
            </div>
          </dl>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[rgba(23,25,28,0.12)] pt-3 text-xs text-[rgba(23,25,28,0.68)]">
          <span>
            {healthLoading
              ? "Checking backend readiness..."
              : isOnline && dockerReady
                ? "API connected and Docker sandbox ready"
                : isOnline
                  ? "API connected, but Docker sandbox appears offline"
                  : "API unreachable — check your local server before running"}
          </span>
          <button
            type="button"
            onClick={onRefreshHealth}
            className="sf-btn font-medium text-[#17191C] underline decoration-[rgba(23,25,28,0.3)] underline-offset-4 hover:decoration-[#17191C]"
          >
            Re-check status
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="flex min-w-0 flex-col gap-4 rounded-[2px] border border-[rgba(23,25,28,0.18)] bg-white p-4 sm:p-5">
      {/* Run Status Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[rgba(23,25,28,0.12)] pb-3">
        <div>
          <h2 className="font-sans text-sm font-semibold text-[#17191C]">
            Sandbox verification output
          </h2>
          <p className="text-xs text-[rgba(23,25,28,0.68)]">
            {isRunning
              ? "Sanitizing inputs, synthesizing Python, and executing inside Docker..."
              : "Side-by-side input row versus verified container output"}
          </p>
        </div>

        {isRunning ? (
          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#17191C]">
            <Loader2 className="sf-spin-fast h-3.5 w-3.5" aria-hidden="true" />
            <span>Verifying</span>
          </span>
        ) : (
          result && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span
                className={`rounded-[2px] border px-2 py-0.5 font-semibold ${
                  result.status === "verified"
                    ? "border-[#166534] bg-[#F0FDF4] text-[#166534]"
                    : "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
                }`}
              >
                {result.status === "verified"
                  ? "Verified"
                  : result.status === "verified_with_flags"
                    ? "Needs review"
                    : "Failed"}
              </span>
              <span className="font-mono text-[rgba(23,25,28,0.72)] tabular-nums">
                {result.attempts}/{facts.max_repair_attempts} tries
              </span>
              {totalDurationMs > 0 && (
                <span className="font-mono text-[rgba(23,25,28,0.68)] tabular-nums">
                  {totalDurationMs.toFixed(0)} ms
                </span>
              )}
            </div>
          )
        )}
      </div>

      {/* HTTP 402 Quota Banner (No Upgrade CTA — Honest Reset / Book Pilot Notice) */}
      {apiError &&
        (apiError.status === 402 || apiError.errorType === "FreeTierLimitExceeded" ? (
          <div className="sf-enter-subtle flex flex-wrap items-center justify-between gap-4 rounded-[2px] border border-[#9A3412] border-l-4 bg-[#FFFBEB] p-4 text-xs">
            <div className="min-w-0 flex-1">
              <div className="font-semibold text-[#9A3412]">
                Daily evaluation limit reached ({apiError.detail?.daily_limit ?? facts.free_daily_runs_per_ip}/
                {apiError.detail?.daily_limit ?? facts.free_daily_runs_per_ip} runs used today)
              </div>
              <p className="mt-1 leading-relaxed text-[#17191C]">
                Wait until 00:00 UTC for automatic reset on this IP, or book a {facts.pilot_export_count}-export pilot for dedicated sandbox capacity.
              </p>
            </div>
            <a
              href={`mailto:${facts.pilot_email}?subject=SyncForge%20Pilot%20Request`}
              className="sf-btn shrink-0 rounded-[6px] bg-[#17191C] px-3.5 py-2 text-xs font-medium text-white hover:bg-black"
            >
              Book a pilot
            </a>
          </div>
        ) : (
          (() => {
            const actionable = formatActionableApiError(apiError);
            return (
              <div className="sf-enter-subtle rounded-[2px] border border-[#9A3412] border-l-4 bg-[#FFFBEB] p-4 text-xs text-[#17191C]">
                <div className="flex items-center gap-2 font-semibold text-[#9A3412]">
                  <AlertOctagon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>{actionable.title}</span>
                </div>
                <p className="mt-1.5 font-mono text-[11px] text-[#17191C]">
                  {actionable.whatHappened}
                </p>
                <p className="mt-1.5 text-[rgba(23,25,28,0.82)]">
                  Next step: {actionable.whatToDo}
                </p>
              </div>
            );
          })()
        ))}

      {/* Attempt Log */}
      {result && result.attempt_history.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {result.attempt_history.map((item) => (
            <div
              key={item.attempt}
              className={`rounded-[2px] border px-2 py-1 font-mono text-[11px] tabular-nums ${
                item.passed
                  ? "border-[#166534] bg-[#F0FDF4] text-[#166534]"
                  : "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
              }`}
            >
              Attempt {item.attempt}: {item.stage}
              {item.duration_ms !== null ? ` (${item.duration_ms.toFixed(0)}ms)` : ""}
            </div>
          ))}
        </div>
      )}

      {/* Row Flag Summary Table for Needs Review */}
      {result?.flags && result.flags.length > 0 && (
        <div className="rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] p-3 text-xs">
          <div className="font-semibold text-[#9A3412]">
            Flagged cells preserved for human review ({result.flags.length})
          </div>
          <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-[#17191C]">
            {result.flags.slice(0, 6).map((f, idx) => (
              <li key={idx}>
                row {f.row_index + 1}, {f.column}: {f.reason_code}
              </li>
            ))}
          </ul>
        </div>
      )}

      {result?.error && (
        <div className="rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] p-3 font-mono text-xs text-[#9A3412]">
          {result.error}
        </div>
      )}

      {/* Row Selector + Diff View Mode */}
      {(result || isRunning) && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {sampleRows.map((_, idx) => (
                <button
                  key={idx}
                  type="button"
                  onClick={() => setSelectedRowIdx(idx)}
                  className={`sf-btn rounded-[6px] border px-2.5 py-1 font-mono text-xs ${
                    safeIdx === idx
                      ? "border-[#17191C] bg-[#17191C] text-white"
                      : "border-[rgba(23,25,28,0.2)] bg-[#F6F7F5] text-[#17191C] hover:bg-white"
                  }`}
                >
                  Row {idx + 1}
                </button>
              ))}
            </div>

            <SegmentedTabs
              items={visibleTabs}
              value={viewMode}
              onChange={onChangeViewMode}
              tone="light"
              accent="slate"
              ariaLabel="Diff display format"
            />
          </div>

          {viewMode === "json" && (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <div className="flex min-w-0 flex-col rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-[#F6F7F5]">
                <div className="flex items-center justify-between border-b border-[rgba(23,25,28,0.14)] px-3 py-2 text-xs font-medium text-[#17191C]">
                  <span>Input row #{safeIdx + 1}</span>
                  <span className="font-mono text-[11px] text-[rgba(23,25,28,0.6)]">
                    untrusted
                  </span>
                </div>
                <pre className="max-h-64 overflow-auto p-3 font-mono text-xs leading-relaxed text-[#17191C]">
                  {inputRow ? JSON.stringify(inputRow, null, 2) : "// Fix JSON to preview"}
                </pre>
              </div>

              <div className="flex min-w-0 flex-col rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-[#F6F7F5]">
                <div className="flex items-center justify-between border-b border-[rgba(23,25,28,0.14)] px-3 py-2 text-xs font-medium text-[#17191C]">
                  <span>Verified output #{safeIdx + 1}</span>
                  {outputRow && (
                    <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#166534]">
                      <Check className="h-3 w-3" aria-hidden="true" />
                      <span>I1-I4 checked</span>
                    </span>
                  )}
                </div>
                <pre className="max-h-64 overflow-auto p-3 font-mono text-xs leading-relaxed text-[#17191C]">
                  {isRunning
                    ? "// Executing inside Docker..."
                    : outputRow
                      ? JSON.stringify(outputRow, null, 2)
                      : "// Awaiting run result"}
                </pre>
              </div>
            </div>
          )}

          {viewMode === "fields" && outputRow && (
            <div className="w-full overflow-x-auto rounded-[2px] border border-[rgba(23,25,28,0.14)]">
              <table className="w-full min-w-[420px] border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-[rgba(23,25,28,0.14)] bg-[#F6F7F5] text-[#17191C]">
                    <th className="px-3.5 py-2 font-semibold">Output field</th>
                    <th className="px-3.5 py-2 font-semibold">Type</th>
                    <th className="px-3.5 py-2 font-semibold">Value</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[rgba(23,25,28,0.1)]">
                  {Object.entries(outputRow).map(([key, val]) => {
                    const typeLabel = Array.isArray(val)
                      ? "array"
                      : val === null
                        ? "null"
                        : typeof val === "number"
                          ? Number.isInteger(val)
                            ? "integer"
                            : "number"
                          : typeof val;
                    return (
                      <tr key={key}>
                        <td className="px-3.5 py-2 font-mono font-medium text-[#17191C]">
                          {key}
                        </td>
                        <td className="px-3.5 py-2 font-mono text-[11px] text-[rgba(23,25,28,0.65)]">
                          {typeLabel}
                        </td>
                        <td className="px-3.5 py-2 font-mono text-[#17191C]">
                          {JSON.stringify(val)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {testSandboxEnabled && viewMode === "playground" && (
            <div className="flex flex-col gap-3 rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-[#F6F7F5] p-3.5">
              {!result?.connector_token ? (
                <p className="py-4 text-center text-xs text-[rgba(23,25,28,0.68)]">
                  Generate a verified connector to mint a signed token before testing custom payloads.
                </p>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-medium text-[#17191C]">
                      Run custom JSON row against <code className="font-mono">/test-sandbox</code>
                    </span>
                    <button
                      type="button"
                      disabled={playgroundRunning}
                      onClick={() => void handleRunPlayground()}
                      className="sf-btn rounded-[6px] bg-[#17191C] px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
                    >
                      {playgroundRunning ? "Running Docker..." : "Run custom payload"}
                    </button>
                  </div>
                  <textarea
                    value={customPayloadText}
                    onChange={(e) => setCustomPayloadText(e.target.value)}
                    rows={6}
                    spellCheck={false}
                    className="w-full rounded-[2px] border border-[rgba(23,25,28,0.2)] bg-white p-2.5 font-mono text-xs text-[#17191C] focus:border-[#17191C] focus:outline-none"
                  />
                  {playgroundError && (
                    <div className="rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] p-2.5 text-xs text-[#9A3412]">
                      {playgroundError}
                    </div>
                  )}
                  {playgroundResult && (
                    <div className="rounded-[2px] border border-[#166534] bg-[#F0FDF4] p-2.5 font-mono text-xs text-[#17191C]">
                      <div className="font-sans font-semibold text-[#166534]">
                        Container output ({playgroundResult.execution.duration_ms.toFixed(0)} ms)
                      </div>
                      <pre className="mt-1 overflow-x-auto">
                        {JSON.stringify(playgroundResult.execution.output, null, 2)}
                      </pre>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
