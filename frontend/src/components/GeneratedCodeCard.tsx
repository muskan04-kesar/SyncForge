import {
  Check,
  Copy,
  Download,
  FileCode2,
  FlaskConical,
  Loader2,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useState } from "react";
import { SyncForgeApiError, runTestSandbox } from "../lib/api";
import { renderPythonLineTokens } from "../lib/pythonSyntax";
import type { SandboxTestResponse } from "../types/syncforge";

interface GeneratedCodeCardProps {
  code: string;
  connectorToken?: string | null;
  entrypoint: string;
  samplePayload: Record<string, unknown> | null;
  verified: boolean;
  isPresetPreview?: boolean;
  testSandboxEnabled?: boolean;
}

export function GeneratedCodeCard({
  code,
  connectorToken = null,
  entrypoint,
  samplePayload,
  verified,
  isPresetPreview = false,
  testSandboxEnabled = false,
}: GeneratedCodeCardProps) {
  const [copied, setCopied] = useState(false);
  const [probeMode, setProbeMode] = useState(false);
  const [editableCode, setEditableCode] = useState(code);
  const [probeRunning, setProbeRunning] = useState(false);
  const [probeResult, setProbeResult] = useState<SandboxTestResponse | null>(null);
  const [probeError, setProbeError] = useState<SyncForgeApiError | null>(null);

  useEffect(() => {
    setEditableCode(code);
    setProbeResult(null);
    setProbeError(null);
  }, [code, connectorToken]);

  useEffect(() => {
    if (!testSandboxEnabled && probeMode) {
      setProbeMode(false);
    }
  }, [testSandboxEnabled, probeMode]);

  const handleCopy = async () => {
    const activeCode = probeMode ? editableCode : code;
    if (!activeCode) return;
    try {
      await navigator.clipboard.writeText(activeCode);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard API may be blocked in non-HTTPS contexts.
    }
  };

  const handleDownload = () => {
    const activeCode = probeMode ? editableCode : code;
    if (!activeCode) return;
    const blob = new Blob([activeCode + "\n"], { type: "text/x-python;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "connector.py";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  };

  const runProbe = async (codeToTest: string) => {
    if (!codeToTest.trim()) return;
    setProbeRunning(true);
    setProbeResult(null);
    setProbeError(null);
    try {
      const ep = entrypoint || "transform";
      const isBatchSig = new RegExp(`def\\s+${ep}\\s*\\(\\s*rows\\b`).test(codeToTest);
      const resp = await runTestSandbox(
        isBatchSig
          ? {
              code: codeToTest,
              connector_token: connectorToken ?? "",
              rows: [samplePayload ?? {}],
              entrypoint: ep,
            }
          : {
              code: codeToTest,
              connector_token: connectorToken ?? "",
              payload: samplePayload ?? {},
              entrypoint: ep,
            }
      );
      setProbeResult(resp);
    } catch (err) {
      if (err instanceof SyncForgeApiError) {
        setProbeError(err);
      } else {
        setProbeError(
          new SyncForgeApiError(
            err instanceof Error ? err.message : "Sandbox test failed",
            { status: 0, errorType: "NetworkError" }
          )
        );
      }
    } finally {
      setProbeRunning(false);
    }
  };

  const injectSecurityAttackProbe = () => {
    const attack =
      "import os\n" +
      `def ${entrypoint || "transform"}(payload: dict) -> dict:\n` +
      "    return {'leak': os.listdir('/')}";
    setProbeMode(true);
    setEditableCode(attack);
    void runProbe(attack);
  };

  const lines = code ? code.split("\n") : [];

  return (
    <section className="flex flex-col gap-3.5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-500/20 bg-emerald-50 text-emerald-600">
            <FileCode2 className="h-4 w-4" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              Verified Python Transformer
            </h2>
            <p className="text-xs text-slate-500">
              Pure stdlib &middot; AST-verified &middot;{" "}
              {!code
                ? "Awaiting synthesis"
                : isPresetPreview
                  ? "Pre-verified preset preview (ready to run in Docker)"
                  : verified
                    ? "Verified in ephemeral Docker sandbox"
                    : "Synthesized · verification incomplete"}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {testSandboxEnabled && code && connectorToken && !isPresetPreview && (
            <button
              type="button"
              onClick={() => setProbeMode((prev) => !prev)}
              className={`sf-btn inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                probeMode
                  ? "border-sky-300 bg-sky-50 text-sky-800"
                  : "border-slate-200 bg-white text-slate-700 hover:border-slate-300 hover:bg-slate-50"
              }`}
            >
              <FlaskConical className="h-3.5 w-3.5" />
              {probeMode ? "Read-Only View" : "Verify Signature & Probe"}
            </button>
          )}

          <button
            type="button"
            disabled={!code}
            onClick={() => void handleCopy()}
            className="sf-btn inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:border-slate-300 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {copied ? (
              <>
                <Check className="h-3.5 w-3.5 text-emerald-600" />
                <span className="text-emerald-700">Copied</span>
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" />
                <span>Copy</span>
              </>
            )}
          </button>

          <button
            type="button"
            disabled={!code}
            onClick={handleDownload}
            className="sf-btn inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 shadow-sm hover:bg-emerald-400 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-500"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Download connector.py</span>
          </button>
        </div>
      </div>

      {!code ? (
        <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 p-6 text-center text-xs text-slate-500">
          Synthesized{" "}
          <code className="font-mono text-slate-800">
            def {entrypoint || "transform"}(payload: dict) -&gt; dict:
          </code>{" "}
          will appear here with syntax highlighting and live AST probing.
        </div>
      ) : testSandboxEnabled && probeMode ? (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                disabled={probeRunning}
                onClick={() => void runProbe(editableCode)}
                className="sf-btn inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {probeRunning ? (
                  <>
                    <Loader2 className="sf-spin-fast h-3.5 w-3.5" />
                    Testing...
                  </>
                ) : (
                  <>
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                    Test in /test-sandbox
                  </>
                )}
              </button>

              <button
                type="button"
                disabled={probeRunning}
                onClick={injectSecurityAttackProbe}
                className="sf-btn inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100"
              >
                <ShieldAlert className="h-3 w-3" />
                Verify 403 Blocks Tampered Code
              </button>
            </div>

            <button
              type="button"
              onClick={() => setEditableCode(code)}
              className="sf-btn text-xs font-medium text-slate-500 hover:text-slate-800"
            >
              Restore Verified Code
            </button>
          </div>

          <textarea
            value={editableCode}
            onChange={(e) => setEditableCode(e.target.value)}
            rows={14}
            spellCheck={false}
            className="w-full rounded-xl border border-slate-800 bg-[#090d16] p-3.5 font-mono text-xs leading-relaxed text-slate-100 focus:border-emerald-500 focus:outline-none"
          />

          {probeError && (
            <div className="sf-enter-subtle rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900">
              <div className="font-semibold text-rose-800">
                Blocked · HTTP {probeError.status} · {probeError.errorType}
                {probeError.detail?.rule ? ` (${probeError.detail.rule})` : ""}
              </div>
              <div className="mt-1 font-mono text-[11px] text-rose-700">
                {probeError.message}
              </div>
            </div>
          )}

          {probeResult && (
            <div className="sf-enter-subtle rounded-xl border border-emerald-200 bg-emerald-50/70 p-3 text-xs text-emerald-950">
              <div className="font-semibold text-emerald-800">
                AST Verified ({probeResult.ast_node_count} nodes) &middot;{" "}
                {probeResult.execution.duration_ms.toFixed(0)} ms &middot;{" "}
                {probeResult.execution.container_id}
              </div>
              <pre className="mt-2 overflow-auto rounded-lg bg-[#090d16] p-3 font-mono text-[11px] text-emerald-300">
                {JSON.stringify(
                  probeResult.execution.success
                    ? probeResult.execution.output
                    : probeResult.execution.error,
                  null,
                  2
                )}
              </pre>
            </div>
          )}
        </div>
      ) : (
        <div className="max-h-96 overflow-auto rounded-xl border border-slate-800 bg-[#090d16] p-4 shadow-inner">
          <pre className="font-mono text-xs leading-relaxed">
            <code>
              {lines.map((line, idx) => (
                <div key={idx} className="table-row hover:bg-white/[0.03]">
                  <span className="table-cell select-none pr-4 text-right tabular-nums text-slate-600">
                    {idx + 1}
                  </span>
                  <span className="table-cell whitespace-pre">
                    {renderPythonLineTokens(line)}
                  </span>
                </div>
              ))}
            </code>
          </pre>
        </div>
      )}
    </section>
  );
}
