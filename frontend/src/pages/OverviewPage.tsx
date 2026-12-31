import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ChevronRight, RefreshCw } from "lucide-react";
import { appsApi, auditApi, backupsApi, observabilityApi } from "../api/endpoints";
import type { AppSummary } from "../api/types";
import { Banner } from "../components/Banner";
import { MetricBar } from "../components/MetricBar";
import { ProblemAlert } from "../components/ProblemAlert";
import { Skeleton, SkeletonRows } from "../components/Skeleton";
import { StateBadge } from "../components/StateBadge";
import { formatTimestamp, formatUptime } from "../lib/format";
import { HealthDot, HealthPill } from "./overview/HealthPill";
import { HostTelemetryHero } from "./overview/HostTelemetryHero";
import { InfrastructureInspector } from "./overview/InfrastructureInspector";
import {
  deriveInfrastructureComponents,
  deriveOverallHealth,
  getBackupFreshnessLabel,
  type InfrastructureComponent,
} from "./overview/overviewHealth";

const ATTENTION_PRIORITY: Record<string, number> = {
  failed: 0,
  degraded: 1,
  deploying: 2,
};

function getOutcomeDotClass(outcome: string): string {
  const key = outcome.toLowerCase();
  if (key === "success" || key === "succeeded") return "bg-[var(--status-healthy)]";
  if (key === "failure" || key === "failed" || key === "error" || key === "denied") {
    return "bg-[var(--status-critical)]";
  }
  return "bg-[var(--status-warning)]";
}

