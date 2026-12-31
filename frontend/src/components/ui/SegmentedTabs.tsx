import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

export interface SegmentedTabItem<T extends string> {
  id: T;
  label: string;
  count?: number;
  hasDot?: boolean;
  icon?: ReactNode;
}

interface SegmentedTabsProps<T extends string> {
  items: readonly SegmentedTabItem<T>[];
  value: T;
  onChange: (id: T) => void;
  tone?: "light" | "dark";
  accent?: "slate" | "emerald";
  ariaLabel?: string;
}

/**
 * Hardware-accelerated segmented control using Emil Kowalski's duplicated active-layer
 * `clip-path: inset(...)` technique for crisp single-surface color transitions.
 * Skips animation immediately on keyboard-triggered changes.
 */
export function SegmentedTabs<T extends string>({
  items,
  value,
  onChange,
  tone = "light",
  accent = "slate",
  ariaLabel = "View tabs",
}: SegmentedTabsProps<T>) {
  const containerRef = useRef<HTMLDivElement>(null);
  const buttonRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [clipInset, setClipInset] = useState<string>("inset(0 100% 0 0 round 7px)");
  const [instant, setInstant] = useState(true);

  const measureClip = useCallback(
    (skipAnim: boolean) => {
      const container = containerRef.current;
      const activeBtn = buttonRefs.current[value];
      if (!container || !activeBtn) return;

      const totalW = container.offsetWidth;
      if (totalW <= 0) return;

      const left = activeBtn.offsetLeft;
      const right = Math.max(0, totalW - (left + activeBtn.offsetWidth));

      setInstant(skipAnim);
      setClipInset(`inset(2px ${right}px 2px ${left}px round 7px)`);
    },
    [value]
  );

  useLayoutEffect(() => {
    measureClip(false);
  }, [measureClip, items]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => measureClip(true));
    observer.observe(container);
    return () => observer.disconnect();
  }, [measureClip]);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const idx = items.findIndex((item) => item.id === value);
    if (idx === -1) return;
    let nextIdx = -1;
    if (event.key === "ArrowRight") {
      nextIdx = (idx + 1) % items.length;
    } else if (event.key === "ArrowLeft") {
      nextIdx = (idx - 1 + items.length) % items.length;
    } else if (event.key === "Home") {
      nextIdx = 0;
    } else if (event.key === "End") {
      nextIdx = items.length - 1;
    }
    if (nextIdx >= 0) {
      event.preventDefault();
      const targetItem = items[nextIdx];
      setInstant(true);
      onChange(targetItem.id);
      buttonRefs.current[targetItem.id]?.focus();
    }
  };

  const trackCls =
    tone === "dark"
      ? "border-slate-800 bg-slate-900/90"
      : "border-slate-200 bg-slate-100/90";

  const baseTextCls =
    tone === "dark"
      ? "text-slate-400 hover:text-slate-200"
      : "text-slate-600 hover:text-slate-900";

  const overlayBgCls =
    accent === "emerald"
      ? "bg-emerald-500 text-slate-950"
      : tone === "dark"
        ? "bg-slate-800 text-white"
        : "bg-white text-slate-900 shadow-xs";

  const countBaseCls =
    tone === "dark"
      ? "bg-slate-800/80 text-slate-400"
      : "bg-slate-200/80 text-slate-600";

  const countActiveCls =
    accent === "emerald"
      ? "bg-slate-950/15 text-slate-950"
      : tone === "dark"
        ? "bg-slate-700 text-slate-100"
        : "bg-slate-100 text-slate-800";

  return (
    <div
      ref={containerRef}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      className={`relative inline-flex max-w-full items-center overflow-x-auto rounded-[9px] border p-0.5 select-none ${trackCls}`}
    >
      {/* Interactive Base Track */}
      {items.map((item) => {
        const isActive = item.id === value;
        return (
          <button
            key={item.id}
            ref={(el) => {
              buttonRefs.current[item.id] = el;
            }}
            type="button"
            role="tab"
            aria-selected={isActive}
            tabIndex={isActive ? 0 : -1}
            onClick={() => {
              setInstant(false);
              onChange(item.id);
            }}
            className={`sf-btn relative z-10 inline-flex shrink-0 items-center gap-1.5 rounded-[7px] px-2.5 py-1 text-xs font-medium focus-visible:outline-2 focus-visible:outline-emerald-500 ${baseTextCls}`}
          >
            {item.icon}
            <span>{item.label}</span>
            {typeof item.count === "number" && (
              <span
                className={`rounded px-1 py-0.2 font-mono text-[10px] tabular-nums ${countBaseCls}`}
              >
                {item.count}
              </span>
            )}
            {item.hasDot && (
              <span className="h-1.5 w-1.5 rounded-full bg-rose-500" aria-hidden="true" />
            )}
          </button>
        );
      })}

      {/* Clipped Duplicated Active Layer for Seamless Color Mask Transition */}
      <div
        aria-hidden="true"
        style={{
          clipPath: clipInset,
          transition: instant ? "none" : "clip-path 190ms var(--ease-out)",
        }}
        className={`pointer-events-none absolute inset-0 z-20 inline-flex items-center p-0.5 ${overlayBgCls}`}
      >
        {items.map((item) => (
          <div
            key={item.id}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-[7px] px-2.5 py-1 text-xs font-semibold"
          >
            {item.icon}
            <span>{item.label}</span>
            {typeof item.count === "number" && (
              <span
                className={`rounded px-1 py-0.2 font-mono text-[10px] tabular-nums ${countActiveCls}`}
              >
                {item.count}
              </span>
            )}
            {item.hasDot && (
              <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
