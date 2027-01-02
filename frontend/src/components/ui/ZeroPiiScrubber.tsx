import { GripVertical } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { SegmentedTabs, type SegmentedTabItem } from "./SegmentedTabs";

export interface DemoFieldMeta {
  field_name: string;
  inferred_type: string;
  format_hints: readonly string[];
  masked?: boolean;
}

interface ZeroPiiScrubberProps {
  rawPayload: Record<string, string>;
  structuralProfile: readonly DemoFieldMeta[];
  activeField: string | null;
  onSelectField: (fieldName: string | null) => void;
}

type ScrubberViewMode = "raw" | "split" | "llm";

const MODE_TABS: readonly SegmentedTabItem<ScrubberViewMode>[] = [
  { id: "raw", label: "Raw input" },
  { id: "split", label: "Split compare" },
  { id: "llm", label: "LLM only" },
] as const;

function modeToSplit(mode: ScrubberViewMode): number {
  if (mode === "raw") return 0;
  if (mode === "llm") return 100;
  return 56;
}

function splitToMode(pct: number): ScrubberViewMode {
  if (pct <= 15) return "raw";
  if (pct >= 85) return "llm";
  return "split";
}

function describeSliderValue(pct: number): string {
  const rounded = Math.round(pct);
  if (rounded <= 15) {
    return `${rounded}% — showing full raw customer export values`;
  }
  if (rounded >= 85) {
    return `${rounded}% — showing redacted prompt structure sent to Gemini`;
  }
  return `${rounded}% — showing redacted prompt metadata on left and raw input values on right`;
}

/**
 * Interactive working-paper redaction scrubber comparing raw customer export cells
 * with the redacted metadata structure sent to Gemini. Black redaction bars occupy
 * the exact middle value column so horizontal scrubbing cuts visibly across the bars,
 * while narrow screens stack panes with `touch-action: pan-y`.
 */