export function OverviewPage() {
  const queryClient = useQueryClient();
  const [selectedComponentId, setSelectedComponentId] = useState<
    InfrastructureComponent["id"] | null
  >(null);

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
  const backupsStillLoading = !backupsQuery.data && backupsQuery.isLoading;
  const backupSummary = backupsQuery.data ?? status?.backups ?? null;
  const backupFreshness =
    !backupsStillLoading && backupSummary
      ? getBackupFreshnessLabel(backupSummary.last_succeeded_at, backupSummary.failed_24h, {
          repoInitialized: backupsQuery.data?.repo_initialized,
          passwordCustodyOk: backupsQuery.data?.password_custody_ok,
          agentReachable: backupsQuery.data?.agent_reachable ?? status?.agent_reachable,
          fromFallback: usingBackupFallback,
        })
      : null;
  const backupCellLoading =
    backupsStillLoading || (!backupSummary && statusQuery.isLoading);
  const statusIsStale = Boolean(status && statusQuery.error != null);

  const warnings = status?.warnings ?? [];
  const hasCriticalWarning = warnings.some((w) => w.severity === "critical");
  const showAlertStrip = Boolean(status && (!status.agent_reachable || warnings.length > 0));

  const components = useMemo(
    () =>
      deriveInfrastructureComponents({
        status,
        statusLoading: statusQuery.isLoading,
        statusError: statusQuery.error != null,
        backupsStatus: backupsQuery.data,
        backupsLoading: backupsQuery.isLoading,
        backupsError: backupsQuery.error != null,
        backupFallback: status?.backups ?? null,
        backupFreshness,
      }),
    [
      status,
      statusQuery.isLoading,
      statusQuery.error,
      backupsQuery.data,
      backupsQuery.isLoading,
      backupsQuery.error,
      backupFreshness,
    ],
  );

  const overallHealth = useMemo(
    () => deriveOverallHealth(components, status, warnings.length, hasCriticalWarning),
    [components, status, warnings.length, hasCriticalWarning],
  );

  const selectedComponent = useMemo(
    () => components.find((c) => c.id === selectedComponentId) ?? null,
    [components, selectedComponentId],
  );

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

  const disks = status?.agent_reachable && status.host ? status.host.disks : [];
  const primaryDisk = disks.find((d) => d.mount === "/") ?? disks[0] ?? null;

  return (
    <div className="space-y-6 lg:space-y-8">
      {/* Editorial Header */}
      <header className="flex flex-wrap items-end justify-between gap-4 border-b border-hairline pb-5">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-[24px] font-semibold leading-7 tracking-[-0.025em] text-ink lg:text-[28px] lg:leading-8">
              Overview
            </h1>
            <HealthPill label={overallHealth.label} tone={overallHealth.tone} />
          </div>
          <p className="mt-1.5 max-w-[62ch] text-[13px] leading-5 text-ink-secondary">
            {overallHealth.description}
          </p>
        </div>
        <button
          type="button"
          onClick={handleRefresh}
          disabled={isRefreshing}
          className="ui-btn-secondary shrink-0"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
            strokeWidth={1.75}
            aria-hidden="true"
          />
          Refresh
        </button>
      </header>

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

      {statusQuery.error != null && <ProblemAlert error={statusQuery.error} />}

      {/* Mobile-first flex reordering: mobile puts Health -> Telemetry -> Apps -> Summary -> Activity;
          desktop lays out Telemetry Hero full width -> Health + Summary -> Apps + Activity */}
      <div className="flex flex-col gap-6 lg:gap-7">
        {/* Host Telemetry Hero (CPU + RAM) */}
        <div className="order-2 lg:order-1">
          <HostTelemetryHero
            status={status}
            isLoading={statusQuery.isLoading}
            hasError={statusQuery.error != null}
          />
        </div>

        {/* Hybrid Infrastructure Health + Infrastructure Summary */}
        <div className="order-1 contents lg:order-2 lg:grid lg:grid-cols-[1.05fr_1fr] lg:items-start lg:gap-6">
          {/* Infrastructure Health */}
          <section
            aria-label="Infrastructure health"
            className="order-1 ui-panel overflow-hidden lg:order-none"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-2.5">
              <h2 className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                Infrastructure Health
              </h2>
              <HealthPill label={overallHealth.label} tone={overallHealth.tone} />
            </div>

            <div className="divide-y divide-hairline">
              {components.map((comp) => (
                <button
                  key={comp.id}
                  type="button"
                  onClick={() => setSelectedComponentId(comp.id)}
                  className="flex w-full items-center justify-between gap-3 px-5 py-3 text-left transition-colors duration-150 hover:bg-subtle focus-visible:outline-offset-[-2px]"
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <HealthDot tone={comp.tone} />
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-[13px] font-medium text-ink">
                          {comp.name}
                        </span>
                        {comp.critical && (
                          <span className="text-[10px] uppercase tracking-[0.06em] text-ink-muted">
                            critical
                          </span>
                        )}
                      </div>
                      <div className="truncate text-[11px] text-ink-muted">
                        {comp.summary}
                      </div>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2.5">
                    <HealthPill label={comp.statusLabel} tone={comp.tone} />
                    <ChevronRight
                      className="h-3.5 w-3.5 text-ink-muted"
                      strokeWidth={1.75}
                      aria-hidden="true"
                    />
                  </div>
                </button>
              ))}
            </div>
          </section>

          {/* Infrastructure Summary (Disk, Containers, Uptime, Backups) */}
          <section
            aria-label="Infrastructure summary"
            className="order-4 ui-panel overflow-hidden lg:order-none"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-2.5">
              <h2 className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                Infrastructure Summary
              </h2>
              <Link
                to="/system"
                className="text-[11px] font-medium text-accent-text transition-colors hover:text-ink"
              >
                Full status →
              </Link>
            </div>

            <div className="grid gap-px bg-hairline sm:grid-cols-2">
              {/* Containers */}
              <Link to="/system" className="block bg-surface p-4 transition-colors hover:bg-subtle">
                <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                  Containers
                </div>
                {statusQuery.isLoading && !status ? (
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

              {/* Uptime */}
              <Link to="/system" className="block bg-surface p-4 transition-colors hover:bg-subtle">
                <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                  Uptime
                </div>
                {statusQuery.isLoading && !status ? (
                  <Skeleton className="mt-2 h-6 w-20" />
                ) : (
                  <div className="mt-1.5 font-mono text-xl font-semibold leading-6 tracking-[-0.02em] text-ink tabular-nums">
                    {status?.agent_reachable && status.host?.uptime_seconds != null
                      ? formatUptime(status.host.uptime_seconds)
                      : "—"}
                  </div>
                )}
                <div className="mt-1 text-[11px] text-ink-muted">
                  {status?.agent_reachable && status.host?.uptime_seconds != null
                    ? `host uptime${statusIsStale ? " · cached" : ""}`
                    : status && !status.agent_reachable
                      ? "agent offline"
                      : statusQuery.error != null
                        ? "telemetry unavailable"
                        : "not available"}
                </div>
              </Link>

              {/* Backup Freshness */}
              <Link to="/backups" className="block bg-surface p-4 transition-colors hover:bg-subtle">
                <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                  Backup Freshness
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

              {/* Backup Repository Health */}
              <Link to="/backups" className="block bg-surface p-4 transition-colors hover:bg-subtle">
                <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                  Backup Repository
                </div>
                {backupsQuery.isLoading && !backupsQuery.data ? (
                  <Skeleton className="mt-2 h-6 w-24" />
                ) : backupsQuery.data ? (
                  <div
                    className={`mt-1.5 font-mono text-base font-semibold leading-6 tracking-[-0.01em] ${
                      !backupsQuery.data.password_custody_ok ||
                      !backupsQuery.data.restic_available ||
                      !backupsQuery.data.repo_initialized
                        ? "text-[var(--status-critical-text)]"
                        : !backupsQuery.data.free_bytes_ok ||
                            !backupsQuery.data.agent_reachable ||
                            backupsQuery.error != null
                          ? "text-[var(--status-warning-text)]"
                          : "text-ink"
                    }`}
                  >
                    {!backupsQuery.data.password_custody_ok
                      ? "Custody error"
                      : !backupsQuery.data.restic_available
                        ? "Restic missing"
                        : !backupsQuery.data.repo_initialized
                          ? "Uninitialized"
                          : !backupsQuery.data.agent_reachable
                            ? "Agent offline"
                            : !backupsQuery.data.free_bytes_ok
                              ? "Low disk"
                              : backupsQuery.error != null
                                ? "Cached"
                                : "Healthy"}
                  </div>
                ) : (
                  <div className="mt-1.5 font-mono text-base font-semibold leading-6 text-ink-muted">
                    —
                  </div>
                )}
                <div className="mt-1 text-[11px] text-ink-muted tabular-nums">
                  {backupsQuery.data
                    ? `${backupsQuery.data.backend}${backupsQuery.data.restic_version ? ` · restic ${backupsQuery.data.restic_version}` : ""}`
                    : backupsQuery.error != null
                      ? usingBackupFallback
                        ? "repo details unavailable"
                        : "backup status unavailable"
                      : "not available"}
                </div>
              </Link>
            </div>

            {/* Disk Usage Strip */}
            <div className="border-t border-hairline px-5 py-4">
              <div className="flex items-center justify-between gap-2 text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                <span>Disk Usage</span>
                {primaryDisk && (
                  <span className="font-mono normal-case tracking-normal text-ink-secondary tabular-nums">
                    {primaryDisk.used_percent.toFixed(1)}% used
                  </span>
                )}
              </div>
              {statusQuery.isLoading && !status ? (
                <Skeleton className="mt-2.5 h-3 w-full" />
              ) : disks.length === 0 ? (
                <p className="mt-1.5 text-[11px] text-ink-muted">
                  {status && !status.agent_reachable
                    ? "agent offline"
                    : statusQuery.error != null
                      ? "telemetry unavailable"
                      : "no disk mount data reported"}
                </p>
              ) : (
                <div className="mt-3 space-y-3">
                  {disks.slice(0, 3).map((disk) => (
                    <div key={disk.mount} className="space-y-1.5">
                      <div className="flex items-center justify-between gap-2 text-[11px]">
                        <span className="min-w-0 truncate font-mono text-ink">
                          {disk.mount}
                          {disk.same_fs_as_root && disk.mount !== "/" && (
                            <span className="ml-1.5 font-sans text-[10px] text-ink-muted">
                              shared with /
                            </span>
                          )}
                        </span>
                        <span className="shrink-0 font-mono text-ink-muted tabular-nums">
                          {disk.used_percent.toFixed(1)}%
                        </span>
                      </div>
                      <MetricBar
                        value={disk.used_percent}
                        label={`Disk usage for ${disk.mount}`}
                        warningAt={80}
                        criticalAt={92}
                      />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        </div>

        {/* Compact Applications Summary + Editorial Recent Activity Timeline */}
        <div className="order-3 contents lg:order-3 lg:grid lg:grid-cols-[1fr_1.15fr] lg:items-start lg:gap-6">
          {/* Applications Summary (Compact) */}
          <section
            aria-label="Applications summary"
            className="order-3 ui-panel overflow-hidden text-xs lg:order-none"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-2.5">
              <h2 className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                Applications
              </h2>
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
              <SkeletonRows rows={2} columns={3} />
            ) : appCounts.total === 0 ? (
              <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 text-xs text-ink-secondary">
                <span>No applications registered yet</span>
                <Link
                  to="/apps"
                  className="font-medium text-accent-text transition-colors hover:text-ink"
                >
                  Register an app →
                </Link>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 border-b border-hairline px-5 py-2.5 text-[11px] text-ink-secondary">
                  <span>
                    Loaded:{" "}
                    <strong className="font-mono text-ink tabular-nums">{appCounts.total}</strong>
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
                  <div className="px-5 py-4 text-[11px] text-ink-secondary">
                    No degraded, failed, or deploying applications among loaded records.
                  </div>
                ) : (
                  <ul className="divide-y divide-hairline">
                    {appCounts.attention.map((app) => (
                      <li
                        key={app.app_id}
                        className="flex items-center justify-between gap-3 px-5 py-3 transition-colors hover:bg-subtle"
                      >
                        <div className="min-w-0">
                          <Link
                            to={`/apps/${encodeURIComponent(app.app_id)}`}
                            className="block truncate font-medium text-ink transition-colors hover:text-accent-text"
                          >
                            {app.name}
                          </Link>
                          <div className="truncate font-mono text-[11px] text-ink-muted">
                            {app.app_id}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-3">
                          <StateBadge value={app.actual_state} />
                          <Link
                            to={`/apps/${encodeURIComponent(app.app_id)}`}
                            className="text-[11px] font-medium text-ink-secondary transition-colors hover:text-ink"
                          >
                            Open →
                          </Link>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </section>

          {/* Recent Activity — Editorial Vertical Timeline */}
          <section
            aria-label="Recent activity"
            className="order-5 ui-panel overflow-hidden text-xs lg:order-none"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-2.5">
              <h2 className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                Recent Activity
              </h2>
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
              <div className="px-5 py-5 text-[11px] text-ink-muted">No recent audit events.</div>
            ) : (
              <ol className="relative px-5 py-3">
                {audits.map((evt, idx) => {
                  const isLast = idx === audits.length - 1;
                  return (
                    <li
                      key={evt.id}
                      className={`relative flex items-start justify-between gap-3 pl-6 ${
                        isLast ? "pb-1" : "pb-4"
                      }`}
                    >
                      {!isLast && (
                        <span
                          aria-hidden="true"
                          className="absolute bottom-0 left-[5px] top-3 w-px bg-hairline"
                        />
                      )}
                      <span
                        aria-hidden="true"
                        className={`absolute left-[2px] top-[5px] h-[7px] w-[7px] rounded-full ring-2 ring-surface ${getOutcomeDotClass(evt.outcome)}`}
                      />
                      <div className="min-w-0">
                        <div className="truncate font-mono text-[11px] font-medium text-ink">
                          {evt.action}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-ink-muted tabular-nums">
                          {evt.target_type}:{evt.target_id} · {formatTimestamp(evt.created_at)}
                        </div>
                      </div>
                      <StateBadge value={evt.outcome} />
                    </li>
                  );
                })}
              </ol>
            )}
          </section>
        </div>
      </div>

      <InfrastructureInspector
        component={selectedComponent}
        onClose={() => setSelectedComponentId(null)}
      />
    </div>
  );
}
