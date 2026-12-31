import { useMemo } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, RefreshCw } from "lucide-react";
import { appsApi, auditApi, backupsApi, observabilityApi } from "../api/endpoints";
import type { AppSummary } from "../api/types";
import { Banner } from "../components/Banner";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { Skeleton, SkeletonRows } from "../components/Skeleton";
import { StateBadge } from "../components/StateBadge";
import { formatGiB, formatTimestamp } from "../lib/format";

const STALE_BACKUP_MS = 48 * 60 * 60 * 1000;
const ATTENTION_PRIORITY: Record<string, number> = {
  failed: 0,
  degraded: 1,
  deploying: 2,
};

function getBackupFreshnessLabel(
  lastSucceededAt: string | null | undefined,
  failed24h: number,
  options?: {
    repoInitialized?: boolean;
    passwordCustodyOk?: boolean;
    agentReachable?: boolean;
    fromFallback?: boolean;
  },
): { label: string; sub: string; state: "healthy" | "warning" | "critical" | "unknown" } {
  const fallbackSuffix = options?.fromFallback ? " · via system status" : "";
  if (failed24h > 0) {
    return {
      label: `${failed24h} failed`,
      sub: `in last 24h${fallbackSuffix}`,
      state: "critical",
    };
  }
  if (options?.repoInitialized === false) {
    return { label: "Uninitialized", sub: `local repo not initialized${fallbackSuffix}`, state: "warning" };
  }
  if (options?.passwordCustodyOk === false) {
    return { label: "Custody error", sub: `check 0600 key custody${fallbackSuffix}`, state: "critical" };
  }
  if (!lastSucceededAt) {
    return { label: "Never", sub: `no completed snapshots${fallbackSuffix}`, state: "warning" };
  }
  const ts = new Date(lastSucceededAt).getTime();
  if (Number.isNaN(ts)) {
    return { label: "Unknown", sub: `invalid timestamp${fallbackSuffix}`, state: "unknown" };
  }
  const ageHours = Math.max(0, Math.floor((Date.now() - ts) / (60 * 60 * 1000)));
  if (Date.now() - ts > STALE_BACKUP_MS) {
    return {
      label: ageHours >= 48 ? `${Math.floor(ageHours / 24)}d ago` : `${ageHours}h ago`,
      sub: `stale (>48h)${fallbackSuffix}`,
      state: "warning",
    };
  }
  if (options?.agentReachable === false) {
    return {
      label: ageHours >= 24 ? `${Math.floor(ageHours / 24)}d ago` : ageHours === 0 ? "<1h ago" : `${ageHours}h ago`,
      sub: `last snapshot · agent offline${fallbackSuffix}`,
      state: "warning",
    };
  }
  if (options?.fromFallback) {
    return {
      label: ageHours >= 24 ? `${Math.floor(ageHours / 24)}d ago` : ageHours === 0 ? "<1h ago" : `${ageHours}h ago`,
      sub: "backups API failed · via system status",
      state: "warning",
    };
  }
  return {
    label: ageHours >= 24 ? `${Math.floor(ageHours / 24)}d ago` : ageHours === 0 ? "<1h ago" : `${ageHours}h ago`,
    sub: "within 48h window",
    state: "healthy",
  };
}

