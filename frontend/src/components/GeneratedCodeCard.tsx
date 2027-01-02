import { Check, Copy, Download, FlaskConical, ShieldAlert, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { SyncForgeApiError, runTestSandbox } from "../lib/api";
import { SYNCFORGE_FACTS } from "../lib/facts";
import { renderPythonLineTokens } from "../lib/pythonSyntax";
import type { SandboxTestResponse } from "../types/syncforge";

interface GeneratedCodeCardProps {
  code: string;
  connectorToken?: string | null;
  entrypoint: string;
  samplePayload: Record<string, unknown> | null;
  verified: boolean;
  hasFlags?: boolean;
  testSandboxEnabled?: boolean;
}

export function GeneratedCodeCard({
  code,
  connectorToken = null,
  entrypoint,
  samplePayload,
  verified,
  hasFlags = false,
  testSandboxEnabled = false,
}: GeneratedCodeCardProps) {
  const facts = SYNCFORGE_FACTS;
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

  if (!code) {
    return null;
  }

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

  const lines = code.split("\n");

  return (
    <section className="flex min-w-0 flex-col gap-3 rounded-[2px] border border-[rgba(23,25,28,0.18)] bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-mono text-sm font-semibold text-[#17191C]">
              connector.py
            </h2>
            <span
              className={`rounded-[2px] border px-1.5 py-0.5 text-[11px] font-medium ${
                verified && !hasFlags
                  ? "border-[#166534] bg-[#F0FDF4] text-[#166534]"
                  : verified
                    ? "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
                    : "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
              }`}
            >
              {verified ? (hasFlags ? "Verified with flags" : "Verified") : "Unverified"}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-[rgba(23,25,28,0.68)]">
            AST checked across {facts.stdlib_module_count} stdlib modules and {facts.sandbox_helper_count} column helpers
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {testSandboxEnabled && connectorToken && (
            <button
              type="button"
              onClick={() => setProbeMode((prev) => !prev)}
              className={`sf-btn inline-flex items-center gap-1.5 rounded-[6px] border px-2.5 py-1.5 text-xs font-medium ${
                probeMode
                  ? "border-[#17191C] bg-[#17191C] text-white"
                  : "border-[rgba(23,25,28,0.2)] bg-white text-[#17191C] hover:border-[rgba(23,25,28,0.4)]"
              }`}
            >
              <FlaskConical className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{probeMode ? "Read-only code" : "Test tampering"}</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => void handleCopy()}
            className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white px-2.5 py-1.5 text-xs font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.4)]"
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-[#166534]" aria-hidden="true" />
            ) : (
              <Copy className="h-3.5 w-3.5 text-[rgba(23,25,28,0.68)]" aria-hidden="true" />
            )}
            <span key={copied ? "copied" : "copy"} className="sf-copy-swap">
              {copied ? "Copied" : "Copy code"}
            </span>
          </button>

          <button
            type="button"
            onClick={handleDownload}
            className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] bg-[#17191C] px-3 py-1.5 text-xs font-medium text-white hover:bg-black"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Download connector.py</span>
          </button>
        </div>
      </div>

      {testSandboxEnabled && probeMode ? (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={probeRunning}
                onClick={() => void runProbe(editableCode)}
                className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] bg-[#17191C] px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
              >
                <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{probeRunning ? "Running sandbox..." : "Run /test-sandbox"}</span>
              </button>

              <button
                type="button"
                disabled={probeRunning}
                onClick={injectSecurityAttackProbe}
                className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] border border-[#9A3412] bg-[#FFFBEB] px-2.5 py-1.5 text-xs font-medium text-[#9A3412]"
              >
                <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Verify 403 rejects tampered code</span>
              </button>
            </div>

            <button
              type="button"
              onClick={() => setEditableCode(code)}
              className="sf-btn text-xs font-medium text-[rgba(23,25,28,0.72)] hover:text-[#17191C] hover:underline"
            >
              Restore verified code
            </button>
          </div>

          <textarea
            value={editableCode}
            onChange={(e) => setEditableCode(e.target.value)}
            rows={11}
            spellCheck={false}
            aria-label="Editable Python code probe"
            className="w-full rounded-[2px] border border-[rgba(23,25,28,0.22)] bg-[#F6F7F5] p-3 font-mono text-xs leading-6 text-[#17191C] focus:border-[#17191C] focus:bg-white focus:outline-none"
          />

          {probeResult && (
            <div className="rounded-[2px] border border-[#166534] bg-[#F0FDF4] p-3 font-mono text-xs text-[#166534]">
              <div className="font-sans font-semibold">
                Signed token verified (AST nodes: {probeResult.ast_node_count})
              </div>
              <pre className="mt-1.5 overflow-x-auto text-[#17191C]">
                {JSON.stringify(probeResult.execution.output, null, 2)}
              </pre>
            </div>
          )}

          {probeError && (
            <div className="rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] p-3 text-xs text-[#9A3412]">
              <div className="font-semibold">
                Blocked (HTTP {probeError.status}: {probeError.errorType})
              </div>
              <p className="mt-1 font-mono text-[11px]">{probeError.message}</p>
            </div>
          )}
        </div>
      ) : (
        <div className="w-full overflow-x-auto rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-[#F6F7F5]/65 p-3 font-mono text-xs leading-6 tabular-nums">
          <pre className="m-0">
            <code>
              {lines.map((line, index) => (
                <div key={index} className="flex">
                  <span className="mr-4 w-7 shrink-0 select-none text-right text-[rgba(23,25,28,0.45)]">
                    {index + 1}
                  </span>
                  <span className="whitespace-pre">
                    {renderPythonLineTokens(line, "light")}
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
