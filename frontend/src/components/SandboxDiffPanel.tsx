import {
  AlertOctagon,
  ArrowRight,
  CheckCircle2,
  Clock,
  Cpu,
  ExternalLink,
  FlaskConical,
  Loader2,
  Play,
  ShieldAlert,
  Sparkles,
  Zap,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  SyncForgeApiError,
  runTestSandbox,
  sanitizeSafeExternalUrl,
} from "../lib/api";
import type {
  ConnectorGenerateResponse,
  SandboxTestResponse,
} from "../types/syncforge";
import { SegmentedTabs, type SegmentedTabItem } from "./ui/SegmentedTabs";

interface SandboxDiffPanelProps {
  sampleRows: Record<string, unknown>[];
  result: ConnectorGenerateResponse | null;
  apiError: SyncForgeApiError | null;
  isRunning: boolean;
  isPresetPreview?: boolean;
  testSandboxEnabled?: boolean;
}

type DiffViewMode = "json" | "fields" | "playground";

const DIFF_VIEW_TABS: readonly SegmentedTabItem<DiffViewMode>[] = [
  { id: "json", label: "Split JSON" },
  { id: "fields", label: "Field Table" },
  {
    id: "playground",
    label: "Live Playground",
    icon: <FlaskConical className="h-3 w-3" />,
  },
];

