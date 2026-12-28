const BADGE_STYLES: Record<string, string> = {
  running_healthy: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  running: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  synced: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  succeeded: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  success: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  deploying: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  queued: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  degraded: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  pending: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  unknown: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  failed: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  failure: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  error: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  denied: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  stopped: "bg-slate-700/40 text-slate-300 border-slate-600/50",
  registered: "bg-slate-700/40 text-slate-300 border-slate-600/50",
  removed: "bg-slate-700/40 text-slate-400 border-slate-700",
  unregistered: "bg-slate-800 text-slate-400 border-slate-700",
  clamped: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  missing: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  override: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  manifest: "bg-slate-700/40 text-slate-300 border-slate-600/50",
  default: "bg-slate-800 text-slate-400 border-slate-700",
  rollback: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  healthy: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  unhealthy: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  starting: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  warning: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  critical: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  enforce: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  warn: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  oom: "bg-rose-500/20 text-rose-200 border-rose-500/40",
  pruned: "bg-slate-700/40 text-slate-400 border-slate-600/50",
  layer1: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  layer2: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  full: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
  drill: "bg-emerald-500/10 text-emerald-300 border-emerald-500/30",
  stage: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  live: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  stale: "bg-amber-500/15 text-amber-300 border-amber-500/30",
};

export function StateBadge({ value }: { value: string }) {
  const key = value.toLowerCase();
  const classes = BADGE_STYLES[key] ?? "bg-slate-800 text-slate-300 border-slate-700";
  const label = value.replace(/_/g, " ");
  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium capitalize tracking-tight ${classes}`}
    >
      {label}
    </span>
  );
}
