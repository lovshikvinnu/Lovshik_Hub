import { useRef, type KeyboardEvent } from "react";

export interface SubTabOption<T extends string> {
  id: T;
  label: string;
}

export function SubSectionTabs<T extends string>({
  ariaLabel,
  items,
  activeId,
  onSelect,
  panelId,
}: {
  ariaLabel: string;
  items: ReadonlyArray<SubTabOption<T>>;
  activeId: T;
  onSelect: (id: T) => void;
  panelId: string;
}) {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);

  function handleKeyDown(ev: KeyboardEvent<HTMLButtonElement>, index: number) {
    let nextIndex: number | null = null;
    if (ev.key === "ArrowRight") nextIndex = (index + 1) % items.length;
    else if (ev.key === "ArrowLeft") nextIndex = (index - 1 + items.length) % items.length;
    else if (ev.key === "Home") nextIndex = 0;
    else if (ev.key === "End") nextIndex = items.length - 1;
    if (nextIndex === null) return;
    ev.preventDefault();
    onSelect(items[nextIndex].id);
    refs.current[nextIndex]?.focus();
  }

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className="inline-flex max-w-full items-center gap-0.5 overflow-x-auto rounded-md border border-hairline bg-subtle p-0.5"
    >
      {items.map((item, index) => {
        const isActive = item.id === activeId;
        return (
          <button
            key={item.id}
            id={`subtab-${item.id}`}
            ref={(el) => {
              refs.current[index] = el;
            }}
            type="button"
            role="tab"
            aria-selected={isActive}
            aria-controls={panelId}
            tabIndex={isActive ? 0 : -1}
            onClick={() => onSelect(item.id)}
            onKeyDown={(ev) => handleKeyDown(ev, index)}
            className={`whitespace-nowrap rounded px-3 py-1 text-xs font-medium transition-colors ${
              isActive
                ? "bg-surface text-ink shadow-[var(--shadow-panel)]"
                : "text-ink-secondary hover:text-ink"
            }`}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
