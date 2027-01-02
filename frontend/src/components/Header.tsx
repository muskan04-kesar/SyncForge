import { History, Menu, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { RunHistoryEntry } from "../types/syncforge";

export type AppRoute =
  | "/"
  | "/workbench"
  | "/privacy"
  | "/terms"
  | "/security"
  | "/data-retention";

interface HeaderProps {
  activeRoute: AppRoute;
  runHistory: RunHistoryEntry[];
  onNavigate: (route: AppRoute, sectionId?: string) => void;
  onRestoreRun: (entry: RunHistoryEntry) => void;
}

const SECTION_LINKS = [
  { id: "pipeline", label: "Pipeline" },
  { id: "data-boundary", label: "Data boundary" },
  { id: "pilot", label: "Pilot" },
] as const;

export function Header({
  activeRoute,
  runHistory,
  onNavigate,
  onRestoreRun,
}: HeaderProps) {
  const [openMenu, setOpenMenu] = useState<"history" | "mobile" | null>(null);
  const menuContainerRef = useRef<HTMLDivElement>(null);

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
    <header className="relative z-40 border-b border-[rgba(23,25,28,0.14)] bg-[#F6F7F5] text-[#17191C]">
      <div className="mx-auto flex h-14 max-w-[1360px] items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
        {/* Left: Brand Lockup + Tagline + Section Links */}
        <div className="flex min-w-0 items-center gap-5 lg:gap-7">
          <button
            type="button"
            onClick={() => {
              setOpenMenu(null);
              onNavigate("/");
            }}
            className="sf-btn flex shrink-0 items-center gap-2.5 rounded-[6px] py-1 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
          >
            {/* Redaction-bar audit sheet mark */}
            <svg
              viewBox="0 0 28 28"
              fill="none"
              className="h-6 w-6 shrink-0"
              aria-hidden="true"
            >
              <rect
                x="1.5"
                y="1.5"
                width="25"
                height="25"
                rx="2"
                fill="#FFFFFF"
                stroke="#17191C"
                strokeWidth="1.5"
              />
              <rect x="5" y="6" width="9" height="1.8" fill="#17191C" fillOpacity="0.35" />
              <rect x="5" y="11" width="18" height="4" fill="#0A0A0A" />
              <rect x="5" y="17.8" width="8" height="1.8" fill="#17191C" fillOpacity="0.35" />
              <path
                d="M16.5 20.5L19 22.8L23.5 18"
                stroke="#166534"
                strokeWidth="2"
                strokeLinecap="square"
              />
            </svg>

            <div className="flex items-baseline gap-2.5">
              <span className="text-[15px] font-semibold tracking-tight text-[#17191C]">
                SyncForge
              </span>
              <span className="hidden text-xs text-[rgba(23,25,28,0.62)] xl:inline">
                {activeRoute === "/workbench"
                  ? "Workbench"
                  : "Verified transforms from CSV and JSON exports"}
              </span>
            </div>
          </button>

          {activeRoute !== "/workbench" && (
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
                  className="sf-btn whitespace-nowrap rounded-[6px] px-2.5 py-1.5 text-[13px] font-medium text-[rgba(23,25,28,0.72)] hover:bg-black/[0.04] hover:text-[#17191C] focus-visible:outline-2 focus-visible:outline-[#17191C]"
                >
                  {link.label}
                </a>
              ))}
            </nav>
          )}
        </div>

        {/* Right: Single Primary Action or Workbench Return */}
        <div ref={menuContainerRef} className="relative flex shrink-0 items-center gap-2.5">
          {activeRoute === "/workbench" && runHistory.length > 0 && (
            <button
              type="button"
              aria-expanded={openMenu === "history"}
              onClick={() =>
                setOpenMenu((prev) => (prev === "history" ? null : "history"))
              }
              className="sf-btn inline-flex items-center gap-1.5 rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white px-2.5 py-1.5 text-[13px] font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.38)] focus-visible:outline-2 focus-visible:outline-[#17191C]"
            >
              <History className="h-3.5 w-3.5 text-[rgba(23,25,28,0.7)]" />
              <span>History ({runHistory.length})</span>
            </button>
          )}

          {activeRoute === "/workbench" ? (
            <button
              type="button"
              onClick={() => {
                setOpenMenu(null);
                onNavigate("/");
              }}
              className="sf-btn rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white px-3 py-1.5 text-[13px] font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.38)] focus-visible:outline-2 focus-visible:outline-[#17191C]"
            >
              Overview
            </button>
          ) : (
            <button
              type="button"
              onClick={() => {
                setOpenMenu(null);
                onNavigate("/workbench");
              }}
              className="sf-btn rounded-[6px] bg-[#17191C] px-3.5 py-1.5 text-[13px] font-medium text-white hover:bg-black focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
            >
              Try a sample export
            </button>
          )}

          {activeRoute !== "/workbench" && (
            <button
              type="button"
              aria-label={openMenu === "mobile" ? "Close navigation menu" : "Open navigation menu"}
              aria-expanded={openMenu === "mobile"}
              onClick={() =>
                setOpenMenu((prev) => (prev === "mobile" ? null : "mobile"))
              }
              className="sf-btn inline-flex items-center justify-center rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white p-1.5 text-[#17191C] md:hidden focus-visible:outline-2 focus-visible:outline-[#17191C]"
            >
              {openMenu === "mobile" ? (
                <X className="h-4 w-4" />
              ) : (
                <Menu className="h-4 w-4" />
              )}
            </button>
          )}

          {openMenu === "history" && (
            <div className="sf-popover absolute right-0 top-11 z-50 w-76 rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white p-3">
              <div className="mb-2 flex items-center justify-between border-b border-[rgba(23,25,28,0.12)] pb-2">
                <span className="text-xs font-semibold text-[#17191C]">
                  Session runs
                </span>
                <button
                  type="button"
                  onClick={() => setOpenMenu(null)}
                  className="sf-btn rounded p-0.5 text-[rgba(23,25,28,0.6)] hover:text-[#17191C]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="max-h-60 space-y-1.5 overflow-y-auto">
                {runHistory.map((entry) => (
                  <button
                    key={entry.id}
                    type="button"
                    onClick={() => {
                      onRestoreRun(entry);
                      setOpenMenu(null);
                    }}
                    className="sf-btn flex w-full items-center justify-between rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-[#F6F7F5] px-2.5 py-2 text-left hover:bg-white"
                  >
                    <div className="min-w-0">
                      <div className="truncate font-mono text-xs text-[#17191C]">
                        {entry.label}
                      </div>
                      <div className="mt-0.5 text-[11px] text-[rgba(23,25,28,0.62)] tabular-nums">
                        {entry.timestamp}, {entry.response.attempts} attempt(s)
                      </div>
                    </div>
                    <span
                      className={`ml-2 shrink-0 rounded-[2px] border px-1.5 py-0.5 text-[11px] font-medium ${
                        entry.response.status === "verified"
                          ? "border-[#166534] text-[#166534]"
                          : "border-[#9A3412] text-[#9A3412]"
                      }`}
                    >
                      {entry.response.status === "verified"
                        ? "Verified"
                        : entry.response.status === "verified_with_flags"
                          ? "Needs review"
                          : "Failed"}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {openMenu === "mobile" && (
            <div className="sf-popover absolute right-0 top-11 z-50 w-64 rounded-[6px] border border-[rgba(23,25,28,0.2)] bg-white p-3 md:hidden">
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
                    className="sf-btn rounded-[6px] px-2.5 py-2 text-sm font-medium text-[#17191C] hover:bg-[#F6F7F5]"
                  >
                    {link.label}
                  </a>
                ))}
                <button
                  type="button"
                  onClick={() => {
                    setOpenMenu(null);
                    onNavigate("/workbench");
                  }}
                  className="sf-btn mt-1 rounded-[6px] bg-[#17191C] px-3 py-2 text-sm font-medium text-white"
                >
                  Try a sample export
                </button>
              </nav>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
