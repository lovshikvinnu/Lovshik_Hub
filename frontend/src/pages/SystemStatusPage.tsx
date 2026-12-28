import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Archive, Cpu, HardDrive, MemoryStick, RefreshCw, Server, ServerOff } from "lucide-react";
import { observabilityApi } from "../api/endpoints";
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
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-100">System Status</h1>
          <p className="mt-0.5 text-xs text-slate-400">
            Live host resources, Docker cgroup v2 capabilities, memory budget, and anomaly warnings.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {data && <StateBadge value={data.status} />}
          {data && (
            <span className="font-mono text-[11px] text-slate-500">
              {new Date(data.collected_at).toLocaleTimeString()}
            </span>
          )}
          <button
            type="button"
            onClick={() => void query.refetch()}
            disabled={query.isFetching}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {query.error != null && <ProblemAlert error={query.error} />}
      {query.isLoading && (
        <div className="py-12 text-center text-sm text-slate-400">Collecting telemetry…</div>
      )}

      {data && !data.agent_reachable && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-xl border border-amber-500/40 bg-amber-950/30 p-4 text-xs text-amber-200"
        >
          <ServerOff className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
          <div>
            <div className="font-semibold">Execution agent unreachable (degraded)</div>
            <p className="mt-1 text-amber-200/80">
              Execution agent is currently unreachable. Host and container telemetry are paused.
            </p>
          </div>
        </div>
      )}

      {data && data.agent_reachable && !data.docker.reachable && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-xs text-rose-200"
        >
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" />
          <div>
            <div className="font-semibold">Docker daemon unreachable</div>
            <p className="mt-1 text-rose-200/80">
              Container stats and log streaming are unavailable until Docker is reachable again.
            </p>
          </div>
        </div>
      )}

      {data && (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="flex items-center gap-2 text-slate-400">
                <Cpu className="h-4 w-4 text-sky-400" />
                Host CPU
              </div>
              <div className="mt-2 font-mono text-2xl font-semibold text-slate-100 tabular-nums">
                {data.host?.cpu_percent !== null && data.host?.cpu_percent !== undefined
                  ? `${data.host.cpu_percent.toFixed(1)}%`
                  : "—"}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {data.host ? (
                  <>
                    {data.host.cpu_count} cores • load {data.host.load_avg.join(" / ")} • up{" "}
                    {formatUptime(data.host.uptime_seconds)}
                  </>
                ) : (
                  "Unavailable"
                )}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="flex items-center gap-2 text-slate-400">
                <MemoryStick className="h-4 w-4 text-emerald-400" />
                Host RAM
              </div>
              <div className="mt-2 font-mono text-xl font-semibold text-slate-100 tabular-nums">
                {data.host ? formatGiB(data.host.memory.available_bytes) : "—"}
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                {data.host ? (
                  <>
                    avail • used {formatGiB(data.host.memory.used_bytes)} /{" "}
                    {formatGiB(data.host.memory.total_bytes)}
                    {data.host.memory.swap_total_bytes > 0
                      ? ` • swap ${formatGiB(data.host.memory.swap_used_bytes)}`
                      : ""}
                  </>
                ) : (
                  "Unavailable"
                )}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="flex items-center gap-2 text-slate-400">
                <Server className="h-4 w-4 text-violet-400" />
                Containers Summary
              </div>
              <div className="mt-2 font-mono text-2xl font-semibold text-slate-100 tabular-nums">
                {data.containers_summary.running}{" "}
                <span className="text-sm font-normal text-slate-500">
                  / {data.containers_summary.total} running
                </span>
              </div>
              <div className="mt-1 flex flex-wrap gap-2 text-[11px] text-slate-500">
                <span>stopped {data.containers_summary.stopped}</span>
                <span>unhealthy {data.containers_summary.unhealthy}</span>
                <span>restarting {data.containers_summary.restarting}</span>
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="text-slate-400">hub-caddy</div>
              <div className="mt-2 flex items-center gap-2">
                <StateBadge value={data.caddy.reachable ? "healthy" : "degraded"} />
                <span className="font-mono text-slate-200">{data.caddy.status ?? "unknown"}</span>
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                uptime {formatUptime(data.caddy.uptime_seconds)}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-slate-100">Memory Budget</h2>
                <p className="text-slate-400">
                  Allocated container limits vs. allocatable host budget (after{" "}
                  {data.memory_budget.reserve_mb} MB reserve).
                </p>
              </div>
              <StateBadge value={data.memory_budget.mode} />
            </div>
            <div className="mt-3 h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className={`h-full transition-all ${
                  budgetOver
                    ? "bg-rose-500"
                    : budgetPct >= 85
                      ? "bg-amber-500"
                      : "bg-sky-500"
                }`}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
            <div className="mt-2 flex flex-wrap gap-x-6 gap-y-1 font-mono text-[11px] text-slate-300 tabular-nums">
              <span>allocated: {data.memory_budget.allocated_limits_mb} MB</span>
              <span>allocatable: {data.memory_budget.allocatable_mb} MB</span>
              <span>available: {data.memory_budget.available_mb} MB</span>
              <span>reserve: {data.memory_budget.reserve_mb} MB</span>
              <span>total: {data.memory_budget.total_mb} MB</span>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <h2 className="text-sm font-semibold text-slate-100">Docker &amp; Cgroup Capabilities</h2>
              <div className="mt-3 grid grid-cols-2 gap-2 text-[11px]">
                <div className="text-slate-400">Engine / API</div>
                <div className="font-mono text-slate-200">
                  {data.docker.version ?? "—"} / {data.docker.api_version ?? "—"}
                </div>
                <div className="text-slate-400">Compose v2</div>
                <div className="font-mono text-slate-200">
                  {data.docker.compose_available ? data.docker.compose_version ?? "available" : "unavailable"}
                </div>
                <div className="text-slate-400">Cgroup</div>
                <div className="font-mono text-slate-200">
                  v{data.docker.cgroup_version ?? "?"} ({data.docker.cgroup_driver ?? "unknown"})
                </div>
                <div className="text-slate-400">Guardrails</div>
                <div className="flex flex-wrap gap-1.5">
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      data.docker.mem_limit_supported
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-700 text-slate-400"
                    }`}
                  >
                    mem_limit
                  </span>
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      data.docker.swap_limit_supported
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-700 text-slate-400"
                    }`}
                  >
                    swap_limit
                  </span>
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      data.docker.pids_limit_supported
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-700 text-slate-400"
                    }`}
                  >
                    pids_limit
                  </span>
                </div>
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="flex items-center gap-2">
                <HardDrive className="h-4 w-4 text-violet-400" />
                <h2 className="text-sm font-semibold text-slate-100">Disk Mounts</h2>
              </div>
              {data.host && data.host.disks.length > 0 ? (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-left text-[11px]">
                    <thead className="border-b border-slate-800 text-slate-400">
                      <tr>
                        <th className="py-1.5 pr-2">Mount</th>
                        <th className="py-1.5 pr-2">Used</th>
                        <th className="py-1.5 pr-2">Available</th>
                        <th className="py-1.5">Usage</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70 font-mono">
                      {data.host.disks.map((d) => (
                        <tr key={d.mount}>
                          <td className="py-1.5 pr-2 text-slate-200">
                            {d.mount}
                            {d.same_fs_as_root && (
                              <span className="ml-1.5 rounded border border-slate-700 bg-slate-800 px-1 py-0.5 font-sans text-[10px] text-slate-400">
                                shared with /
                              </span>
                            )}
                          </td>
                          <td className="py-1.5 pr-2 text-slate-300 tabular-nums">
                            {formatGiB(d.used_bytes)}
                          </td>
                          <td className="py-1.5 pr-2 text-slate-300 tabular-nums">
                            {formatGiB(d.available_bytes)}
                          </td>
                          <td
                            className={`py-1.5 tabular-nums ${
                              d.used_percent >= 90
                                ? "text-rose-300"
                                : d.used_percent >= 80
                                  ? "text-amber-300"
                                  : "text-slate-200"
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
                <div className="mt-3 text-slate-500">Disk telemetry unavailable.</div>
              )}
            </div>
          </div>

          {data.backups && (
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Archive className="h-4 w-4 text-sky-400" />
                  <h2 className="text-sm font-semibold text-slate-100">Backups Summary</h2>
                </div>
                <div className="flex items-center gap-2">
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
                    className="font-medium text-sky-300 hover:text-sky-200"
                  >
                    Manage backups →
                  </Link>
                </div>
              </div>
              <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4 text-[11px]">
                <div>
                  <div className="text-slate-400">Last Succeeded</div>
                  <div className="mt-0.5 font-mono text-slate-200">
                    {data.backups.last_succeeded_at
                      ? new Date(data.backups.last_succeeded_at).toLocaleString()
                      : "Never"}
                  </div>
                </div>
                <div>
                  <div className="text-slate-400">Layer 1 / Layer 2</div>
                  <div className="mt-0.5 font-mono text-slate-200">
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
                  <div className="text-slate-400">Succeeded / Failed (24h)</div>
                  <div className="mt-0.5 font-mono text-slate-200 tabular-nums">
                    {data.backups.total_succeeded} /{" "}
                    <span className={data.backups.failed_24h > 0 ? "text-rose-300" : ""}>
                      {data.backups.failed_24h}
                    </span>
                  </div>
                </div>
                <div>
                  <div className="text-slate-400">Last Verified / Scheduler</div>
                  <div className="mt-0.5 font-mono text-slate-200">
                    {data.backups.last_verified_at
                      ? new Date(data.backups.last_verified_at).toLocaleDateString()
                      : "Never"}{" "}
                    • {data.backups.scheduler_enabled ? "enabled" : "disabled"}
                  </div>
                </div>
              </div>
            </div>
          )}

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <h2 className="text-sm font-semibold text-slate-100">Active Warnings</h2>
            {data.warnings.length === 0 ? (
              <p className="mt-2 text-slate-400">No active warnings.</p>
            ) : (
              <ul className="mt-3 space-y-2">
                {data.warnings.map((w, idx) => (
                  <li
                    key={`${w.code}-${w.target}-${idx}`}
                    className={`flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 ${
                      w.severity === "critical"
                        ? "border-rose-500/30 bg-rose-950/30 text-rose-200"
                        : "border-amber-500/30 bg-amber-950/30 text-amber-200"
                    }`}
                  >
                    <StateBadge value={w.severity} />
                    <span className="font-mono text-[11px] font-semibold">{w.code}</span>
                    <span className="font-mono text-[11px] opacity-80">{w.target}</span>
                    <span className="text-xs">{w.message}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </div>
  );
}