export function SandboxDiffPanel({
  sampleRows,
  result,
  apiError,
  isRunning,
  isPresetPreview = false,
  testSandboxEnabled = false,
}: SandboxDiffPanelProps) {
  const [selectedRowIdx, setSelectedRowIdx] = useState(0);
  const [viewMode, setViewMode] = useState<DiffViewMode>("json");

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
      setViewMode("json");
    }
  }, [testSandboxEnabled, viewMode]);

  useEffect(() => {
    if (inputRow) {
      setCustomPayloadText(JSON.stringify(inputRow, null, 2));
      setPlaygroundResult(null);
      setPlaygroundError(null);
    }
  }, [safeIdx, result?.generated_code, result?.connector_token]);

  const hasSignedToken = Boolean(
    testSandboxEnabled && result?.generated_code && result?.connector_token && !isPresetPreview
  );

  const handleRunPlayground = async () => {
    if (!result?.generated_code || !result?.connector_token) {
      setPlaygroundError(
        "Synthesize & Verify Connector first to obtain a signed connector_token."
      );
      return;
    }
    let parsedPayload: Record<string, unknown>;
    try {
      const candidate: unknown = JSON.parse(customPayloadText);
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
        setPlaygroundError("Custom payload must be a JSON object.");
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
        setPlaygroundError(`HTTP ${err.status} · ${err.errorType}: ${err.message}`);
      } else {
        setPlaygroundError(
          err instanceof Error ? err.message : "Sandbox execution failed."
        );
      }
    } finally {
      setPlaygroundRunning(false);
    }
  };

  const stages = [
    { id: "sanitize", label: "1. Sanitize" },
    { id: "map", label: "2. Zero-PII Map" },
    { id: "synth", label: "3. Code Synth" },
    { id: "docker", label: "4. Docker Verify" },
  ] as const;

  const getStageState = (idx: number): "idle" | "running" | "done" | "warn" | "error" => {
    if (isRunning) {
      return idx <= 1 ? "done" : idx === 2 ? "running" : "idle";
    }
    if (apiError) {
      if (apiError.errorType === "SanitizationError") {
        return idx === 0 ? "error" : "idle";
      }
      if (apiError.errorType === "SandboxUnavailableError") {
        return idx < 3 ? "done" : "error";
      }
      if (apiError.status === 402 || apiError.errorType === "FreeTierLimitExceeded") {
        return "idle";
      }
      return idx === 0 ? "done" : idx === 1 ? "error" : "idle";
    }
    if (!result) return "idle";
    if (result.status === "verified" || result.status === "verified_with_flags") {
      if (result.attempts > 1 && idx === 3) return "warn";
      return "done";
    }
    return idx < 3 ? "done" : "error";
  };

  return (
    <section className="flex flex-col gap-3.5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">
            Sandbox Verification &amp; Live Diff
          </h2>
          <p className="text-xs text-slate-500">
            Side-by-side input vs. verified Docker container output
          </p>
        </div>

        {result && (
          <div className="flex flex-wrap items-center gap-1.5">
            {isPresetPreview && (
              <span className="inline-flex items-center rounded-full border border-slate-200 bg-slate-100 px-2.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wide text-slate-600">
                Preset Preview
              </span>
            )}

            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${
                result.status === "verified"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                  : result.status === "verified_with_flags"
                    ? "border-amber-200 bg-amber-50 text-amber-700"
                    : "border-rose-200 bg-rose-50 text-rose-700"
              }`}
            >
              {result.status === "verified" || result.status === "verified_with_flags" ? (
                <CheckCircle2 className="h-3.5 w-3.5" />
              ) : (
                <AlertOctagon className="h-3.5 w-3.5" />
              )}
              {result.status === "verified"
                ? "Verified"
                : result.status === "verified_with_flags"
                  ? "Verified (Flags)"
                  : "Failed"}
            </span>

            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 font-mono text-[11px] tabular-nums text-slate-700">
              <Cpu className="h-3 w-3 text-slate-500" />
              {result.attempts}/3
            </span>

            {totalDurationMs > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 font-mono text-[11px] tabular-nums text-slate-700">
                <Clock className="h-3 w-3 text-emerald-600" />
                {totalDurationMs.toFixed(0)} ms
              </span>
            )}
          </div>
        )}
      </div>

      {/* Interactive 4-Stage Pipeline Stepper */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {stages.map((stage, idx) => {
          const st = getStageState(idx);
          return (
            <div
              key={stage.id}
              className={`flex items-center justify-between rounded-xl border px-3 py-2 text-[11px] font-medium transition-colors duration-150 ${
                st === "done"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                  : st === "warn"
                    ? "border-amber-200 bg-amber-50 text-amber-800"
                    : st === "running"
                      ? "border-sky-300 bg-sky-50 text-sky-800"
                      : st === "error"
                        ? "border-rose-200 bg-rose-50 text-rose-800"
                        : "border-slate-200 bg-slate-50 text-slate-500"
              }`}
            >
              <span>{stage.label}</span>
              {st === "running" && <Loader2 className="sf-spin-fast h-3.5 w-3.5" />}
              {st === "done" && <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />}
              {st === "warn" && <Sparkles className="h-3.5 w-3.5 text-amber-600" />}
              {st === "error" && <AlertOctagon className="h-3.5 w-3.5 text-rose-600" />}
            </div>
          );
        })}
      </div>

      {/* API Error / HTTP 402 Daily Free-Tier Upgrade Banner */}
      {apiError &&
        (apiError.status === 402 || apiError.errorType === "FreeTierLimitExceeded" ? (
          <div className="sf-enter-subtle flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 via-teal-50/60 to-white p-4 text-xs">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 font-semibold text-slate-900">
                <Zap className="h-4 w-4 shrink-0 text-emerald-600" />
                <span>
                  Daily Free-Tier Limit Reached ({apiError.detail?.daily_limit ?? 5} /
                  day)
                </span>
              </div>
              <p className="mt-1 text-[11px] text-slate-600">{apiError.message}</p>
            </div>
            <a
              href={sanitizeSafeExternalUrl(apiError.detail?.upgrade_url)}
              target="_blank"
              rel="noopener noreferrer"
              className="sf-btn inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-slate-950 shadow-sm hover:bg-emerald-400"
            >
              <span>Upgrade to Pro ($90/mo)</span>
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>
        ) : (
          <div className="sf-enter-subtle rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900">
            <div className="flex items-center gap-2 font-semibold text-rose-800">
              <ShieldAlert className="h-4 w-4 shrink-0" />
              <span>
                HTTP {apiError.status} &middot; {apiError.errorType}
                {apiError.retryAfterSeconds
                  ? ` (Retry after ${apiError.retryAfterSeconds}s)`
                  : ""}
              </span>
            </div>
            <p className="mt-1 font-mono text-[11px] text-rose-700">
              {apiError.message}
            </p>
          </div>
        ))}

      {/* Attempt Timeline */}
      {result && result.attempt_history.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {result.attempt_history.map((item) => (
            <div
              key={item.attempt}
              title={item.error_summary ?? "Passed all security & contract checks"}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 font-mono text-[11px] ${
                item.passed
                  ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                  : "border-amber-200 bg-amber-50 text-amber-800"
              }`}
            >
              <span>Attempt {item.attempt}</span>
              <span className="text-slate-400">&middot;</span>
              <span className="font-semibold">{item.stage}</span>
              {item.duration_ms !== null && (
                <span className="tabular-nums text-slate-500">
                  ({item.duration_ms.toFixed(0)}ms)
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      {result?.error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 font-mono text-xs text-rose-800">
          {result.error}
        </div>
      )}

      {/* Row Selector + View Mode Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {sampleRows.map((_, idx) => (
            <button
              key={idx}
              type="button"
              onClick={() => setSelectedRowIdx(idx)}
              className={`sf-btn rounded-lg border px-2.5 py-1 font-mono text-[11px] font-medium ${
                safeIdx === idx
                  ? "border-slate-900 bg-slate-900 text-white"
                  : "border-slate-200 bg-slate-50 text-slate-600 hover:bg-slate-100 hover:text-slate-900"
              }`}
            >
              Row {idx + 1}
            </button>
          ))}
        </div>

        <SegmentedTabs
          items={visibleTabs}
          value={viewMode}
          onChange={setViewMode}
          tone="light"
          accent={viewMode === "playground" ? "emerald" : "slate"}
          ariaLabel="Sandbox diff view mode"
        />
      </div>

      {/* View Mode 1: Side-by-Side JSON Diff (Dark High-Contrast Terminals) */}
      {viewMode === "json" && (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div className="flex flex-col rounded-xl border border-slate-800 bg-[#090d16]">
            <div className="flex items-center justify-between border-b border-slate-800 px-3.5 py-2 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              <span>Untrusted Input #{safeIdx + 1}</span>
              <span className="font-mono text-slate-500">local only</span>
            </div>
            <pre className="max-h-64 overflow-auto p-3.5 font-mono text-xs leading-relaxed text-slate-200">
              {inputRow
                ? JSON.stringify(inputRow, null, 2)
                : "// Fix JSON syntax to preview row"}
            </pre>
          </div>

          <div className="flex flex-col rounded-xl border border-slate-800 bg-[#090d16]">
            <div className="flex items-center justify-between border-b border-slate-800 px-3.5 py-2 text-[10px] font-semibold uppercase tracking-wider text-emerald-400">
              <span>Verified Docker Output #{safeIdx + 1}</span>
              {outputRow && <span className="font-mono text-emerald-500">JSON valid</span>}
            </div>
            <pre
              className={`max-h-64 overflow-auto p-3.5 font-mono text-xs leading-relaxed ${
                outputRow
                  ? "text-emerald-300"
                  : "whitespace-pre-wrap break-words text-slate-500"
              }`}
            >
              {isRunning
                ? "// Executing inside ephemeral Docker container..."
                : outputRow
                  ? JSON.stringify(outputRow, null, 2)
                  : "// Click 'Synthesize & Verify Connector' to run"}
            </pre>
          </div>
        </div>
      )}

      {/* View Mode 2: Field-by-Field Output Inspector */}
      {viewMode === "fields" && (
        <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
          {!outputRow ? (
            <div className="p-6 text-center text-xs text-slate-500">
              Run connector synthesis to inspect field-level output values and JSON types.
            </div>
          ) : (
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-50 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="px-3.5 py-2.5">Output Field</th>
                  <th className="px-3.5 py-2.5">JSON Type</th>
                  <th className="px-3.5 py-2.5">Verified Value</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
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
                    <tr key={key} className="hover:bg-slate-50/80">
                      <td className="px-3.5 py-2 font-mono font-semibold text-emerald-700">
                        {key}
                      </td>
                      <td className="px-3.5 py-2 font-mono text-[11px] text-slate-500">
                        <span className="inline-flex items-center rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">
                          {typeLabel}
                        </span>
                      </td>
                      <td className="px-3.5 py-2 font-mono text-slate-800">
                        {JSON.stringify(val)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* View Mode 3: Interactive Live Sandbox Playground (POST /test-sandbox) */}
      {testSandboxEnabled && viewMode === "playground" && (
        <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-[#090d16] p-4 text-slate-100">
          {!hasSignedToken ? (
            <div className="py-5 text-center text-xs text-slate-400">
              {isPresetPreview || !result?.generated_code ? (
                <>
                  First click{" "}
                  <strong className="text-slate-200">Synthesize &amp; Verify Connector</strong>{" "}
                  to generate a verified transformer and mint a signed HMAC{" "}
                  <code className="text-emerald-400">connector_token</code> for custom payload testing.
                </>
              ) : (
                <>
                  No signed <code className="text-emerald-400">connector_token</code> is attached to
                  this response. Re-run{" "}
                  <strong className="text-slate-200">Synthesize &amp; Verify Connector</strong>{" "}
                  after configuring <code className="text-slate-200">CONNECTOR_TOKEN_SECRET</code> on the backend.
                </>
              )}
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-slate-300">
                  Test Custom Payload in{" "}
                  <code className="text-emerald-400">/test-sandbox</code>
                </span>
                <button
                  type="button"
                  disabled={playgroundRunning}
                  onClick={() => void handleRunPlayground()}
                  className="sf-btn inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                >
                  {playgroundRunning ? (
                    <>
                      <Loader2 className="sf-spin-fast h-3.5 w-3.5" />
                      Running Docker...
                    </>
                  ) : (
                    <>
                      <Play className="h-3.5 w-3.5 fill-current" />
                      Run in Docker Sandbox
                    </>
                  )}
                </button>
              </div>

              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div>
                  <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    Custom Test JSON
                  </div>
                  <textarea
                    value={customPayloadText}
                    onChange={(e) => setCustomPayloadText(e.target.value)}
                    rows={8}
                    spellCheck={false}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900/90 p-2.5 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
                  />
                </div>

                <div>
                  <div className="mb-1 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-emerald-400">
                    <span>Ephemeral Container Result</span>
                    {playgroundResult && (
                      <span className="font-mono text-slate-400">
                        {playgroundResult.execution.duration_ms.toFixed(0)} ms &middot;{" "}
                        {playgroundResult.execution.container_id}
                      </span>
                    )}
                  </div>
                  <pre
                    className={`h-[196px] overflow-auto rounded-lg border border-slate-700 bg-slate-900/90 p-2.5 font-mono text-xs ${
                      playgroundError
                        ? "whitespace-pre-wrap break-words text-rose-300"
                        : playgroundResult
                          ? "text-emerald-300"
                          : "whitespace-pre-wrap break-words text-slate-500"
                    }`}
                  >
                    {playgroundError
                      ? playgroundError
                      : playgroundResult
                        ? JSON.stringify(
                            playgroundResult.execution.success
                              ? playgroundResult.execution.output
                              : {
                                  error_type: playgroundResult.execution.error_type,
                                  error: playgroundResult.execution.error,
                                },
                            null,
                            2
                          )
                        : "// Edit the JSON payload and click 'Run in Docker Sandbox'"}
                  </pre>
                </div>
              </div>

              {playgroundError && (
                <div className="flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 font-mono text-[11px] text-rose-300">
                  <ArrowRight className="h-3.5 w-3.5 shrink-0" />
                  <span>{playgroundError}</span>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
