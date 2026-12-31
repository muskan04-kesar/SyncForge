import { Code2, GitCompareArrows, Layers, Table } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { GeneratedCodeCard } from "./components/GeneratedCodeCard";
import { Header, type AppRoute } from "./components/Header";
import { LandingPage } from "./components/LandingPage";
import { MappingPlanTable } from "./components/MappingPlanTable";
import { SandboxDiffPanel } from "./components/SandboxDiffPanel";
import { SchemaEditorPanel, type EditorTab } from "./components/SchemaEditorPanel";
import { SegmentedTabs, type SegmentedTabItem } from "./components/ui/SegmentedTabs";
import { ONBOARDING_PRESETS } from "./data/presets";
import { SyncForgeApiError, fetchHealth, generateConnector } from "./lib/api";
import type { ParsedDataFile } from "./lib/fileParser";
import type {
  ConnectorGenerateRequest,
  ConnectorGenerateResponse,
  HealthResponse,
  RunHistoryEntry,
  SourceFieldSpec,
  TargetFieldSpec,
} from "./types/syncforge";

type WorkspaceFocus = "all" | "diff" | "mapping" | "code";

const WORKSPACE_FOCUS_TABS: readonly SegmentedTabItem<WorkspaceFocus>[] = [
  { id: "all", label: "Full Workbench", icon: <Layers className="h-3.5 w-3.5" /> },
  { id: "diff", label: "Sandbox Diff", icon: <GitCompareArrows className="h-3.5 w-3.5" /> },
  { id: "mapping", label: "Mapping Plan", icon: <Table className="h-3.5 w-3.5" /> },
  { id: "code", label: "Python Code", icon: <Code2 className="h-3.5 w-3.5" /> },
];

function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

function normalizePath(pathname: string): AppRoute {
  return pathname.startsWith("/workbench") ? "/workbench" : "/";
}

function parseJsonArray<T>(raw: string, label: string): { data: T[] | null; error?: string } {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed) || parsed.length === 0) {
      return { data: null, error: `${label} must be a non-empty JSON array.` };
    }
    return { data: parsed as T[] };
  } catch (err) {
    return {
      data: null,
      error: `${label} JSON error: ${err instanceof Error ? err.message : "Invalid JSON"}`,
    };
  }
}

