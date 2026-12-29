import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, RefreshCw, ServerOff } from "lucide-react";
import { observabilityApi } from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";

function formatGiB(bytes: number): string {
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
}

function formatUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.max(0, Math.floor(seconds));
  const days = Math.floor(s / 86400);
  const hours = Math.floor((s % 86400) / 3600);
  const mins = Math.floor((s % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m ${s % 60}s`;
}

export function SystemStatusPage() {
  const query = useQuery({
    queryKey: ["system-status"],
    queryFn: () => observabilityApi.getSystemStatus(),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });

  const data = query.data;
  const budgetPct =
    data && data.memory_budget.allocatable_mb > 0
      ? Math.min(
          100,
          (data.memory_budget.allocated_limits_mb / data.memory_budget.allocatable_mb) * 100,
        )
      : 0;
  const budgetOver =
    Boolean(data) &&
    data!.memory_budget.allocated_limits_mb > data!.memory_budget.allocatable_mb;

  return (
    <div className="space-y-5">
      <PageHeader
        title="System Status"
        description="Live host resources, Docker cgroup v2 capabilities, memory budget, and anomaly warnings."
        actions={
          <>
            {data && <StateBadge value={data.status} />}
            {data && (
              <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                {new Date(data.collected_at).toLocaleTimeString()}
              </span>
            )}
            <button
              type="button"
              onClick={() => void query.refetch()}
              disabled={query.isFetching}
              className="ui-btn-secondary"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`}
                strokeWidth={1.75}
              />
              Refresh
            </button>
          </>
        }
      />

      {query.error != null && <ProblemAlert error={query.error} />}
      {query.isLoading && (
        <div className="py-12 text-center text-xs text-ink-secondary">Collecting telemetry…</div>
      )}

      {data && !data.agent_reachable && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle px-3.5 py-3 text-xs text-ink"
        >
          <ServerOff
            className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-warning)]"
            strokeWidth={1.75}
          />
          <div>
            <div className="font-medium text-[var(--status-warning-text)]">Execution agent unreachable (degraded)</div>
            <p className="mt-0.5 text-ink-secondary">
              Execution agent is currently unreachable. Host and container telemetry are paused.
            </p>
          </div>
        </div>
      )}

      {data && data.agent_reachable && !data.docker.reachable && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-subtle px-3.5 py-3 text-xs text-ink"
        >
          <AlertTriangle
            className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-critical)]"
            strokeWidth={1.75}
          />
          <div>
            <div className="font-medium text-[var(--status-critical-text)]">Docker daemon unreachable</div>
            <p className="mt-0.5 text-ink-secondary">
              Container stats and log streaming are unavailable until Docker is reachable again.
            </p>
          </div>
        </div>
      )}

      {data && (
        <>
          <div className="ui-panel grid gap-px overflow-hidden bg-hairline text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div className="bg-surface p-4">
              <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Host CPU
              </div>
              <div className="mt-1.5 font-mono text-xl font-semibold text-ink tabular-nums">
                {data.host?.cpu_percent !== null && data.host?.cpu_percent !== undefined
                  ? `${data.host.cpu_percent.toFixed(1)}%`
                  : "—"}
              </div>
              <div className="mt-1 text-[11px] text-ink-muted tabular-nums">
                {data.host ? (
                  <>
                    {data.host.cpu_count} cores · load {data.host.load_avg.join(" / ")} · up{" "}
                    {formatUptime(data.host.uptime_seconds)}
                  </>
                ) : (
                  "Unavailable"
                )}
              </div>
            </div>

            <div className="bg-surface p-4">
              <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Host RAM
              </div>
              <div className="mt-1.5 font-mono text-xl font-semibold text-ink tabular-nums">
                {data.host ? formatGiB(data.host.memory.available_bytes) : "—"}
              </div>
              <div className="mt-1 text-[11px] text-ink-muted tabular-nums">
                {data.host ? (
                  <>
                    avail · {formatGiB(data.host.memory.used_bytes)} /{" "}
                    {formatGiB(data.host.memory.total_bytes)} used
                    {data.host.memory.swap_total_bytes > 0
                      ? ` · swap ${formatGiB(data.host.memory.swap_used_bytes)}`
                      : ""}
                  </>
                ) : (
                  "Unavailable"
                )}
              </div>
            </div>

            <div className="bg-surface p-4">
              <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Containers
              </div>
              <div className="mt-1.5 font-mono text-xl font-semibold text-ink tabular-nums">
                {data.containers_summary.running}{" "}
                <span className="text-xs font-normal text-ink-muted">
                  / {data.containers_summary.total} running
                </span>
              </div>
              <div className="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px] text-ink-muted tabular-nums">
                <span>stopped {data.containers_summary.stopped}</span>
                <span>unhealthy {data.containers_summary.unhealthy}</span>
                <span>restarting {data.containers_summary.restarting}</span>
              </div>
            </div>

            <div className="bg-surface p-4">
              <div className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                hub-caddy
              </div>
              <div className="mt-2 flex items-center gap-2">
                <StateBadge value={data.caddy.reachable ? "healthy" : "degraded"} />
                <span className="font-mono text-xs text-ink">{data.caddy.status ?? "unknown"}</span>
              </div>
              <div className="mt-1.5 text-[11px] text-ink-muted tabular-nums">
                uptime {formatUptime(data.caddy.uptime_seconds)}
              </div>
            </div>
          </div>

          <section className="ui-panel p-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-xs font-semibold text-ink">Memory Budget</h2>
                <p className="mt-0.5 text-[11px] text-ink-secondary tabular-nums">
                  Allocated container limits vs. allocatable host budget (after{" "}
                  {data.memory_budget.reserve_mb} MB reserve).
                </p>
              </div>
              <StateBadge value={data.memory_budget.mode} />
            </div>
            <div className="mt-3 h-1 w-full overflow-hidden rounded-full bg-hairline">
              <div
                className={`h-full transition-all ${
                  budgetOver
                    ? "bg-[var(--status-critical)]"
                    : budgetPct >= 85
                      ? "bg-[var(--status-warning)]"
                      : "bg-accent"
                }`}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
            <div className="mt-2.5 flex flex-wrap gap-x-6 gap-y-1 font-mono text-[11px] text-ink-secondary tabular-nums">
              <span>allocated: {data.memory_budget.allocated_limits_mb} MB</span>
              <span>allocatable: {data.memory_budget.allocatable_mb} MB</span>
              <span>available: {data.memory_budget.available_mb} MB</span>
              <span>reserve: {data.memory_budget.reserve_mb} MB</span>
              <span>total: {data.memory_budget.total_mb} MB</span>
            </div>
          </section>

          <div className="grid gap-4 lg:grid-cols-2">
            <section className="ui-panel overflow-hidden text-xs">
              <div className="border-b border-hairline bg-subtle px-4 py-2.5">
                <h2 className="text-xs font-semibold text-ink">Docker &amp; Cgroup Capabilities</h2>
              </div>
              <table className="w-full text-left text-xs">
                <tbody className="divide-y divide-hairline">
                  <tr>
                    <th className="w-36 px-4 py-2.5 font-normal text-ink-muted">Engine / API</th>
                    <td className="px-4 py-2.5 font-mono text-[11px] text-ink tabular-nums">
                      {data.docker.version ?? "—"} / {data.docker.api_version ?? "—"}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-4 py-2.5 font-normal text-ink-muted">Compose v2</th>
                    <td className="px-4 py-2.5 font-mono text-[11px] text-ink tabular-nums">
                      {data.docker.compose_available
                        ? data.docker.compose_version ?? "available"
                        : "unavailable"}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-4 py-2.5 font-normal text-ink-muted">Cgroup</th>
                    <td className="px-4 py-2.5 font-mono text-[11px] text-ink tabular-nums">
                      v{data.docker.cgroup_version ?? "?"} ({data.docker.cgroup_driver ?? "unknown"})
                    </td>
                  </tr>
                  <tr>
                    <th className="px-4 py-2.5 font-normal text-ink-muted">Guardrails</th>
                    <td className="px-4 py-2.5">
                      <div className="flex flex-wrap gap-1.5">
                        {[
                          { label: "mem_limit", ok: data.docker.mem_limit_supported },
                          { label: "swap_limit", ok: data.docker.swap_limit_supported },
                          { label: "pids_limit", ok: data.docker.pids_limit_supported },
                        ].map((cap) => (
                          <span
                            key={cap.label}
                            className={`rounded border px-1.5 py-0.5 font-mono text-[11px] leading-none ${
                              cap.ok
                                ? "border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] text-[var(--status-healthy-text)]"
                                : "border-hairline bg-canvas text-ink-muted"
                            }`}
                          >
                            {cap.label}
                          </span>
                        ))}
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </section>

            <section className="ui-panel overflow-hidden text-xs">
              <div className="border-b border-hairline bg-subtle px-4 py-2.5">
                <h2 className="text-xs font-semibold text-ink">Disk Mounts</h2>
              </div>
              {data.host && data.host.disks.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-hairline">
                      <tr>
                        <th className="ui-th">Mount</th>
                        <th className="ui-th">Used</th>
                        <th className="ui-th">Available</th>
                        <th className="ui-th text-right">Usage</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-hairline font-mono text-[11px]">
                      {data.host.disks.map((d) => (
                        <tr key={d.mount} className="hover:bg-subtle">
                          <td className="px-4 py-2 text-ink">
                            {d.mount}
                            {d.same_fs_as_root && (
                              <span className="ml-1.5 rounded border border-hairline bg-subtle px-1 py-0.5 font-sans text-[10px] text-ink-muted">
                                shared with /
                              </span>
                            )}
                          </td>
                          <td className="px-4 py-2 text-ink-secondary tabular-nums">
                            {formatGiB(d.used_bytes)}
                          </td>
                          <td className="px-4 py-2 text-ink-secondary tabular-nums">
                            {formatGiB(d.available_bytes)}
                          </td>
                          <td
                            className={`px-4 py-2 text-right tabular-nums ${
                              d.used_percent >= 90
                                ? "text-[var(--status-critical-text)]"
                                : d.used_percent >= 80
                                  ? "text-[var(--status-warning-text)]"
                                  : "text-ink"
                            }`}
                          >
                            {d.used_percent.toFixed(1)}%
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="px-4 py-6 text-xs text-ink-muted">Disk telemetry unavailable.</div>
              )}
            </section>
          </div>

          {data.backups && (
            <section className="ui-panel overflow-hidden text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
                <h2 className="text-xs font-semibold text-ink">Backups Summary</h2>
                <div className="flex items-center gap-3">
                  <StateBadge
                    value={
                      data.backups.failed_24h > 0
                        ? "failed"
                        : !data.backups.last_succeeded_at ||
                            Date.now() - new Date(data.backups.last_succeeded_at).getTime() >
                              48 * 60 * 60 * 1000
                          ? "stale"
                          : "healthy"
                    }
                  />
                  <Link
                    to="/backups"
                    className="text-xs font-medium text-[var(--status-info-text)] transition-colors hover:text-ink"
                  >
                    Manage backups →
                  </Link>
                </div>
              </div>
              <div className="grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-4">
                <div>
                  <div className="text-[11px] text-ink-muted">Last Succeeded</div>
                  <div className="mt-1 font-mono text-[11px] text-ink tabular-nums">
                    {data.backups.last_succeeded_at
                      ? new Date(data.backups.last_succeeded_at).toLocaleString()
                      : "Never"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">Layer 1 / Layer 2</div>
                  <div className="mt-1 font-mono text-[11px] text-ink tabular-nums">
                    {data.backups.last_layer1_succeeded_at
                      ? new Date(data.backups.last_layer1_succeeded_at).toLocaleDateString()
                      : "—"}{" "}
                    /{" "}
                    {data.backups.last_layer2_succeeded_at
                      ? new Date(data.backups.last_layer2_succeeded_at).toLocaleDateString()
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">Succeeded / Failed (24h)</div>
                  <div className="mt-1 font-mono text-[11px] text-ink tabular-nums">
                    {data.backups.total_succeeded} /{" "}
                    <span className={data.backups.failed_24h > 0 ? "text-[var(--status-critical-text)]" : ""}>
                      {data.backups.failed_24h}
                    </span>
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">Last Verified / Scheduler</div>
                  <div className="mt-1 font-mono text-[11px] text-ink tabular-nums">
                    {data.backups.last_verified_at
                      ? new Date(data.backups.last_verified_at).toLocaleDateString()
                      : "Never"}{" "}
                    · {data.backups.scheduler_enabled ? "enabled" : "disabled"}
                  </div>
                </div>
              </div>
            </section>
          )}

          <section className="ui-panel overflow-hidden text-xs">
            <div className="border-b border-hairline bg-subtle px-4 py-2.5">
              <h2 className="text-xs font-semibold text-ink">Active Warnings</h2>
            </div>
            {data.warnings.length === 0 ? (
              <p className="px-4 py-4 text-xs text-ink-muted">No active warnings.</p>
            ) : (
              <ul className="divide-y divide-hairline">
                {data.warnings.map((w, idx) => (
                  <li
                    key={`${w.code}-${w.target}-${idx}`}
                    className={`flex flex-wrap items-center gap-2.5 border-l-2 px-4 py-2.5 ${
                      w.severity === "critical"
                        ? "border-l-[var(--status-critical)]"
                        : "border-l-[var(--status-warning)]"
                    }`}
                  >
                    <StateBadge value={w.severity} />
                    <span className="font-mono text-[11px] font-medium text-ink">{w.code}</span>
                    <span className="font-mono text-[11px] text-ink-muted">{w.target}</span>
                    <span className="text-xs text-ink-secondary">{w.message}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}
