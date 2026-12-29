import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Archive, ServerOff } from "lucide-react";
import { observabilityApi } from "../api/endpoints";

const STALE_BACKUP_MS = 48 * 60 * 60 * 1000;

function formatGiB(bytes: number): string {
  return (bytes / (1024 * 1024 * 1024)).toFixed(1);
}

function getBackupBadgeState(
  backups: { last_succeeded_at: string | null; failed_24h: number } | null | undefined,
): "failed" | "stale" | "ok" | null {
  if (!backups) return null;
  if (backups.failed_24h > 0) return "failed";
  if (!backups.last_succeeded_at) return "stale";
  const ageMs = Date.now() - new Date(backups.last_succeeded_at).getTime();
  if (Number.isNaN(ageMs) || ageMs > STALE_BACKUP_MS) return "stale";
  return "ok";
}

export function HostTelemetryBar() {
  const query = useQuery({
    queryKey: ["system-status"],
    queryFn: () => observabilityApi.getSystemStatus(),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });

  const data = query.data;
  if (!data) {
    return null;
  }

  if (!data.agent_reachable) {
    return (
      <Link
        to="/system"
        className="flex min-h-10 items-center justify-between gap-3 border-b border-hairline border-l-2 border-l-[var(--status-warning)] bg-surface px-4 py-1.5 text-xs text-[var(--status-warning-text)] transition-colors hover:bg-subtle lg:px-6"
      >
        <span className="inline-flex items-center gap-2 font-medium">
          <ServerOff className="h-3.5 w-3.5 shrink-0 text-[var(--status-warning)]" strokeWidth={1.75} />
          Agent Offline (Degraded)
        </span>
        <span className="text-[11px] text-ink-secondary">View system status →</span>
      </Link>
    );
  }

  const rootDisk = data.host?.disks.find((d) => d.mount === "/");
  const hasCritical = data.warnings.some((w) => w.severity === "critical");
  const warnCount = data.warnings.length;
  const backupState = getBackupBadgeState(data.backups);

  return (
    <div className="flex min-h-10 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-hairline bg-surface px-4 py-1.5 text-[11px] text-ink-secondary lg:px-6">
      <Link
        to="/system"
        className="flex flex-wrap items-center gap-y-1 transition-colors hover:text-ink"
      >
        <span className="inline-flex items-center gap-1.5 pr-3 tabular-nums">
          <span className="uppercase tracking-[0.05em] text-ink-muted">CPU</span>
          <span className="font-mono text-ink">
            {data.host?.cpu_percent !== null && data.host?.cpu_percent !== undefined
              ? `${data.host.cpu_percent.toFixed(1)}%`
              : "—"}
          </span>
        </span>
        {data.host && (
          <span className="inline-flex items-center gap-1.5 border-l border-hairline px-3 tabular-nums">
            <span className="uppercase tracking-[0.05em] text-ink-muted">RAM</span>
            <span className="font-mono text-ink">
              {formatGiB(data.host.memory.available_bytes)} / {formatGiB(data.host.memory.total_bytes)} GiB
            </span>
          </span>
        )}
        {rootDisk && (
          <span className="inline-flex items-center gap-1.5 border-l border-hairline pl-3 tabular-nums">
            <span className="uppercase tracking-[0.05em] text-ink-muted">/</span>
            <span className="font-mono text-ink">{rootDisk.used_percent.toFixed(1)}%</span>
          </span>
        )}
      </Link>

      <div className="flex flex-wrap items-center gap-3">
        <span className="inline-flex items-center gap-1.5 text-ink-secondary">
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              data.docker.reachable
                ? "bg-[var(--status-healthy)]"
                : "bg-[var(--status-critical)]"
            }`}
            aria-hidden="true"
          />
          Docker
        </span>
        <span className="inline-flex items-center gap-1.5 border-l border-hairline pl-3 text-ink-secondary">
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              data.caddy.reachable
                ? "bg-[var(--status-healthy)]"
                : "bg-[var(--status-warning)]"
            }`}
            aria-hidden="true"
          />
          Caddy
        </span>
        {backupState === "failed" && (
          <Link
            to="/backups"
            className="inline-flex items-center gap-1 border-l border-hairline pl-3 font-medium text-[var(--status-critical-text)] transition-colors hover:text-ink tabular-nums"
          >
            <Archive className="h-3 w-3 shrink-0" strokeWidth={1.75} />
            {data.backups!.failed_24h} backup fail{data.backups!.failed_24h === 1 ? "" : "s"}
          </Link>
        )}
        {backupState === "stale" && (
          <Link
            to="/backups"
            className="inline-flex items-center gap-1 border-l border-hairline pl-3 font-medium text-[var(--status-warning-text)] transition-colors hover:text-ink"
          >
            <Archive className="h-3 w-3 shrink-0" strokeWidth={1.75} />
            Backups stale
          </Link>
        )}
        {warnCount > 0 && (
          <Link
            to="/system"
            className={`inline-flex items-center gap-1 border-l border-hairline pl-3 font-medium transition-colors hover:text-ink tabular-nums ${
              hasCritical ? "text-[var(--status-critical-text)]" : "text-[var(--status-warning-text)]"
            }`}
          >
            <AlertTriangle className="h-3 w-3 shrink-0" strokeWidth={1.75} />
            {warnCount} {warnCount === 1 ? "warning" : "warnings"}
          </Link>
        )}
      </div>
    </div>
  );
}