export default function App() {
  const initialPreset = ONBOARDING_PRESETS[0];

  const [activeRoute, setActiveRoute] = useState<AppRoute>(() =>
    normalizePath(window.location.pathname)
  );
  const [activePresetId, setActivePresetId] = useState(initialPreset.id);
  const [tenantId, setTenantId] = useState(initialPreset.request.tenant_id);
  const [sourceName, setSourceName] = useState(initialPreset.request.source_name);
  const [targetName, setTargetName] = useState(initialPreset.request.target_name);
  const [entrypoint, setEntrypoint] = useState(initialPreset.request.entrypoint);

  const [sourceSchemaText, setSourceSchemaText] = useState(() =>
    prettyJson(initialPreset.request.source_schema)
  );
  const [targetSchemaText, setTargetSchemaText] = useState(() =>
    prettyJson(initialPreset.request.target_schema)
  );
  const [sampleRowsText, setSampleRowsText] = useState(() =>
    prettyJson(initialPreset.request.sample_rows)
  );

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [healthLatencyMs, setHealthLatencyMs] = useState<number | null>(null);

  const [isRunning, setIsRunning] = useState(false);
  const [result, setResult] = useState<ConnectorGenerateResponse | null>(
    () => initialPreset.initialResponse ?? null
  );
  const [isPresetPreview, setIsPresetPreview] = useState<boolean>(() =>
    Boolean(initialPreset.initialResponse)
  );
  const [apiError, setApiError] = useState<SyncForgeApiError | null>(null);
  const [workspaceFocus, setWorkspaceFocus] = useState<WorkspaceFocus>("all");
  const [runHistory, setRunHistory] = useState<RunHistoryEntry[]>([]);

  useEffect(() => {
    const onPopState = () => {
      setActiveRoute(normalizePath(window.location.pathname));
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const navigate = useCallback((route: AppRoute, sectionId?: string) => {
    const targetUrl = sectionId ? `${route}#${sectionId}` : route;
    if (window.location.pathname !== route || window.location.hash !== (sectionId ? `#${sectionId}` : "")) {
      window.history.pushState({}, "", targetUrl);
    }
    setActiveRoute(route);

    window.requestAnimationFrame(() => {
      if (sectionId) {
        const el = document.getElementById(sectionId);
        if (el) {
          el.scrollIntoView({ behavior: "smooth", block: "start" });
          return;
        }
      }
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }, []);

  const refreshHealth = useCallback(async (signal?: AbortSignal) => {
    setHealthLoading(true);
    const start = performance.now();
    try {
      const data = await fetchHealth(signal);
      setHealth(data);
      setHealthError(null);
      setHealthLatencyMs(Math.max(1, Math.round(performance.now() - start)));
    } catch (err) {
      if (signal?.aborted) return;
      setHealth(null);
      setHealthLatencyMs(null);
      setHealthError(
        err instanceof Error ? err.message : "Unable to reach SyncForge API"
      );
    } finally {
      if (!signal?.aborted) {
        setHealthLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refreshHealth(controller.signal);
    return () => controller.abort();
  }, [refreshHealth]);

  const parsedSource = useMemo(
    () => parseJsonArray<SourceFieldSpec>(sourceSchemaText, "Source Schema"),
    [sourceSchemaText]
  );
  const parsedTarget = useMemo(
    () => parseJsonArray<TargetFieldSpec>(targetSchemaText, "Target Schema"),
    [targetSchemaText]
  );
  const parsedSamples = useMemo(
    () => parseJsonArray<Record<string, unknown>>(sampleRowsText, "Sample Rows"),
    [sampleRowsText]
  );

  const jsonErrors = useMemo<Partial<Record<EditorTab, string>>>(
    () => ({
      source: parsedSource.error,
      target: parsedTarget.error,
      samples: parsedSamples.error,
    }),
    [parsedSource.error, parsedTarget.error, parsedSamples.error]
  );

  const handleSelectPreset = (presetId: string) => {
    const preset = ONBOARDING_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    setActivePresetId(preset.id);
    setTenantId(preset.request.tenant_id);
    setSourceName(preset.request.source_name);
    setTargetName(preset.request.target_name);
    setEntrypoint(preset.request.entrypoint);
    setSourceSchemaText(prettyJson(preset.request.source_schema));
    setTargetSchemaText(prettyJson(preset.request.target_schema));
    setSampleRowsText(prettyJson(preset.request.sample_rows));
    setResult(preset.initialResponse ?? null);
    setIsPresetPreview(Boolean(preset.initialResponse));
    setApiError(null);
  };

  const handleRestoreRun = (entry: RunHistoryEntry) => {
    setTenantId(entry.request.tenant_id);
    setSourceName(entry.request.source_name);
    setTargetName(entry.request.target_name);
    setEntrypoint(entry.request.entrypoint);
    setSourceSchemaText(prettyJson(entry.request.source_schema));
    setTargetSchemaText(prettyJson(entry.request.target_schema));
    setSampleRowsText(prettyJson(entry.request.sample_rows));
    setResult(entry.response);
    setIsPresetPreview(false);
    setApiError(null);
    navigate("/workbench");
  };

  const handleMetadataChange = (
    field: "tenantId" | "sourceName" | "targetName" | "entrypoint",
    value: string
  ) => {
    if (field === "tenantId") setTenantId(value);
    else if (field === "sourceName") setSourceName(value);
    else if (field === "targetName") setTargetName(value);
    else setEntrypoint(value);
  };

  const handleJsonChange = (tab: EditorTab, value: string) => {
    if (tab === "source") setSourceSchemaText(value);
    else if (tab === "target") setTargetSchemaText(value);
    else setSampleRowsText(value);
  };

  const handleImportFileData = (parsed: ParsedDataFile) => {
    setSourceName(parsed.suggestedSourceName);
    setSourceSchemaText(prettyJson(parsed.sourceSchema));
    setSampleRowsText(prettyJson(parsed.sampleRows));
    setResult(null);
    setIsPresetPreview(false);
    setApiError(null);
  };

  const handleFormatJson = (tab: EditorTab) => {
    const raw =
      tab === "source"
        ? sourceSchemaText
        : tab === "target"
          ? targetSchemaText
          : sampleRowsText;
    try {
      const formatted = prettyJson(JSON.parse(raw));
      handleJsonChange(tab, formatted);
    } catch {
      // Keep invalid JSON untouched so inline diagnostic stays visible.
    }
  };

  const handleGenerate = useCallback(async () => {
    if (isRunning || !parsedSource.data || !parsedTarget.data || !parsedSamples.data) {
      return;
    }

    const requestPayload: ConnectorGenerateRequest = {
      tenant_id: tenantId.trim(),
      source_name: sourceName.trim(),
      target_name: targetName.trim(),
      entrypoint: entrypoint.trim() || "transform",
      source_schema: parsedSource.data,
      target_schema: parsedTarget.data,
      sample_rows: parsedSamples.data,
    };

    setIsRunning(true);
    setApiError(null);
    try {
      const response = await generateConnector(requestPayload);
      setResult(response);
      setIsPresetPreview(false);
      const entry: RunHistoryEntry = {
        id: `${Date.now()}`,
        timestamp: new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }),
        label: `${requestPayload.source_name} -> ${requestPayload.target_name}`,
        request: requestPayload,
        response,
      };
      setRunHistory((prev) => [entry, ...prev].slice(0, 12));
    } catch (err) {
      if (err instanceof SyncForgeApiError) {
        setApiError(err);
      } else {
        setApiError(
          new SyncForgeApiError(
            err instanceof Error
              ? err.message
              : "Network error contacting SyncForge backend",
            { status: 0, errorType: "NetworkError" }
          )
        );
      }
    } finally {
      setIsRunning(false);
    }
  }, [
    entrypoint,
    isRunning,
    parsedSamples.data,
    parsedSource.data,
    parsedTarget.data,
    sourceName,
    targetName,
    tenantId,
  ]);

  // Keyboard shortcut: Ctrl+Enter / Cmd+Enter runs synthesis while in Workbench
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        activeRoute === "/workbench" &&
        (event.ctrlKey || event.metaKey) &&
        event.key === "Enter"
      ) {
        event.preventDefault();
        void handleGenerate();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeRoute, handleGenerate]);

  const handleTryDemoInWorkbench = () => {
    handleSelectPreset("fintech-erp");
    navigate("/workbench");
  };

  const testSandboxEnabled = Boolean(health?.test_sandbox_enabled);

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <Header
        activeRoute={activeRoute}
        health={health}
        healthLoading={healthLoading}
        healthError={healthError}
        healthLatencyMs={healthLatencyMs}
        runHistory={runHistory}
        onNavigate={navigate}
        onRefreshHealth={() => void refreshHealth()}
        onRestoreRun={handleRestoreRun}
      />

      {activeRoute === "/" ? (
        <LandingPage
          onNavigate={navigate}
          onTryDemoInWorkbench={handleTryDemoInWorkbench}
        />
      ) : (
        <div className="bg-workbench-canvas min-h-[calc(100vh-4rem)] pb-12">
          {/* Compact Workbench Subheader */}
          <div className="border-b border-slate-200 bg-white/90 backdrop-blur-sm">
            <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6 lg:px-8">
              <div>
                <h1 className="text-base font-semibold tracking-tight text-slate-900">
                  Connector Synthesis Workbench
                </h1>
                <p className="text-xs text-slate-500">
                  Drop a CSV/JSON export or edit schemas, synthesize via Zero-PII LangGraph,
                  and verify inside non-root Docker.
                </p>
              </div>
              <div className="flex items-center gap-2 font-mono text-[11px] text-slate-600">
                <span className="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1">
                  {sourceName} &rarr; {targetName}
                </span>
              </div>
            </div>
          </div>

          <main className="mx-auto grid max-w-[1440px] grid-cols-1 gap-5 px-4 pt-5 sm:px-6 lg:grid-cols-12 lg:px-8">
            {/* Left Studio: Visual / JSON Schema & Sample Editor */}
            <div className="lg:sticky lg:top-20 lg:col-span-5 lg:self-start">
              <SchemaEditorPanel
                presets={ONBOARDING_PRESETS}
                activePresetId={activePresetId}
                tenantId={tenantId}
                sourceName={sourceName}
                targetName={targetName}
                entrypoint={entrypoint}
                sourceSchemaText={sourceSchemaText}
                targetSchemaText={targetSchemaText}
                sampleRowsText={sampleRowsText}
                parsedSource={parsedSource.data}
                parsedTarget={parsedTarget.data}
                parsedSamples={parsedSamples.data}
                jsonErrors={jsonErrors}
                isRunning={isRunning}
                onSelectPreset={handleSelectPreset}
                onMetadataChange={handleMetadataChange}
                onJsonChange={handleJsonChange}
                onFormatJson={handleFormatJson}
                onImportFileData={handleImportFileData}
                onGenerate={() => void handleGenerate()}
              />
            </div>

            {/* Right Workbench: Focus Switcher + Diff, Mapping Plan & Code */}
            <div className="flex flex-col gap-4 lg:col-span-7">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 shadow-2xs">
                <SegmentedTabs
                  items={WORKSPACE_FOCUS_TABS}
                  value={workspaceFocus}
                  onChange={setWorkspaceFocus}
                  tone="light"
                  accent="slate"
                  ariaLabel="Workbench panel focus"
                />

                <div className="font-mono text-[11px] text-slate-500">
                  {entrypoint || "transform"}(payload)
                </div>
              </div>

              {(workspaceFocus === "all" || workspaceFocus === "diff") && (
                <SandboxDiffPanel
                  sampleRows={parsedSamples.data ?? []}
                  result={result}
                  apiError={apiError}
                  isRunning={isRunning}
                  isPresetPreview={isPresetPreview}
                  testSandboxEnabled={testSandboxEnabled}
                />
              )}

              {(workspaceFocus === "all" || workspaceFocus === "mapping") && (
                <MappingPlanTable
                  plan={result?.mapping_plan ?? null}
                  targetSchema={parsedTarget.data ?? []}
                />
              )}

              {(workspaceFocus === "all" || workspaceFocus === "code") && (
                <GeneratedCodeCard
                  code={result?.generated_code ?? ""}
                  connectorToken={result?.connector_token ?? null}
                  entrypoint={entrypoint}
                  samplePayload={parsedSamples.data?.[0] ?? null}
                  verified={
                    result?.status === "verified" ||
                    result?.status === "verified_with_flags"
                  }
                  isPresetPreview={isPresetPreview}
                  testSandboxEnabled={testSandboxEnabled}
                />
              )}
            </div>
          </main>
        </div>
      )}
    </div>
  );
}