export function ZeroPiiScrubber({
  rawPayload,
  structuralProfile,
  activeField,
  onSelectField,
}: ZeroPiiScrubberProps) {
  const trackRef = useRef<HTMLDivElement>(null);
  const activePointerId = useRef<number | null>(null);
  const [splitPct, setSplitPct] = useState(56);
  const [dragging, setDragging] = useState(false);
  const [instantTransition, setInstantTransition] = useState(false);
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReducedMotion(mq.matches);
    const onChange = (e: MediaQueryListEvent) => setReducedMotion(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const currentMode = splitToMode(splitPct);

  const handleModeChange = (mode: ScrubberViewMode) => {
    setInstantTransition(false);
    setSplitPct(modeToSplit(mode));
  };

  const updateFromClientX = useCallback((clientX: number) => {
    const el = trackRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = Math.min(100, Math.max(0, ((clientX - rect.left) / rect.width) * 100));
    setSplitPct(Math.round(pct));
  }, []);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== null) return;
    activePointerId.current = event.pointerId;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
    setInstantTransition(true);
    updateFromClientX(event.clientX);
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== event.pointerId) return;
    updateFromClientX(event.clientX);
  };

  const handlePointerEnd = (event: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== event.pointerId) return;
    activePointerId.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };

  const handleSliderKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    let next: number | null = null;
    if (event.key === "ArrowLeft") next = Math.max(0, splitPct - 8);
    else if (event.key === "ArrowRight") next = Math.min(100, splitPct + 8);
    else if (event.key === "PageDown") next = Math.max(0, splitPct - 20);
    else if (event.key === "PageUp") next = Math.min(100, splitPct + 20);
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = 100;

    if (next !== null) {
      event.preventDefault();
      setInstantTransition(true);
      setSplitPct(next);
    }
  };

  const transitionStyle =
    dragging || instantTransition || reducedMotion
      ? "none"
      : "clip-path 180ms var(--ease-out), transform 180ms var(--ease-out)";

  const renderDesktopRawRows = () => (
    <div className="divide-y divide-[rgba(23,25,28,0.1)] rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-white">
      {Object.entries(rawPayload).map(([key, val]) => {
        const isSelected = activeField === key;
        return (
          <button
            key={key}
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onSelectField(isSelected ? null : key);
            }}
            onPointerDown={(e) => e.stopPropagation()}
            className={`grid w-full grid-cols-[140px_1fr] items-center gap-3 px-3 py-1.5 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[#17191C] ${
              isSelected ? "bg-[#F0FDF4]" : "hover:bg-[#F6F7F5]"
            }`}
          >
            <span className="truncate font-mono text-[12px] text-[rgba(23,25,28,0.75)]">
              {key}
            </span>
            <span className="truncate text-right font-mono text-[12px] text-[#17191C]">
              {JSON.stringify(val)}
            </span>
          </button>
        );
      })}
    </div>
  );

  const renderDesktopRedactedRows = () => (
    <div className="divide-y divide-[rgba(23,25,28,0.1)] rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-white">
      {structuralProfile.map((field) => {
        const isSelected = activeField === field.field_name;
        const rawVal = rawPayload[field.field_name] ?? "";
        const barWidthPx = Math.min(180, Math.max(82, rawVal.length * 7.5));
        const shouldRedact = field.masked !== false;
        return (
          <button
            key={field.field_name}
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onSelectField(isSelected ? null : field.field_name);
            }}
            onPointerDown={(e) => e.stopPropagation()}
            className={`grid w-full grid-cols-[140px_1fr] items-center gap-3 px-3 py-1.5 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[#17191C] ${
              isSelected ? "bg-[#F0FDF4]" : "hover:bg-[#F6F7F5]"
            }`}
          >
            <span className="truncate font-mono text-[12px] font-medium text-[#17191C]">
              {field.field_name}
            </span>
            <span className="flex items-center justify-between gap-2 overflow-hidden">
              {shouldRedact ? (
                <span
                  aria-label="Withheld cell value"
                  style={{ width: `${barWidthPx}px` }}
                  className="sf-redaction-bar inline-block h-3.5 shrink-0"
                />
              ) : (
                <span className="font-mono text-[11px] text-[rgba(23,25,28,0.62)]">
                  id_ref
                </span>
              )}
              <span className="shrink-0 font-mono text-[11px] text-[rgba(23,25,28,0.68)]">
                {field.format_hints[0] ?? field.inferred_type}
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );

  const renderMobileRawRows = () => (
    <div className="divide-y divide-[rgba(23,25,28,0.1)] rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-white">
      {Object.entries(rawPayload).map(([key, val]) => {
        const isSelected = activeField === key;
        return (
          <button
            key={key}
            type="button"
            onClick={() => onSelectField(isSelected ? null : key)}
            className={`flex w-full flex-col gap-0.5 px-2.5 py-2 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[#17191C] ${
              isSelected ? "bg-[#F0FDF4]" : "hover:bg-[#F6F7F5]"
            }`}
          >
            <span className="font-mono text-[11.5px] font-medium text-[rgba(23,25,28,0.75)]">
              {key}
            </span>
            <span className="break-all font-mono text-xs text-[#17191C]">
              {JSON.stringify(val)}
            </span>
          </button>
        );
      })}
    </div>
  );

  const renderMobileRedactedRows = () => (
    <div className="divide-y divide-[rgba(23,25,28,0.1)] rounded-[2px] border border-[rgba(23,25,28,0.14)] bg-white">
      {structuralProfile.map((field) => {
        const isSelected = activeField === field.field_name;
        const rawVal = rawPayload[field.field_name] ?? "";
        const barWidthPx = Math.min(130, Math.max(68, rawVal.length * 6));
        const shouldRedact = field.masked !== false;
        return (
          <button
            key={field.field_name}
            type="button"
            onClick={() => onSelectField(isSelected ? null : field.field_name)}
            className={`flex w-full flex-col gap-1 px-2.5 py-2 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[#17191C] ${
              isSelected ? "bg-[#F0FDF4]" : "hover:bg-[#F6F7F5]"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-xs font-medium text-[#17191C]">
                {field.field_name}
              </span>
              <span className="font-mono text-[11px] text-[rgba(23,25,28,0.62)]">
                {field.format_hints[0] ?? field.inferred_type}
              </span>
            </div>
            {shouldRedact ? (
              <span
                aria-label="Withheld cell value"
                style={{ width: `${barWidthPx}px` }}
                className="sf-redaction-bar inline-block h-3.5"
              />
            ) : (
              <span className="font-mono text-[11px] text-[rgba(23,25,28,0.58)]">
                {field.inferred_type} reference only
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  return (
    <div className="flex flex-col gap-3">
      {/* Primary View Toggle Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedTabs
          items={MODE_TABS}
          value={currentMode}
          onChange={handleModeChange}
          tone="light"
          accent="slate"
          ariaLabel="Switch between raw input, split compare, and LLM redacted view"
        />

        <span className="hidden text-xs text-[rgba(23,25,28,0.62)] md:inline">
          Drag bar or use arrow keys to compare
        </span>
      </div>

      {/* Narrow Screen Stacked View (< 768px): touch-pan-y safe, no field name truncation */}
      <div className="flex flex-col gap-3 touch-pan-y md:hidden">
        {(currentMode === "raw" || currentMode === "split") && (
          <div>
            <div className="mb-1.5 flex items-center justify-between text-xs">
              <span className="font-semibold text-[#17191C]">
                1. Customer input row
              </span>
              <span className="text-[rgba(23,25,28,0.62)]">Sent to sandbox</span>
            </div>
            {renderMobileRawRows()}
          </div>
        )}

        {(currentMode === "llm" || currentMode === "split") && (
          <div>
            <div className="mb-1.5 flex items-center justify-between text-xs">
              <span className="font-semibold text-[#17191C]">
                2. What Gemini receives
              </span>
              <span className="text-[rgba(23,25,28,0.62)]">Black bars withheld</span>
            </div>
            {renderMobileRedactedRows()}
          </div>
        )}
      </div>

      {/* Desktop Side-by-Side Clipped Wipe Canvas (>= 768px) */}
      <div
        ref={trackRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        className="relative hidden min-h-[272px] touch-pan-y overflow-hidden rounded-[2px] border border-[rgba(23,25,28,0.16)] bg-[#F6F7F5] select-none md:block"
      >
        {/* Base Layer (Right): Raw customer input held in API memory & Docker stdin */}
        <div className="flex h-full flex-col justify-between p-3.5">
          <div>
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="font-semibold text-[#17191C]">
                1. Customer input row
              </span>
              <span className="text-[rgba(23,25,28,0.62)]">
                Held in API memory and Docker stdin
              </span>
            </div>
            {renderDesktopRawRows()}
          </div>

          <div className="mt-3 flex items-center justify-between border-t border-[rgba(23,25,28,0.12)] pt-2 text-[11px] text-[rgba(23,25,28,0.66)]">
            <span>Raw cells needed to verify generated transform behavior</span>
            <span className="font-medium text-[#17191C]">Withheld from Gemini</span>
          </div>
        </div>

        {/* Clipped Overlay Layer (Left): Column headers + literal black redaction bars */}
        <div
          style={{
            clipPath: `inset(0 ${100 - splitPct}% 0 0)`,
            transition: transitionStyle,
          }}
          className="absolute inset-0 flex flex-col justify-between bg-[#F6F7F5] p-3.5"
        >
          <div>
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="font-semibold text-[#17191C]">
                2. What Gemini receives
              </span>
              <span className="text-[rgba(23,25,28,0.62)]">
                Headers + regex hints
              </span>
            </div>
            {renderDesktopRedactedRows()}
          </div>

          <div className="mt-3 flex items-center justify-between border-t border-[rgba(23,25,28,0.12)] pt-2 text-[11px] text-[rgba(23,25,28,0.66)]">
            <span>Black bars mask withheld cell values</span>
            <span className="font-mono text-[#17191C]">ValueCanaryIndex active</span>
          </div>
        </div>

        {/* Interactive Divider Handle (GPU transform only, full slider semantics & focus ring) */}
        <div
          style={{
            transform: `translateX(${splitPct}%)`,
            transition: transitionStyle,
          }}
          className="pointer-events-none absolute inset-0 z-20"
        >
          <div
            role="slider"
            tabIndex={0}
            aria-label="Redaction comparison split"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(splitPct)}
            aria-valuetext={describeSliderValue(splitPct)}
            onKeyDown={handleSliderKeyDown}
            onPointerDown={(e) => {
              e.stopPropagation();
              activePointerId.current = e.pointerId;
              trackRef.current?.setPointerCapture(e.pointerId);
              setDragging(true);
              setInstantTransition(true);
            }}
            className="group pointer-events-auto relative h-full w-6 -translate-x-1/2 cursor-ew-resize rounded-[6px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#17191C]"
          >
            <div className="mx-auto h-full w-[2px] bg-[#17191C]" />
            <div className="absolute left-1/2 top-1/2 flex h-7 w-7 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-[6px] border border-[#17191C] bg-white text-[#17191C] shadow-[0_6px_16px_-4px_rgba(23,25,28,0.18)] group-focus-visible:ring-2 group-focus-visible:ring-[#17191C]">
              <GripVertical className="h-3.5 w-3.5" aria-hidden="true" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
