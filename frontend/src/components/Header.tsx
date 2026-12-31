import {
  Activity,
  ArrowRight,
  ChevronDown,
  History,
  Lock,
  Menu,
  RefreshCw,
  Shield,
  Terminal,
  X,
  Zap,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { CHECKOUT_URL } from "../lib/api";
import type { HealthResponse, RunHistoryEntry } from "../types/syncforge";

export type AppRoute = "/" | "/workbench";

interface HeaderProps {
  activeRoute: AppRoute;
  health: HealthResponse | null;
  healthLoading: boolean;
  healthError: string | null;
  healthLatencyMs: number | null;
  runHistory: RunHistoryEntry[];
  onNavigate: (route: AppRoute, sectionId?: string) => void;
  onRefreshHealth: () => void;
  onRestoreRun: (entry: RunHistoryEntry) => void;
}

const SECTION_LINKS = [
  { id: "how-it-works", label: "How It Works" },
  { id: "live-demo", label: "Live Demo" },
  { id: "security", label: "Security" },
  { id: "pricing", label: "Pricing" },
] as const;

export function Header({
  activeRoute,
  health,
  healthLoading,
  healthError,
  healthLatencyMs,
  runHistory,
  onNavigate,
  onRefreshHealth,
  onRestoreRun,
}: HeaderProps) {
  const [openMenu, setOpenMenu] = useState<"security" | "history" | "mobile" | null>(
    null
  );
  const menuContainerRef = useRef<HTMLDivElement>(null);

  const isOnline = health?.status === "ok" && !healthError;
  const dockerReady = Boolean(health?.docker_available);

  useEffect(() => {
    const onDocClick = (event: MouseEvent) => {
      if (
        menuContainerRef.current &&
        !menuContainerRef.current.contains(event.target as Node)
      ) {
        setOpenMenu(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenu(null);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  return (
    <header className="sticky top-0 z-50 border-b border-slate-800/80 bg-[#090d16]/95 text-slate-100 backdrop-blur-xl">
      <div className="mx-auto flex h-16 max-w-[1440px] items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
        {/* Left: Brand Lockup & Section Nav */}
        <div className="flex shrink-0 items-center gap-4 xl:gap-7">
          <button
            type="button"
            onClick={() => {
              setOpenMenu(null);
              onNavigate("/");
            }}
            className="sf-btn group flex shrink-0 items-center gap-2.5 whitespace-nowrap rounded-lg text-left focus-visible:outline-2 focus-visible:outline-emerald-500"
          >
            <div className="relative flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-500/30 bg-gradient-to-br from-emerald-500/20 via-slate-900 to-slate-950 shadow-inner">
              <svg
                viewBox="0 0 24 24"
                fill="none"
                className="h-4 w-4 text-emerald-400 transition-transform duration-150 ease-out group-hover:scale-105"
                aria-hidden="true"
              >
                <path
                  d="M7 7h6l4 4-4 4H7l4-4-4-4Z"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinejoin="round"
                />
                <path
                  d="M17 17h-5"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                />
              </svg>
            </div>

            <div className="flex items-baseline gap-2">
              <span className="text-sm font-semibold tracking-tight text-white">
                SyncForge
              </span>
              {activeRoute === "/workbench" && (
                <span className="hidden rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 sm:inline">
                  Workbench
                </span>
              )}
            </div>
          </button>

          <nav aria-label="Primary" className="hidden items-center gap-1 md:flex">
            {SECTION_LINKS.map((link) => (
              <a
                key={link.id}
                href={`/#${link.id}`}
                onClick={(e) => {
                  e.preventDefault();
                  setOpenMenu(null);
                  onNavigate("/", link.id);
                }}
                className="sf-btn whitespace-nowrap rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:bg-white/[0.06] hover:text-white focus-visible:outline-2 focus-visible:outline-emerald-500 xl:px-3"
              >
                {link.label}
              </a>
            ))}
          </nav>
        </div>

        {/* Right: Health Telemetry, Controls, Upgrade & Primary CTA */}
        <div
          ref={menuContainerRef}
          className="sf-tooltip-group relative flex shrink-0 items-center gap-2"
        >
          {/* Interactive Security Posture Popover Button */}
          <div className="sf-tooltip-trigger relative hidden shrink-0 lg:block">
            <button
              type="button"
              aria-expanded={openMenu === "security"}
              onClick={() =>
                setOpenMenu((prev) => (prev === "security" ? null : "security"))
              }
              className={`sf-btn inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-xs font-medium focus-visible:outline-2 focus-visible:outline-emerald-500 ${
                openMenu === "security"
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                  : "border-slate-800 bg-slate-900/80 text-slate-300 hover:border-slate-700 hover:text-white"
              }`}
            >
              <Lock className="h-3.5 w-3.5 text-emerald-400" />
              <span>Zero-Trust</span>
              <ChevronDown
                className={`h-3 w-3 text-slate-500 transition-transform duration-150 ${
                  openMenu === "security" ? "rotate-180" : ""
                }`}
              />
            </button>
            {openMenu !== "security" && (
              <div
                role="tooltip"
                className="sf-tooltip-bubble absolute right-0 top-10 z-40 whitespace-nowrap rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-200 shadow-lg"
              >
                Inspect active security gates
              </div>
            )}
          </div>

          {/* Run History Dropdown on Workbench */}
          {activeRoute === "/workbench" && (
            <button
              type="button"
              aria-expanded={openMenu === "history"}
              onClick={() =>
                setOpenMenu((prev) => (prev === "history" ? null : "history"))
              }
              className={`sf-btn inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-xs font-medium focus-visible:outline-2 focus-visible:outline-emerald-500 ${
                openMenu === "history"
                  ? "border-sky-500/40 bg-sky-500/10 text-sky-200"
                  : "border-slate-800 bg-slate-900/80 text-slate-300 hover:border-slate-700 hover:text-white"
              }`}
            >
              <History className="h-3.5 w-3.5 text-slate-400" />
              <span className="hidden sm:inline">History</span>
              <span className="rounded bg-slate-800 px-1.5 py-0.2 font-mono text-[10px] tabular-nums text-slate-300">
                {runHistory.length}
              </span>
            </button>
          )}

          {/* Live Backend Health Status Pill */}
          <div className="sf-tooltip-trigger relative shrink-0">
            <button
              type="button"
              onClick={onRefreshHealth}
              disabled={healthLoading}
              aria-label="Refresh backend and Docker health status"
              className={`sf-btn inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 py-1.5 text-xs font-medium focus-visible:outline-2 focus-visible:outline-emerald-500 ${
                isOnline && dockerReady
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/15"
                  : isOnline
                    ? "border-amber-500/30 bg-amber-500/10 text-amber-300 hover:bg-amber-500/15"
                    : "border-rose-500/30 bg-rose-500/10 text-rose-300 hover:bg-rose-500/15"
              }`}
            >
              <span className="relative flex h-2 w-2">
                {isOnline && dockerReady && (
                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-50" />
                )}
                <span
                  className={`relative inline-flex h-2 w-2 rounded-full ${
                    isOnline && dockerReady
                      ? "bg-emerald-400"
                      : isOnline
                        ? "bg-amber-400"
                        : "bg-rose-400"
                  }`}
                />
              </span>
              <Activity className="hidden h-3.5 w-3.5 opacity-80 xl:inline" />
              <span>
                {healthLoading
                  ? "Checking..."
                  : isOnline && dockerReady
                    ? "Sandbox Ready"
                    : isOnline
                      ? "Docker Offline"
                      : "API Offline"}
              </span>
              {healthLatencyMs !== null && !healthLoading && (
                <span className="hidden font-mono text-[10px] tabular-nums opacity-75 xl:inline">
                  {healthLatencyMs}ms
                </span>
              )}
              <RefreshCw
                className={`h-3 w-3 opacity-70 ${healthLoading ? "sf-spin-fast" : ""}`}
              />
            </button>
            <div
              role="tooltip"
              className="sf-tooltip-bubble absolute right-0 top-10 z-40 hidden whitespace-nowrap rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-200 shadow-lg sm:block"
            >
              {healthError
                ? `Unreachable: ${healthError}`
                : "Click to re-probe GET /health"}
            </div>
          </div>

          {/* Upgrade to Pro */}
          <a
            href={CHECKOUT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="sf-btn hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/20 sm:inline-flex"
          >
            <Zap className="h-3.5 w-3.5 fill-current" />
            <span>Upgrade to Pro</span>
          </a>

          {/* Primary Route Toggle CTA */}
          {activeRoute === "/" ? (
            <button
              type="button"
              onClick={() => {
                setOpenMenu(null);
                onNavigate("/workbench");
              }}
              className="sf-btn hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 shadow-sm shadow-emerald-500/20 hover:bg-emerald-400 sm:inline-flex"
            >
              <Terminal className="h-3.5 w-3.5" />
              <span>Open the Workbench</span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => {
                setOpenMenu(null);
                onNavigate("/");
              }}
              className="sf-btn inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-slate-600 hover:bg-slate-800"
            >
              <span>Overview</span>
              <ArrowRight className="h-3 w-3" />
            </button>
          )}

          {/* Mobile Menu Trigger */}
          <button
            type="button"
            aria-label={openMenu === "mobile" ? "Close navigation menu" : "Open navigation menu"}
            aria-expanded={openMenu === "mobile"}
            onClick={() =>
              setOpenMenu((prev) => (prev === "mobile" ? null : "mobile"))
            }
            className="sf-btn inline-flex items-center justify-center rounded-lg border border-slate-800 bg-slate-900 p-1.5 text-slate-300 hover:text-white md:hidden"
          >
            {openMenu === "mobile" ? (
              <X className="h-4 w-4" />
            ) : (
              <Menu className="h-4 w-4" />
            )}
          </button>

          {/* Origin-Aware Security Inspector Popover */}
          {openMenu === "security" && (
            <div className="sf-popover absolute right-0 top-12 z-50 w-80 rounded-xl border border-slate-800 bg-[#0f1623] p-4 shadow-2xl">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Shield className="h-4 w-4 text-emerald-400" />
                  <span className="text-xs font-semibold text-white">
                    Enforced Zero-Trust Controls
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setOpenMenu(null)}
                  className="sf-btn rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="space-y-2 text-[11px]">
                <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2">
                  <span className="text-slate-400">Layer 1 · Input Sanitizer</span>
                  <span className="font-mono font-medium text-emerald-400">
                    {health?.security_gates?.sanitizer ?? "active"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2">
                  <span className="text-slate-400">Layer 2 · Default-Deny AST</span>
                  <span className="font-mono font-medium text-emerald-400">
                    {health?.security_gates?.ast_guard ?? "active"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2">
                  <span className="text-slate-400">Layer 3 · Docker Isolation</span>
                  <span
                    className={`font-mono font-medium ${
                      dockerReady ? "text-emerald-400" : "text-amber-400"
                    }`}
                  >
                    {dockerReady ? "UID 65532 · net=none" : "offline"}
                  </span>
                </div>
                <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 px-2.5 py-2 text-slate-300">
                  <div className="font-medium text-emerald-300">
                    Zero-PII LLM Guarantee
                  </div>
                  <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">
                    Raw <code className="text-slate-200">sample_rows</code> stay strictly inside
                    Docker. Gemini sees only structural types, nullability, and format hints.
                  </p>
                </div>
              </div>
            </div>
          )}

          {/* Origin-Aware Run History Dropdown */}
          {openMenu === "history" && (
            <div className="sf-popover absolute right-0 top-12 z-50 w-80 rounded-xl border border-slate-800 bg-[#0f1623] p-3.5 shadow-2xl">
              <div className="mb-2.5 flex items-center justify-between">
                <span className="text-xs font-semibold text-white">
                  Session Synthesis Runs
                </span>
                <button
                  type="button"
                  onClick={() => setOpenMenu(null)}
                  className="sf-btn rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              {runHistory.length === 0 ? (
                <p className="rounded-lg border border-dashed border-slate-800 py-6 text-center text-xs text-slate-400">
                  No custom runs recorded yet. Synthesize a connector to log telemetry here.
                </p>
              ) : (
                <div className="max-h-64 space-y-1.5 overflow-auto">
                  {runHistory.map((entry) => (
                    <button
                      key={entry.id}
                      type="button"
                      onClick={() => {
                        onRestoreRun(entry);
                        setOpenMenu(null);
                      }}
                      className="sf-btn flex w-full items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-2 text-left hover:border-slate-700 hover:bg-slate-900"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-mono text-xs font-medium text-slate-200">
                          {entry.label}
                        </div>
                        <div className="mt-0.5 text-[10px] text-slate-400">
                          {entry.timestamp} &middot; {entry.response.attempts} attempt(s)
                        </div>
                      </div>
                      <span
                        className={`ml-2 shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          entry.response.status === "verified"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : entry.response.status === "verified_with_flags"
                              ? "bg-amber-500/15 text-amber-300"
                              : "bg-rose-500/15 text-rose-300"
                        }`}
                      >
                        {entry.response.status}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Origin-Aware Mobile Navigation Drawer Popover */}
          {openMenu === "mobile" && (
            <div className="sf-popover absolute right-0 top-12 z-50 w-72 rounded-xl border border-slate-800 bg-[#0f1623] p-3.5 shadow-2xl md:hidden">
              <nav aria-label="Mobile navigation" className="flex flex-col gap-1">
                {SECTION_LINKS.map((link) => (
                  <a
                    key={link.id}
                    href={`/#${link.id}`}
                    onClick={(e) => {
                      e.preventDefault();
                      setOpenMenu(null);
                      onNavigate("/", link.id);
                    }}
                    className="sf-btn rounded-lg px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800"
                  >
                    {link.label}
                  </a>
                ))}
                <div className="my-1.5 border-t border-slate-800" />
                <a
                  href={CHECKOUT_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={() => setOpenMenu(null)}
                  className="sf-btn inline-flex items-center justify-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-semibold text-emerald-300"
                >
                  <Zap className="h-3.5 w-3.5 fill-current" />
                  <span>Upgrade to Pro ($90/mo)</span>
                </a>
                <button
                  type="button"
                  onClick={() => {
                    setOpenMenu(null);
                    onNavigate("/workbench");
                  }}
                  className="sf-btn mt-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-semibold text-slate-950"
                >
                  <Terminal className="h-3.5 w-3.5" />
                  <span>Open the Workbench</span>
                </button>
              </nav>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
