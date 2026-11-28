import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

export interface TabDefinition<T extends string> {
  id: T;
  label: string;
  icon: ReactNode;
}

interface TabNavigationProps<T extends string> {
  tabs: TabDefinition<T>[];
  activeTab: T;
  onSelect: (tab: T) => void;
}

export function TabNavigation<T extends string>({
  tabs,
  activeTab,
  onSelect,
}: TabNavigationProps<T>) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const btnRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [indicator, setIndicator] = useState<{
    x: number;
    y: number;
    w: number;
    h: number;
    ready: boolean;
  }>({ x: 0, y: 0, w: 0, h: 0, ready: false });

  const measure = useCallback(() => {
    const container = containerRef.current;
    const activeBtn = btnRefs.current[activeTab];
    if (!container || !activeBtn) return;
    const cRect = container.getBoundingClientRect();
    const bRect = activeBtn.getBoundingClientRect();
    setIndicator({
      x: Math.round((bRect.left - cRect.left) * 10) / 10,
      y: Math.round((bRect.top - cRect.top) * 10) / 10,
      w: Math.round(bRect.width * 10) / 10,
      h: Math.round(bRect.height * 10) / 10,
      ready: true,
    });
  }, [activeTab]);

  useLayoutEffect(() => {
    measure();
  }, [measure, tabs]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const ro = new ResizeObserver(() => measure());
    ro.observe(container);
    return () => ro.disconnect();
  }, [measure]);

  const handleKeyDown = (event: React.KeyboardEvent, idx: number) => {
    let nextIdx = idx;
    if (event.key === "ArrowRight") {
      nextIdx = (idx + 1) % tabs.length;
    } else if (event.key === "ArrowLeft") {
      nextIdx = (idx - 1 + tabs.length) % tabs.length;
    } else if (event.key === "Home") {
      nextIdx = 0;
    } else if (event.key === "End") {
      nextIdx = tabs.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const nextTab = tabs[nextIdx];
    onSelect(nextTab.id);
    btnRefs.current[nextTab.id]?.focus();
  };

  return (
    <div
      ref={containerRef}
      role="tablist"
      aria-label="DRG Workbench Views"
      className="tab-rail"
    >
      <div
        aria-hidden="true"
        className={`tab-glider ${indicator.ready ? "is-ready" : ""}`}
        style={{
          width: `${indicator.w}px`,
          height: `${indicator.h}px`,
          transform: `translate3d(${indicator.x}px, ${indicator.y}px, 0)`,
        }}
      />
      {tabs.map((tab, idx) => {
        const selected = tab.id === activeTab;
        return (
          <button
            key={tab.id}
            ref={(el) => {
              btnRefs.current[tab.id] = el;
            }}
            type="button"
            role="tab"
            id={`tab-${tab.id}`}
            aria-selected={selected}
            aria-controls={`panel-${tab.id}`}
            tabIndex={selected ? 0 : -1}
            className={`tab-btn ${selected ? "is-active" : ""}`}
            onClick={() => onSelect(tab.id)}
            onKeyDown={(e) => handleKeyDown(e, idx)}
          >
            <span className="tab-icon">{tab.icon}</span>
            <span className="tab-label">{tab.label}</span>
          </button>
        );
      })}
    </div>
  );
}