export function OverviewPage() {
  const queryClient = useQueryClient();

  const statusQuery = useQuery({
    queryKey: ["system-status"],
    queryFn: () => observabilityApi.getSystemStatus(),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });

  const appsQuery = useQuery({
    queryKey: ["overview-apps"],
    queryFn: () => appsApi.list({ limit: 50 }),
  });

  const backupsQuery = useQuery({
    queryKey: ["backups-status"],
    queryFn: () => backupsApi.getStatus(),
  });

  const auditQuery = useQuery({
    queryKey: ["overview-audit"],
    queryFn: () => auditApi.list({ limit: 8 }),
  });

  const status = statusQuery.data;
  const apps = useMemo<AppSummary[]>(() => appsQuery.data?.items ?? [], [appsQuery.data]);
  const appsHasMore = Boolean(appsQuery.data?.pagination.has_more);
  const audits = auditQuery.data?.items ?? [];

  const appCounts = useMemo(() => {
    let healthy = 0;
    let attention: AppSummary[] = [];
    for (const app of apps) {
      if (app.actual_state === "running_healthy") healthy += 1;
      if (app.actual_state in ATTENTION_PRIORITY) attention.push(app);
    }
    attention = [...attention].sort(
      (a, b) =>
        (ATTENTION_PRIORITY[a.actual_state] ?? 9) -
        (ATTENTION_PRIORITY[b.actual_state] ?? 9),
    );
    return { total: apps.length, healthy, attention };
  }, [apps]);

  const usingBackupFallback = Boolean(backupsQuery.error != null && !backupsQuery.data && status?.backups);
  const backupSummary = backupsQuery.data ?? status?.backups ?? null;
  const backupFreshness = backupSummary
    ? getBackupFreshnessLabel(backupSummary.last_succeeded_at, backupSummary.failed_24h, {
        repoInitialized: backupsQuery.data?.repo_initialized,
        passwordCustodyOk: backupsQuery.data?.password_custody_ok,
        agentReachable: backupsQuery.data?.agent_reachable ?? status?.agent_reachable,
        fromFallback: usingBackupFallback,
      })
    : null;
  const backupCellLoading =
    !backupSummary && (backupsQuery.isLoading || statusQuery.isLoading);
  const statusIsStale = Boolean(status && statusQuery.error != null);

  const warnings = status?.warnings ?? [];
  const hasCriticalWarning = warnings.some((w) => w.severity === "critical");
  const showAlertStrip = Boolean(status && (!status.agent_reachable || warnings.length > 0));
  const isRefreshing =
    statusQuery.isFetching ||
    appsQuery.isFetching ||
    backupsQuery.isFetching ||
    auditQuery.isFetching;

  function handleRefresh() {
    void queryClient.invalidateQueries({ queryKey: ["system-status"] });
    void queryClient.invalidateQueries({ queryKey: ["overview-apps"] });
    void queryClient.invalidateQueries({ queryKey: ["backups-status"] });
    void queryClient.invalidateQueries({ queryKey: ["overview-audit"] });
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="Overview"
        description="Operational posture across host telemetry, applications, backups, and recent audit events."
        actions={
          <button
            type="button"
            onClick={handleRefresh}
            disabled={isRefreshing}
            className="ui-btn-secondary"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
              strokeWidth={1.75}
              aria-hidden="true"
            />
            Refresh
          </button>
        }
      />

      {showAlertStrip && status && (
        <Banner
          tone={!status.agent_reachable ? "warning" : hasCriticalWarning ? "critical" : "warning"}
          title={
            !status.agent_reachable
              ? "Execution agent offline (degraded)"
              : `${warnings.length} active ${warnings.length === 1 ? "warning" : "warnings"}`
          }
          action={
            <Link
              to="/system"
              className="inline-flex items-center gap-1 whitespace-nowrap text-xs font-medium text-ink transition-colors hover:text-accent-text"
            >
              Inspect system
              <ArrowRight className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
            </Link>
          }
        >
          {!status.agent_reachable
            ? "Live host and container metrics are unavailable. SQLite-backed application counts and audit history remain visible below."
            : warnings
                .slice(0, 2)
                .map((w) => `${w.code} (${w.target})`)
                .join(" · ")}
        </Banner>
      )}

      {statusQuery.error != null && (
        <ProblemAlert error={statusQuery.error} />
      )}

      <section
        aria-label="Key host and control-plane metrics"
        className="ui-panel grid gap-px overflow-hidden bg-hairline text-xs sm:grid-cols-2 lg:grid-cols-4"
      >
        <Link to="/system" className="block bg-surface p-4 transition-colors hover:bg-subtle">
          <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            CPU
          </div>
          {statusQuery.isLoading ? (
            <Skeleton className="mt-2 h-6 w-20" />
          ) : (
            <div className="mt-1.5 font-mono text-xl font-semibold leading-6 tracking-[-0.02em] text-ink tabular-nums">
              {status?.agent_reachable && status.host?.cpu_percent != null
                ? `${status.host.cpu_percent.toFixed(1)}%`
                : "—"}
            </div>
          )}
          <div className="mt-1 text-[11px] text-ink-muted tabular-nums">
            {status?.agent_reachable && status.host
              ? `${status.host.cpu_count} cores${statusIsStale ? " · cached" : ""}`
              : status && !status.agent_reachable
                ? "agent offline"
                : statusQuery.error != null
                  ? "telemetry unavailable"
                  : "not available"}
          </div>
        </Link>

        <Link to="/system" className="block bg-surface p-4 transition-colors hover:bg-subtle">
          <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            RAM
          </div>
          {statusQuery.isLoading ? (
            <Skeleton className="mt-2 h-6 w-28" />
          ) : (
            <div className="mt-1.5 font-mono text-xl font-semibold leading-6 tracking-[-0.02em] text-ink tabular-nums">
              {status?.agent_reachable && status.host
                ? `${formatGiB(status.host.memory.available_bytes)} / ${formatGiB(status.host.memory.total_bytes)}`
                : "—"}
            </div>
          )}
          <div className="mt-1 text-[11px] text-ink-muted">
            {status?.agent_reachable && status.host
              ? `GiB available / total${statusIsStale ? " · cached" : ""}`
              : status && !status.agent_reachable
                ? "agent offline"
                : statusQuery.error != null
                  ? "telemetry unavailable"
                  : "not available"}
          </div>
        </Link>

        <Link to="/system" className="block bg-surface p-4 transition-colors hover:bg-subtle">
          <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            Containers
          </div>
          {statusQuery.isLoading ? (
            <Skeleton className="mt-2 h-6 w-16" />
          ) : (
            <div className="mt-1.5 font-mono text-xl font-semibold leading-6 tracking-[-0.02em] text-ink tabular-nums">
              {status?.agent_reachable
                ? `${status.containers_summary.running} / ${status.containers_summary.total}`
                : "—"}
            </div>
          )}
          <div className="mt-1 text-[11px] text-ink-muted tabular-nums">
            {status?.agent_reachable
              ? `running / total · ${status.containers_summary.unhealthy} unhealthy${statusIsStale ? " · cached" : ""}`
              : status && !status.agent_reachable
                ? "agent offline"
                : statusQuery.error != null
                  ? "telemetry unavailable"
                  : "not available"}
          </div>
        </Link>

        <Link to="/backups" className="block bg-surface p-4 transition-colors hover:bg-subtle">
          <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            Backups
          </div>
          {backupCellLoading ? (
            <Skeleton className="mt-2 h-6 w-20" />
          ) : backupFreshness ? (
            <div
              className={`mt-1.5 font-mono text-xl font-semibold leading-6 tracking-[-0.02em] tabular-nums ${
                backupFreshness.state === "critical"
                  ? "text-[var(--status-critical-text)]"
                  : backupFreshness.state === "warning" || backupFreshness.state === "unknown"
                    ? "text-[var(--status-warning-text)]"
                    : "text-ink"
              }`}
            >
              {backupFreshness.label}
            </div>
          ) : (
            <div className="mt-1.5 font-mono text-xl font-semibold leading-6 text-ink">—</div>
          )}
          <div className="mt-1 text-[11px] text-ink-muted">
            {backupCellLoading
              ? "checking status"
              : backupFreshness
                ? backupFreshness.sub
                : backupsQuery.error != null
                  ? "backup status unavailable"
                  : "no snapshot data"}
          </div>
        </Link>
      </section>

      <div className="grid gap-5 lg:grid-cols-[1.4fr_1fr]">
        {/* Applications Attention List */}
        <section className="ui-panel overflow-hidden text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-[13px] font-semibold text-ink">Applications</h2>
            <Link
              to="/apps"
              className="inline-flex items-center gap-1 text-[11px] font-medium text-accent-text transition-colors hover:text-ink"
            >
              View all apps
              <ArrowRight className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
            </Link>
          </div>

          {appsQuery.error != null ? (
            <div className="p-4">
              <ProblemAlert error={appsQuery.error} />
            </div>
          ) : appsQuery.isLoading ? (
            <SkeletonRows rows={4} columns={3} />
          ) : appCounts.total === 0 ? (
            <div className="px-4 py-8 text-center text-ink-muted">
              No applications registered yet.{" "}
              <Link to="/apps" className="font-medium text-accent-text hover:text-ink">
                Register an app →
              </Link>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 border-b border-hairline px-4 py-2.5 text-[11px] text-ink-secondary">
                <span>
                  Loaded: <strong className="font-mono text-ink tabular-nums">{appCounts.total}</strong>
                </span>
                <span>
                  Healthy:{" "}
                  <strong className="font-mono text-[var(--status-healthy-text)] tabular-nums">
                    {appCounts.healthy}
                  </strong>
                </span>
                <span>
                  Needs attention:{" "}
                  <strong
                    className={`font-mono tabular-nums ${
                      appCounts.attention.length > 0
                        ? "text-[var(--status-warning-text)]"
                        : "text-ink"
                    }`}
                  >
                    {appCounts.attention.length}
                  </strong>
                </span>
                {appsHasMore && (
                  <span className="text-[var(--status-warning-text)]">
                    {appCounts.total} loaded only
                  </span>
                )}
              </div>

              {appCounts.attention.length === 0 ? (
                <div className="px-4 py-6 text-ink-secondary">
                  No degraded, failed, or deploying applications among loaded records.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-hairline bg-surface">
                      <tr>
                        <th scope="col" className="ui-th">Application</th>
                        <th scope="col" className="ui-th">Actual</th>
                        <th scope="col" className="ui-th text-right">Details</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-hairline">
                      {appCounts.attention.map((app) => (
                        <tr key={app.app_id} className="transition-colors hover:bg-subtle">
                          <td className="ui-td">
                            <Link
                              to={`/apps/${encodeURIComponent(app.app_id)}`}
                              className="font-medium text-ink hover:text-accent-text"
                            >
                              {app.name}
                            </Link>
                            <div className="ui-mono-id text-[11px] text-ink-muted">{app.app_id}</div>
                          </td>
                          <td className="ui-td">
                            <StateBadge value={app.actual_state} />
                          </td>
                          <td className="ui-td text-right">
                            <Link
                              to={`/apps/${encodeURIComponent(app.app_id)}`}
                              className="text-[11px] font-medium text-ink-secondary hover:text-ink"
                            >
                              Open →
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>

        {/* Recent Audit Events */}
        <section className="ui-panel overflow-hidden text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-[13px] font-semibold text-ink">Recent Audit Events</h2>
            <Link
              to="/audit-logs"
              className="inline-flex items-center gap-1 text-[11px] font-medium text-accent-text transition-colors hover:text-ink"
            >
              View audit trail
              <ArrowRight className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
            </Link>
          </div>

          {auditQuery.error != null ? (
            <div className="p-4">
              <ProblemAlert error={auditQuery.error} />
            </div>
          ) : auditQuery.isLoading ? (
            <SkeletonRows rows={4} columns={2} />
          ) : audits.length === 0 ? (
            <div className="px-4 py-8 text-center text-ink-muted">No recent audit events.</div>
          ) : (
            <ul className="divide-y divide-hairline">
              {audits.map((evt) => (
                <li
                  key={evt.id}
                  className="flex items-start justify-between gap-3 px-4 py-2.5 transition-colors hover:bg-subtle"
                >
                  <div className="min-w-0">
                    <div className="truncate font-mono text-[11px] text-ink">{evt.action}</div>
                    <div className="mt-0.5 truncate font-mono text-[11px] text-ink-muted tabular-nums">
                      {evt.target_type}:{evt.target_id} · {formatTimestamp(evt.created_at)}
                    </div>
                  </div>
                  <StateBadge value={evt.outcome} />
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
