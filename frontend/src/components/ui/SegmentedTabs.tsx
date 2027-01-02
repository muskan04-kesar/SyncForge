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
 * Hardware-accelerated segmented control using the duplicated active-layer
 * `clip-path: inset(...)` technique with matching font weights so labels
 * never shift width or create artificial scrollbars.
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
  const [clipInset, setClipInset] = useState<string>("inset(0 100% 0 0 round 4px)");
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

      const reduced =
        typeof window !== "undefined" &&
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      setInstant(skipAnim || reduced);
      setClipInset(`inset(2px ${right}px 2px ${left}px round 4px)`);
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
      ? "border-[rgba(255,255,255,0.18)] bg-[#17191C]"
      : "border-[rgba(23,25,28,0.18)] bg-[#F6F7F5]";

  const baseTextCls =
    tone === "dark"
      ? "text-white/70 hover:text-white"
      : "text-[rgba(23,25,28,0.72)] hover:text-[#17191C]";

  const overlayBgCls =
    accent === "emerald" || tone === "dark"
      ? "bg-[#17191C] text-white"
      : "bg-white text-[#17191C]";

  const countBaseCls =
    tone === "dark"
      ? "text-white/60"
      : "text-[rgba(23,25,28,0.58)]";

  const countActiveCls =
    accent === "emerald" || tone === "dark"
      ? "text-white/80"
      : "text-[rgba(23,25,28,0.75)]";

  return (
    <div
      ref={containerRef}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      className={`relative inline-flex max-w-full items-center overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden rounded-[6px] border p-0.5 select-none ${trackCls}`}
    >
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
            className={`sf-btn relative z-10 inline-flex shrink-0 items-center gap-1.5 rounded-[4px] px-2.5 py-1 text-xs font-medium focus-visible:outline-2 focus-visible:outline-[#17191C] ${baseTextCls}`}
          >
            {item.icon}
            <span>{item.label}</span>
            {typeof item.count === "number" && (
              <span className={`font-mono text-[11px] tabular-nums ${countBaseCls}`}>
                ({item.count})
              </span>
            )}
            {item.hasDot && (
              <span
                className="h-1.5 w-1.5 rounded-full bg-[#9A3412]"
                aria-hidden="true"
              />
            )}
          </button>
        );
      })}

      <div
        aria-hidden="true"
        style={{
          clipPath: clipInset,
          transition: instant ? "none" : "clip-path 180ms var(--ease-out)",
        }}
        className={`pointer-events-none absolute inset-0 z-20 inline-flex items-center p-0.5 ${overlayBgCls}`}
      >
        {items.map((item) => (
          <div
            key={item.id}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-[4px] px-2.5 py-1 text-xs font-medium"
          >
            {item.icon}
            <span>{item.label}</span>
            {typeof item.count === "number" && (
              <span className={`font-mono text-[11px] tabular-nums ${countActiveCls}`}>
                ({item.count})
              </span>
            )}
            {item.hasDot && <span className="h-1.5 w-1.5 rounded-full bg-[#9A3412]" />}
          </div>
        ))}
      </div>
    </div>
  );
}
