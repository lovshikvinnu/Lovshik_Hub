import type { HealthTone } from "./overviewHealth";

const DOT_CLASS: Record<HealthTone, string> = {
  healthy: "bg-[var(--status-healthy)]",
  warning: "bg-[var(--status-warning)]",
  critical: "bg-[var(--status-critical)]",
  unknown: "bg-[var(--status-warning)]",
  neutral: "bg-[var(--status-neutral)]",
};

const TEXT_CLASS: Record<HealthTone, string> = {
  healthy: "text-ink",
  warning: "text-[var(--status-warning-text)]",
  critical: "text-[var(--status-critical-text)]",
  unknown: "text-[var(--status-warning-text)]",
  neutral: "text-ink-secondary",
};

export function HealthPill({ label, tone }: { label: string; tone: HealthTone }) {
  return (
    <span
      data-tone={tone}
      className={`inline-flex items-center gap-1.5 rounded-md border border-hairline bg-subtle px-2 py-0.5 text-[11px] font-medium leading-4 tracking-tight ${TEXT_CLASS[tone]}`}
    >
      <span
        className={`h-1.5 w-1.5 shrink-0 rounded-full ${DOT_CLASS[tone]}`}
        aria-hidden="true"
      />
      {label}
    </span>
  );
}

export function HealthDot({ tone }: { tone: HealthTone }) {
  return (
    <span
      data-tone={tone}
      className={`h-2 w-2 shrink-0 rounded-full ${DOT_CLASS[tone]}`}
      aria-hidden="true"
    />
  );
}
