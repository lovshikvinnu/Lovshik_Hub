import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Archive, ServerOff } from "lucide-react";
import { observabilityApi } from "../api/endpoints";
import { formatGiB } from "../lib/format";
import { Skeleton } from "./Skeleton";

const STALE_BACKUP_MS = 48 * 60 * 60 * 1000;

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

  // Reserve a stable 56px mobile / 40px tablet+desktop slot across all states to avoid CLS.
  if (!data && query.isLoading) {
    return (
      <div
        role="status"
        aria-label="Loading host telemetry"
        data-testid="telemetry-bar"
        data-state="loading"
        className="flex h-14 shrink-0 flex-col justify-center gap-2 border-b border-hairline bg-surface px-4 sm:h-10 sm:flex-row sm:items-center sm:justify-between sm:gap-4 lg:px-6"
      >
        <div className="flex items-center gap-2.5 sm:gap-3">
          <Skeleton className="h-2.5 w-14" />
          <span className="h-3 w-px bg-hairline" aria-hidden="true" />
          <Skeleton className="h-2.5 w-24" />
          <span className="h-3 w-px bg-hairline" aria-hidden="true" />
          <Skeleton className="h-2.5 w-12" />
        </div>
        <div className="flex items-center gap-2.5 sm:gap-3">
          <Skeleton className="h-2.5 w-12" />
          <span className="h-3 w-px bg-hairline" aria-hidden="true" />
          <Skeleton className="h-2.5 w-12" />
        </div>
      </div>
    );
  }

  // Unavailable state when the query fails with no prior snapshot.
  if (!data) {
    return (
      <Link
        to="/system"
        data-testid="telemetry-bar"
        data-state="unavailable"
        className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-hairline bg-surface px-4 text-[11px] leading-4 text-ink-muted transition-colors duration-150 hover:bg-subtle hover:text-ink-secondary sm:h-10 lg:px-6"
      >
        <span>Telemetry unavailable</span>
        <span className="shrink-0">System status →</span>
      </Link>
    );
  }

  if (!data.agent_reachable) {
    return (
      <Link
        to="/system"
        data-testid="telemetry-bar"
        data-state="degraded"
        className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-hairline border-l-2 border-l-[var(--status-warning)] bg-surface px-4 text-xs leading-4 text-[var(--status-warning-text)] transition-colors duration-150 hover:bg-subtle sm:h-10 lg:px-6"
      >
        <span className="inline-flex min-w-0 items-center gap-2 font-medium">
          <ServerOff
            className="h-3.5 w-3.5 shrink-0 text-[var(--status-warning)]"
            strokeWidth={1.75}
            aria-hidden="true"
          />
          <span className="truncate">Agent Offline (Degraded)</span>
        </span>
        <span className="shrink-0 text-[11px] text-ink-secondary">View system status →</span>
      </Link>
    );
  }

  const rootDisk = data.host?.disks.find((d) => d.mount === "/");
  const hasCritical = data.warnings.some((w) => w.severity === "critical");
  const warnCount = data.warnings.length;
  const backupState = getBackupBadgeState(data.backups);

  return (
    <div
      data-testid="telemetry-bar"
      data-state="ready"
      className="flex h-14 shrink-0 flex-col justify-center gap-1 border-b border-hairline bg-surface px-4 text-[11px] leading-4 text-ink-secondary sm:h-10 sm:flex-row sm:items-center sm:justify-between sm:gap-x-4 sm:gap-y-0 lg:px-6"
    >
      <Link
        to="/system"
        className="flex min-w-0 items-center whitespace-nowrap transition-colors duration-150 hover:text-ink"
      >
        <span className="inline-flex items-center gap-1.5 pr-2.5 tabular-nums sm:pr-3">
          <span className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            CPU
          </span>
          <span className="font-mono text-ink">
            {data.host?.cpu_percent !== null && data.host?.cpu_percent !== undefined
              ? `${data.host.cpu_percent.toFixed(1)}%`
              : "—"}
          </span>
        </span>
        {data.host && (
          <span className="inline-flex items-center gap-1.5 border-l border-hairline px-2.5 tabular-nums sm:px-3">
            <span className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
              RAM
            </span>
            <span className="font-mono text-ink">
              {formatGiB(data.host.memory.available_bytes)} /{" "}
              {formatGiB(data.host.memory.total_bytes)} GiB
            </span>
          </span>
        )}
        {rootDisk && (
          <span className="inline-flex items-center gap-1.5 border-l border-hairline pl-2.5 tabular-nums sm:pl-3">
            <span className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
              /
            </span>
            <span className="font-mono text-ink">{rootDisk.used_percent.toFixed(1)}%</span>
          </span>
        )}
      </Link>

      <div className="flex min-w-0 items-center gap-2.5 whitespace-nowrap sm:gap-3">
        <span className="inline-flex shrink-0 items-center gap-1.5 text-ink-secondary">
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
        <span className="inline-flex shrink-0 items-center gap-1.5 border-l border-hairline pl-2.5 text-ink-secondary sm:pl-3">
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
            className="inline-flex shrink-0 items-center gap-1 border-l border-hairline pl-2.5 font-medium text-[var(--status-critical-text)] transition-colors duration-150 hover:text-ink tabular-nums sm:pl-3"
          >
            <Archive className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            {data.backups!.failed_24h} backup fail{data.backups!.failed_24h === 1 ? "" : "s"}
          </Link>
        )}
        {backupState === "stale" && (
          <Link
            to="/backups"
            className="inline-flex shrink-0 items-center gap-1 border-l border-hairline pl-2.5 font-medium text-[var(--status-warning-text)] transition-colors duration-150 hover:text-ink sm:pl-3"
          >
            <Archive className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            Backups stale
          </Link>
        )}
        {warnCount > 0 && (
          <Link
            to="/system"
            className={`inline-flex shrink-0 items-center gap-1 border-l border-hairline pl-2.5 font-medium transition-colors duration-150 hover:text-ink tabular-nums sm:pl-3 ${
              hasCritical
                ? "text-[var(--status-critical-text)]"
                : "text-[var(--status-warning-text)]"
            }`}
          >
            <AlertTriangle className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            {warnCount} {warnCount === 1 ? "warning" : "warnings"}
          </Link>
        )}
      </div>
    </div>
  );
}
