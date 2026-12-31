import { Eye, EyeOff, GripVertical } from "lucide-react";
import { useCallback, useRef, useState } from "react";

export interface DemoFieldMeta {
  field_name: string;
  inferred_type: string;
  format_hints: readonly string[];
}

interface ZeroPiiScrubberProps {
  rawPayload: Record<string, string>;
  structuralProfile: readonly DemoFieldMeta[];
  activeField: string | null;
  onSelectField: (fieldName: string | null) => void;
}

const PII_KEYS = new Set(["customer_email", "billing_contact", "gross_amt_str"]);

/**
 * Interactive `clip-path: inset(...)` Zero-PII comparison slider using pointer capture
 * and multi-touch guard, letting users scrub directly between raw NetSuite PII JSON
 * and the sanitized `<untrusted_structural_profile>` sent to the LLM.
 */
export function ZeroPiiScrubber({
  rawPayload,
  structuralProfile,
  activeField,
  onSelectField,
}: ZeroPiiScrubberProps) {
  const trackRef = useRef<HTMLDivElement>(null);
  const activePointerId = useRef<number | null>(null);
  const [splitPct, setSplitPct] = useState(52);
  const [dragging, setDragging] = useState(false);

  const updateFromClientX = useCallback((clientX: number) => {
    const el = trackRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = Math.min(96, Math.max(4, ((clientX - rect.left) / rect.width) * 100));
    setSplitPct(Math.round(pct * 10) / 10);
  }, []);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== null) return; // Ignore secondary touch points
    activePointerId.current = event.pointerId;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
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
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      setSplitPct((prev) => Math.max(4, prev - 6));
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      setSplitPct((prev) => Math.min(96, prev + 6));
    }
  };

  const transitionStyle = dragging
    ? "none"
    : "clip-path 180ms var(--ease-out), transform 180ms var(--ease-out)";

  return (
    <div className="flex flex-col gap-3">
      {/* Quick View Snap Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setSplitPct(8)}
            className={`sf-btn inline-flex items-center gap-1 rounded-md border px-2 py-1 font-medium ${
              splitPct < 20
                ? "border-amber-300 bg-amber-50 text-amber-800"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
            }`}
          >
            <Eye className="h-3 w-3" />
            Raw Customer JSON
          </button>
          <button
            type="button"
            onClick={() => setSplitPct(52)}
            className={`sf-btn rounded-md border px-2 py-1 font-medium ${
              splitPct >= 20 && splitPct <= 80
                ? "border-slate-900 bg-slate-900 text-white"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
            }`}
          >
            50 / 50 Scrub
          </button>
          <button
            type="button"
            onClick={() => setSplitPct(92)}
            className={`sf-btn inline-flex items-center gap-1 rounded-md border px-2 py-1 font-medium ${
              splitPct > 80
                ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
            }`}
          >
            <EyeOff className="h-3 w-3" />
            LLM Sees (Zero PII)
          </button>
        </div>

        <span className="font-mono text-[10px] text-slate-500">
          Drag divider or click a field
        </span>
      </div>

      {/* Clipped Comparison Canvas */}
      <div
        ref={trackRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        className="relative min-h-[296px] touch-none overflow-hidden rounded-xl border border-slate-800 bg-[#090d16] select-none"
      >
        {/* Underlying Layer (Right Side): Raw NetSuite JSON staying inside Control Plane */}
        <div className="flex h-full flex-col justify-between p-4 font-mono text-xs leading-relaxed text-slate-200">
          <div className="mb-2 flex items-center justify-between text-[10px] uppercase tracking-wider">
            <span className="text-slate-500">Raw Export (Docker Verifier Only)</span>
            <span className="rounded border border-amber-400/30 bg-amber-500/10 px-1.5 py-0.5 font-semibold text-amber-300">
              Local PII Kept In-Memory
            </span>
          </div>

          <div className="space-y-1">
            <div className="text-slate-500">{"{"}</div>
            {Object.entries(rawPayload).map(([key, val], idx, arr) => {
              const isPii = PII_KEYS.has(key);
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
                  className={`flex w-full items-center justify-between gap-2 rounded px-2 py-1 text-left transition-colors duration-150 ${
                    isSelected
                      ? "bg-emerald-500/15 ring-1 ring-emerald-400/40"
                      : isPii
                        ? "bg-amber-500/[0.08] hover:bg-amber-500/15"
                        : "hover:bg-white/[0.04]"
                  }`}
                >
                  <span className="truncate">
                    <span className="text-sky-300">"{key}"</span>
                    <span className="text-slate-400">: </span>
                    <span className="text-amber-300">{JSON.stringify(val)}</span>
                    {idx < arr.length - 1 ? "," : ""}
                  </span>
                  {isPii && (
                    <span className="shrink-0 text-[10px] text-amber-400/90">PII</span>
                  )}
                </button>
              );
            })}
            <div className="text-slate-500">{"}"}</div>
          </div>

          <div className="mt-3 flex items-center justify-between border-t border-slate-800/90 pt-2.5 text-[10px] text-slate-400">
            <span>Payload stays strictly on host / Docker stdin</span>
            <span className="text-amber-300">Never reaches LLM</span>
          </div>
        </div>

        {/* Clipped Overlay Layer (Left Side): Structural Metadata Only */}
        <div
          style={{
            clipPath: `inset(0 ${100 - splitPct}% 0 0)`,
            transition: transitionStyle,
          }}
          className="absolute inset-0 flex flex-col justify-between bg-[#0f172a] p-4 font-mono text-xs leading-relaxed text-slate-100"
        >
          <div className="mb-2 flex items-center justify-between text-[10px] uppercase tracking-wider">
            <span className="font-semibold text-emerald-400">
              &lt;untrusted_structural_profile&gt;
            </span>
            <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-semibold text-emerald-300">
              0 Raw PII Values
            </span>
          </div>

          <div className="space-y-1.5">
            {structuralProfile.map((field) => {
              const isSelected = activeField === field.field_name;
              return (
                <div
                  key={field.field_name}
                  className={`flex items-center justify-between gap-2 rounded border px-2 py-1 ${
                    isSelected
                      ? "border-emerald-400/50 bg-emerald-500/15"
                      : "border-slate-800 bg-slate-900/80"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="truncate font-semibold text-emerald-300">
                      {field.field_name}
                    </span>
                    <span className="text-[10px] text-slate-400">
                      {field.inferred_type}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    {field.format_hints.slice(0, 1).map((hint) => (
                      <span
                        key={hint}
                        className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300"
                      >
                        {hint}
                      </span>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="mt-3 flex items-center justify-between border-t border-slate-800 pt-2.5 text-[10px] text-slate-400">
            <span>Only structural types &amp; format hints sent</span>
            <span className="text-emerald-400">raw_values_sent: 0</span>
          </div>
        </div>

        {/* Interactive Scrubber Divider Handle (GPU transform only) */}
        <div
          style={{
            transform: `translateX(${splitPct}%)`,
            transition: dragging ? "none" : "transform 180ms var(--ease-out)",
          }}
          className="pointer-events-none absolute inset-0 z-20"
        >
          <div
            role="slider"
            tabIndex={0}
            aria-label="Scrub between Zero-PII structural profile and raw customer export"
            aria-valuemin={4}
            aria-valuemax={96}
            aria-valuenow={Math.round(splitPct)}
            onKeyDown={handleSliderKeyDown}
            className="group pointer-events-auto relative h-full w-4 -translate-x-1/2 cursor-ew-resize focus-visible:outline-none"
          >
            <div className="mx-auto h-full w-0.5 bg-emerald-400 shadow-[0_0_10px_rgba(16,185,129,0.65)]" />
            <div className="absolute left-1/2 top-1/2 flex h-7 w-7 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-emerald-300 bg-[#090d16] text-emerald-300 shadow-lg group-focus-visible:ring-2 group-focus-visible:ring-emerald-400">
              <GripVertical className="h-3.5 w-3.5" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
