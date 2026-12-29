type DotTone = "healthy" | "warning" | "critical" | "info" | "neutral";

const STATUS_DOT_TONE: Record<string, DotTone> = {
  running_healthy: "healthy",
  running: "healthy",
  synced: "healthy",
  succeeded: "healthy",
  success: "healthy",
  healthy: "healthy",
  deploying: "info",
  queued: "info",
  starting: "info",
  rollback: "info",
  enforce: "info",
  degraded: "warning",
  pending: "warning",
  unknown: "warning",
  clamped: "warning",
  warning: "warning",
  warn: "warning",
  stale: "warning",
  failed: "critical",
  failure: "critical",
  error: "critical",
  denied: "critical",
  missing: "critical",
  unhealthy: "critical",
  critical: "critical",
  oom: "critical",
  stopped: "neutral",
  registered: "neutral",
  removed: "neutral",
  unregistered: "neutral",
  pruned: "neutral",
  disabled: "neutral",
};

const MICRO_TAGS = new Set([
  "local",
  "s3",
  "layer1",
  "layer2",
  "full",
  "drill",
  "stage",
  "live",
  "manifest",
  "override",
  "default",
]);

const DOT_CLASS: Record<DotTone, string> = {
  healthy: "bg-[var(--status-healthy)]",
  warning: "bg-[var(--status-warning)]",
  critical: "bg-[var(--status-critical)]",
  info: "bg-[var(--status-info)]",
  neutral: "bg-[var(--status-neutral)]",
};

const STATUS_TEXT_CLASS: Record<DotTone, string> = {
  healthy: "text-ink",
  warning: "text-[var(--status-warning-text)]",
  critical: "text-[var(--status-critical-text)]",
  info: "text-[#b6d3fb]",
  neutral: "text-ink-secondary",
};

const MICRO_TAG_CLASS: Record<string, string> = {
  local: "border-hairline bg-subtle text-ink-secondary",
  s3: "border-[rgba(96,165,250,0.28)] bg-[rgba(59,130,246,0.08)] text-[var(--status-info-text)]",
  layer1: "border-hairline bg-subtle text-ink-secondary",
  layer2: "border-hairline bg-subtle text-ink-secondary",
  full: "border-[rgba(96,165,250,0.25)] bg-[rgba(59,130,246,0.08)] text-[var(--status-info-text)]",
  drill: "border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] text-[var(--status-healthy-text)]",
  stage: "border-[rgba(234,179,8,0.28)] bg-[rgba(234,179,8,0.08)] text-[var(--status-warning-text)]",
  live: "border-[rgba(239,68,68,0.28)] bg-[rgba(239,68,68,0.08)] text-[var(--status-critical-text)]",
  manifest: "border-hairline bg-subtle text-ink-secondary",
  override: "border-[rgba(96,165,250,0.28)] bg-[rgba(59,130,246,0.08)] text-[var(--status-info-text)]",
  default: "border-hairline bg-canvas text-ink-muted",
};

export function StateBadge({ value }: { value: string }) {
  const key = value.toLowerCase();
  const label = value.replace(/_/g, " ");

  if (MICRO_TAGS.has(key)) {
    const tagClasses = MICRO_TAG_CLASS[key] ?? "border-hairline bg-subtle text-ink-secondary";
    return (
      <span
        className={`inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[11px] font-medium leading-none tracking-tight ${tagClasses}`}
      >
        {label}
      </span>
    );
  }

  const tone: DotTone = STATUS_DOT_TONE[key] ?? "neutral";
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md border border-hairline bg-subtle px-2 py-0.5 text-[11px] font-medium capitalize leading-4 tracking-tight ${STATUS_TEXT_CLASS[tone]}`}
    >
      <span
        className={`h-1.5 w-1.5 shrink-0 rounded-full ${DOT_CLASS[tone]}`}
        aria-hidden="true"
      />
      {label}
    </span>
  );
}
