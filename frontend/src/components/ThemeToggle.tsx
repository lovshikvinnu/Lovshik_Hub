import { useRef, type KeyboardEvent } from "react";
import { Monitor, Moon, Sun } from "lucide-react";
import { useTheme, type ThemePreference } from "../theme/ThemeContext";

const OPTIONS: ReadonlyArray<{
  value: ThemePreference;
  label: string;
  icon: typeof Sun;
}> = [
  { value: "system", label: "System", icon: Monitor },
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
];

export function ThemeToggle({ compact = false }: { compact?: boolean }) {
  const { preference, setPreference } = useTheme();
  const btnRefs = useRef<Array<HTMLButtonElement | null>>([]);

  function handleKeyDown(ev: KeyboardEvent<HTMLButtonElement>, index: number) {
    let nextIdx: number | null = null;
    if (ev.key === "ArrowRight" || ev.key === "ArrowDown") {
      nextIdx = (index + 1) % OPTIONS.length;
    } else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") {
      nextIdx = (index - 1 + OPTIONS.length) % OPTIONS.length;
    } else if (ev.key === "Home") {
      nextIdx = 0;
    } else if (ev.key === "End") {
      nextIdx = OPTIONS.length - 1;
    }
    if (nextIdx === null) return;
    ev.preventDefault();
    setPreference(OPTIONS[nextIdx].value);
    btnRefs.current[nextIdx]?.focus();
  }

  return (
    <div
      role="radiogroup"
      aria-label="Color theme"
      className="inline-flex items-center rounded-md border border-hairline bg-canvas p-0.5"
    >
      {OPTIONS.map((opt, idx) => {
        const Icon = opt.icon;
        const checked = preference === opt.value;
        return (
          <button
            key={opt.value}
            ref={(el) => {
              btnRefs.current[idx] = el;
            }}
            type="button"
            role="radio"
            aria-checked={checked}
            aria-label={opt.label}
            tabIndex={checked ? 0 : -1}
            title={`${opt.label} theme`}
            onClick={() => setPreference(opt.value)}
            onKeyDown={(ev) => handleKeyDown(ev, idx)}
            className={`inline-flex items-center justify-center gap-1 rounded px-2 py-1 text-[11px] font-medium transition-colors duration-150 ${
              checked
                ? "bg-subtle text-ink"
                : "text-ink-muted hover:text-ink-secondary"
            }`}
          >
            <Icon className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            {!compact && <span>{opt.label}</span>}
          </button>
        );
      })}
    </div>
  );
}
