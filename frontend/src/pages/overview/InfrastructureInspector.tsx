import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, X } from "lucide-react";
import { HealthPill } from "./HealthPill";
import type { InfrastructureComponent } from "./overviewHealth";

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

function getFocusable(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => !el.hasAttribute("disabled") && el.getAttribute("aria-hidden") !== "true",
  );
}

export function InfrastructureInspector({
  component,
  onClose,
}: {
  component: InfrastructureComponent | null;
  onClose: () => void;
}) {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const restoreTargetRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (component) {
      restoreTargetRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      closeBtnRef.current?.focus();
    } else if (restoreTargetRef.current) {
      restoreTargetRef.current.focus();
      restoreTargetRef.current = null;
    }
  }, [component]);

  useEffect(() => {
    if (!component) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        onClose();
        return;
      }
      if (ev.key !== "Tab" || !panelRef.current) return;
      const items = getFocusable(panelRef.current);
      if (items.length === 0) {
        ev.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (ev.shiftKey) {
        if (active === first || !panelRef.current.contains(active)) {
          ev.preventDefault();
          last.focus();
        }
      } else if (active === last || !panelRef.current.contains(active)) {
        ev.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [component, onClose]);

  if (!component) return null;

  return (
    <div
      className="fixed inset-0 z-50 !mt-0 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-labelledby="infra-inspector-title"
      data-testid="infrastructure-inspector"
    >
      <div
        className="fixed inset-0 bg-[var(--scrim)]"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        ref={panelRef}
        className="relative z-10 flex h-full w-full flex-col border-strong bg-surface shadow-[var(--shadow-elevated)] md:w-[400px] md:border-l"
      >
        <div className="flex items-start justify-between gap-3 border-b border-hairline px-5 py-4">
          <div className="min-w-0">
            <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
              Component Inspector
            </div>
            <h2
              id="infra-inspector-title"
              className="mt-1 text-base font-semibold tracking-[-0.015em] text-ink"
            >
              {component.name}
            </h2>
            <p className="mt-0.5 text-xs text-ink-secondary">{component.role}</p>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            aria-label="Close inspector"
            className="rounded-md p-1.5 text-ink-muted transition-colors duration-150 hover:bg-subtle hover:text-ink"
          >
            <X className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto px-5 py-5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <HealthPill label={component.statusLabel} tone={component.tone} />
            <span className="font-mono text-[11px] text-ink-muted tabular-nums">
              {component.provenanceLabel}
            </span>
          </div>

          <p className="leading-5 text-ink-secondary">{component.summary}</p>

          <div className="overflow-hidden rounded-md border border-hairline">
            <div className="border-b border-hairline bg-subtle px-3.5 py-2 text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
              Snapshot Details
            </div>
            <dl className="divide-y divide-hairline bg-canvas/40">
              {component.details.map((row) => (
                <div key={row.label} className="grid grid-cols-[130px_1fr] gap-3 px-3.5 py-2.5">
                  <dt className="text-[11px] text-ink-muted">{row.label}</dt>
                  <dd
                    className={`min-w-0 break-words text-right text-[11px] text-ink ${
                      row.mono ? "font-mono tabular-nums" : ""
                    }`}
                  >
                    {row.value}
                  </dd>
                </div>
              ))}
            </dl>
          </div>

          <p className="text-[11px] leading-4 text-ink-muted">
            Read-only view from already loaded telemetry. Opening this inspector does not trigger any
            backend request or operation.
          </p>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-hairline bg-subtle px-5 py-3">
          <button type="button" onClick={onClose} className="ui-btn-secondary">
            Close
          </button>
          <Link
            to={component.linkTo}
            onClick={onClose}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-accent-text transition-colors hover:text-ink"
          >
            {component.linkLabel}
            <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
          </Link>
        </div>
      </div>
    </div>
  );
}
