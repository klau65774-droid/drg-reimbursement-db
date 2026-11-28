import { useId, useRef } from "react";
import type { ReactNode } from "react";
import { ChevronDown } from "lucide-react";

interface DisclosurePanelProps {
  title: string;
  subtitle?: string;
  isOpen: boolean;
  onToggle: () => void;
  children: ReactNode;
}

export function DisclosurePanel({
  title,
  subtitle,
  isOpen,
  onToggle,
  children,
}: DisclosurePanelProps) {
  const bodyId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);

  return (
    <section
      className={`disclosure ${isOpen ? "is-open" : ""}`}
      onKeyDown={(event) => {
        if (event.key === "Escape" && isOpen) {
          event.preventDefault();
          event.stopPropagation();
          onToggle();
          triggerRef.current?.focus();
        }
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="disclosure-trigger"
        aria-expanded={isOpen}
        aria-controls={bodyId}
        onClick={onToggle}
      >
        <div className="disclosure-titles">
          <span className="disclosure-title">{title}</span>
          {subtitle ? <span className="disclosure-subtitle">{subtitle}</span> : null}
        </div>
        <ChevronDown
          className={`disclosure-chevron ${isOpen ? "is-open" : ""}`}
          size={16}
          aria-hidden="true"
        />
      </button>
      <div id={bodyId} className="disclosure-grid" hidden={!isOpen} inert={!isOpen}>
        <div className="disclosure-inner">{children}</div>
      </div>
    </section>
  );
}
