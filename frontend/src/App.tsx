import { useCallback, useEffect, useMemo, useState } from "react";
import { GeneratedCodeCard } from "./components/GeneratedCodeCard";
import { Header, type AppRoute } from "./components/Header";
import { LandingPage } from "./components/LandingPage";
import { LegalPage } from "./components/LegalPages";
import { MappingPlanTable } from "./components/MappingPlanTable";
import { SandboxDiffPanel, type DiffViewMode } from "./components/SandboxDiffPanel";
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
  { id: "all", label: "All results" },
  { id: "diff", label: "Diff" },
  { id: "mapping", label: "Mapping" },
  { id: "code", label: "Code" },
];

function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

function normalizePath(pathname: string): AppRoute {
  if (pathname.startsWith("/workbench")) return "/workbench";
  if (pathname === "/privacy") return "/privacy";
  if (pathname === "/terms") return "/terms";
  if (pathname === "/security") return "/security";
  if (pathname === "/data-retention") return "/data-retention";
  return "/";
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

  const [isRunning, setIsRunning] = useState(false);
  const [result, setResult] = useState<ConnectorGenerateResponse | null>(null);
  const [apiError, setApiError] = useState<SyncForgeApiError | null>(null);
  const [workspaceFocus, setWorkspaceFocus] = useState<WorkspaceFocus>("all");
  const [diffViewMode, setDiffViewMode] = useState<DiffViewMode>("json");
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
    if (
      window.location.pathname !== route ||
      window.location.hash !== (sectionId ? `#${sectionId}` : "")
    ) {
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
    try {
      const data = await fetchHealth(signal);
      setHealth(data);
      setHealthError(null);
    } catch (err) {
      if (signal?.aborted) return;
      setHealth(null);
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
    () => parseJsonArray<SourceFieldSpec>(sourceSchemaText, "Source schema"),
    [sourceSchemaText]
  );
  const parsedTarget = useMemo(
    () => parseJsonArray<TargetFieldSpec>(targetSchemaText, "Target schema"),
    [targetSchemaText]
  );
  const parsedSamples = useMemo(
    () => parseJsonArray<Record<string, unknown>>(sampleRowsText, "Sample rows"),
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
    setResult(null);
    setApiError(null);
    setWorkspaceFocus("all");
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
    setResult(null);
    setApiError(null);
    try {
      const response = await generateConnector(requestPayload);
      setResult(response);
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
  const showResultsToolbar = Boolean(result);

  return (
    <div className="min-h-screen bg-[#F6F7F5] text-[#17191C]">
      <Header
        activeRoute={activeRoute}
        runHistory={runHistory}
        onNavigate={navigate}
        onRestoreRun={handleRestoreRun}
      />

      {activeRoute === "/" && (
        <LandingPage
          onNavigate={navigate}
          onTryDemoInWorkbench={handleTryDemoInWorkbench}
        />
      )}

      {(activeRoute === "/privacy" ||
        activeRoute === "/terms" ||
        activeRoute === "/security" ||
        activeRoute === "/data-retention") && (
        <LegalPage route={activeRoute} onNavigate={navigate} />
      )}

      {activeRoute === "/workbench" && (
        <div className="min-h-[calc(100vh-3.5rem)] pb-12">
          <div className="border-b border-[rgba(23,25,28,0.14)] bg-white">
            <div className="mx-auto flex max-w-[1360px] flex-wrap items-center justify-between gap-2 px-4 py-3 sm:px-6 lg:px-8">
              <div>
                <h1 className="font-sans text-base font-semibold text-[#17191C]">
                  Connector workbench
                </h1>
                <p className="text-xs text-[rgba(23,25,28,0.68)]">
                  Configure source and target schemas, inspect prompt metadata, and verify Python code inside Docker.
                </p>
              </div>
              <div className="font-mono text-xs text-[rgba(23,25,28,0.72)]">
                {sourceName} -&gt; {targetName}
              </div>
            </div>
          </div>

          <main className="mx-auto grid max-w-[1360px] grid-cols-1 gap-5 px-4 pt-5 sm:px-6 lg:grid-cols-12 lg:px-8">
            <div className="min-w-0 lg:sticky lg:top-20 lg:col-span-5 lg:self-start">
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

            <div className="flex min-w-0 flex-col gap-4 lg:col-span-7">
              {showResultsToolbar && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-[rgba(23,25,28,0.18)] bg-white px-3 py-2">
                  <SegmentedTabs
                    items={WORKSPACE_FOCUS_TABS}
                    value={workspaceFocus}
                    onChange={setWorkspaceFocus}
                    tone="light"
                    accent="slate"
                    ariaLabel="Workbench result views"
                  />
                  <span className="font-mono text-xs text-[rgba(23,25,28,0.65)]">
                    {entrypoint || "transform"}(rows, h)
                  </span>
                </div>
              )}

              {(workspaceFocus === "all" || workspaceFocus === "diff") && (
                <SandboxDiffPanel
                  sampleRows={parsedSamples.data ?? []}
                  result={result}
                  apiError={apiError}
                  isRunning={isRunning}
                  testSandboxEnabled={testSandboxEnabled}
                  viewMode={diffViewMode}
                  onChangeViewMode={setDiffViewMode}
                  health={health}
                  healthLoading={healthLoading}
                  healthError={healthError}
                  onRefreshHealth={() => void refreshHealth()}
                />
              )}

              {result && (workspaceFocus === "all" || workspaceFocus === "mapping") && (
                <MappingPlanTable
                  plan={result.mapping_plan}
                  targetSchema={parsedTarget.data ?? []}
                />
              )}

              {result && (workspaceFocus === "all" || workspaceFocus === "code") && (
                <GeneratedCodeCard
                  code={result.generated_code}
                  connectorToken={result.connector_token ?? null}
                  entrypoint={entrypoint}
                  samplePayload={parsedSamples.data?.[0] ?? null}
                  verified={
                    result.status === "verified" ||
                    result.status === "verified_with_flags"
                  }
                  hasFlags={(result.flags?.length ?? 0) > 0}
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
