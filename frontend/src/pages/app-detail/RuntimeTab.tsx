import { useQuery } from "@tanstack/react-query";
import { Activity, AlertTriangle, RefreshCw, ServerOff } from "lucide-react";
import { HubProblemError } from "../../api/client";
import { observabilityApi, runtimeApi } from "../../api/endpoints";
import type { AppDetail, ContainerMetric, RuntimeVolumeMount } from "../../api/types";
import { EmptyState } from "../../components/EmptyState";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

function formatVolume(vol: string | RuntimeVolumeMount): string {
  if (typeof vol === "string") return vol;
  const label = vol.name || vol.type || "volume";
  return vol.destination ? `${label} -> ${vol.destination}` : label;
}

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
}

function formatUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s % 60}s`;
  return `${s}s`;
}

function isAgentUnavailableError(err: unknown): boolean {
  return (
    err instanceof HubProblemError &&
    (err.status === 503 || err.code === "AGENT_UNAVAILABLE")
  );
}

export function RuntimeTab({ app }: { app: AppDetail }) {
  const query = useQuery({
    queryKey: ["runtime", app.app_id],
    queryFn: () => runtimeApi.get(app.app_id),
  });

  const metricsQuery = useQuery({
    queryKey: ["app-metrics", app.app_id],
    queryFn: () => observabilityApi.getAppMetrics(app.app_id),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });

  const isUnavailable = isAgentUnavailableError(query.error);
  const isMetricsUnavailable = isAgentUnavailableError(metricsQuery.error);

  const metricsList = metricsQuery.data?.containers ?? [];
  const metricsById = new Map<string, ContainerMetric>();
  const metricsByService = new Map<string, ContainerMetric>();
  const metricsByName = new Map<string, ContainerMetric>();
  for (const m of metricsList) {
    metricsById.set(m.id, m);
    if (m.service) metricsByService.set(m.service, m);
    if (m.name) metricsByName.set(m.name, m);
  }
  const appWarnings = metricsQuery.data?.warnings ?? [];

  function findMetric(id: string, service: string, name: string): ContainerMetric | undefined {
    return metricsById.get(id) ?? metricsByService.get(service) ?? metricsByName.get(name);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">Live Runtime Snapshot</h2>
          <p className="text-xs text-slate-400">
            Read-only container state and live resource metrics inspected via the execution agent.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            void query.refetch();
            void metricsQuery.refetch();
          }}
          disabled={query.isFetching || metricsQuery.isFetching}
          className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${
              query.isFetching || metricsQuery.isFetching ? "animate-spin" : ""
            }`}
          />
          Refresh
        </button>
      </div>

      {isMetricsUnavailable && !isUnavailable && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-950/30 px-3.5 py-2 text-xs text-amber-200"
        >
          <span className="inline-flex items-center gap-2">
            <ServerOff className="h-4 w-4 text-amber-400" />
            Live metrics temporarily unavailable (503 AGENT_UNAVAILABLE). Showing runtime snapshot.
          </span>
          <button
            type="button"
            onClick={() => void metricsQuery.refetch()}
            className="rounded border border-amber-500/40 px-2 py-0.5 font-medium hover:bg-amber-900/40"
          >
            Retry metrics
          </button>
        </div>
      )}

      {appWarnings.length > 0 && (
        <div className="space-y-1.5" role="alert">
          {appWarnings.map((w, idx) => (
            <div
              key={`${w.code}-${w.target}-${idx}`}
              className={`flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-xs ${
                w.severity === "critical"
                  ? "border-rose-500/40 bg-rose-950/30 text-rose-200"
                  : "border-amber-500/40 bg-amber-950/30 text-amber-200"
              }`}
            >
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              <StateBadge value={w.severity} />
              <span className="font-mono text-[11px] font-semibold">{w.code}</span>
              <span>{w.message}</span>
            </div>
          ))}
        </div>
      )}

      {isUnavailable ? (
        <EmptyState
          icon={<ServerOff className="h-5 w-5 text-amber-400" />}
          title="Execution agent unavailable"
          description="Execution agent or Docker is currently unavailable. Start hub-agent and retry inspection."
          action={
            <button
              type="button"
              onClick={() => {
                void query.refetch();
                void metricsQuery.refetch();
              }}
              className="rounded-md border border-slate-700 bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              Retry
            </button>
          }
        />
      ) : query.error != null ? (
        <ProblemAlert error={query.error} />
      ) : query.isLoading ? (
        <div className="py-12 text-center text-sm text-slate-400">Inspecting runtime…</div>
      ) : query.data ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="flex items-center gap-2">
              <span className="text-slate-400">Actual state:</span>
              <StateBadge value={query.data.actual_state} />
            </div>
            <div className="font-mono text-slate-400">
              deployment: {query.data.deployment_id ? query.data.deployment_id.slice(0, 8) : "—"}
            </div>
            <div className="font-mono text-slate-400">
              source_rev: {query.data.source_rev ? query.data.source_rev.slice(0, 12) : "—"}
            </div>
          </div>

          {query.data.containers.length === 0 ? (
            <EmptyState
              icon={<Activity className="h-5 w-5" />}
              title="No running containers"
              description="No managed containers are currently present for this application."
            />
          ) : (
            <div className="grid gap-4">
              {query.data.containers.map((c) => {
                const metric = findMetric(c.id, c.service, c.name);
                const targetKey = `${app.app_id}/${c.service || c.name}`;
                const hasRestartLoop = appWarnings.some(
                  (w) =>
                    w.code === "RESTART_LOOP" &&
                    (w.target === targetKey || w.target === `${app.app_id}/${c.name}`),
                );
                const memPct = metric?.mem_percent ?? null;
                const memBarColor =
                  memPct !== null && memPct >= 95
                    ? "bg-rose-500"
                    : memPct !== null && memPct >= 85
                      ? "bg-amber-500"
                      : "bg-emerald-500";

                return (
                  <div
                    key={c.id}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="font-mono text-sm font-medium text-slate-100">{c.name}</div>
                        <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                          service: {c.service || "—"} • id: {c.id}
                          {c.is_entrypoint ? " • entrypoint" : ""}
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {metric?.oom_killed && (
                          <span className="inline-flex items-center rounded-md border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-xs font-semibold text-rose-200">
                            OOM Killed
                          </span>
                        )}
                        {hasRestartLoop && (
                          <span className="inline-flex items-center rounded-md border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-xs font-semibold text-rose-200">
                            Restart Loop
                          </span>
                        )}
                        <StateBadge value={c.state} />
                        <StateBadge value={c.health_status} />
                      </div>
                    </div>

                    {metric && (
                      <div className="mt-3 grid gap-3 rounded-lg border border-slate-800/80 bg-slate-950/50 p-3 sm:grid-cols-2 lg:grid-cols-4">
                        <div>
                          <div className="text-[11px] text-slate-500">CPU</div>
                          <div className="mt-0.5 font-mono text-slate-100 tabular-nums">
                            {metric.cpu_percent !== null ? `${metric.cpu_percent.toFixed(1)}%` : "—"}
                            {metric.cpu_limit_cores !== null && (
                              <span className="text-slate-500"> / {metric.cpu_limit_cores}c</span>
                            )}
                          </div>
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-500">
                            <span>Memory</span>
                            <span className="font-mono text-slate-300 tabular-nums">
                              {memPct !== null ? `${memPct.toFixed(1)}%` : "—"}
                            </span>
                          </div>
                          <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                            <div
                              className={`h-full transition-all ${memBarColor}`}
                              data-testid={`mem-bar-${c.service || c.id}`}
                              style={{ width: `${Math.min(100, memPct ?? 0)}%` }}
                            />
                          </div>
                          <div className="mt-1 font-mono text-[10px] text-slate-400 tabular-nums">
                            {formatBytes(metric.mem_usage_bytes)} / {formatBytes(metric.mem_limit_bytes)}
                          </div>
                        </div>

                        <div>
                          <div className="text-[11px] text-slate-500">PIDs / Uptime</div>
                          <div className="mt-0.5 font-mono text-slate-200 tabular-nums">
                            {metric.pids_current ?? "—"} / {metric.pids_limit ?? "—"}
                          </div>
                          <div className="font-mono text-[10px] text-slate-500">
                            up {formatUptime(metric.uptime_seconds)}
                          </div>
                        </div>

                        <div>
                          <div className="text-[11px] text-slate-500">Network I/O</div>
                          <div className="mt-0.5 font-mono text-slate-200 tabular-nums">
                            RX {formatBytes(metric.net_rx_bytes)}
                          </div>
                          <div className="font-mono text-[10px] text-slate-500 tabular-nums">
                            TX {formatBytes(metric.net_tx_bytes)}
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="mt-3 grid gap-3 border-t border-slate-800/70 pt-3 sm:grid-cols-2 lg:grid-cols-3">
                      <div>
                        <div className="text-[11px] text-slate-500">Image</div>
                        <div className="break-all font-mono text-slate-200">{c.image_ref ?? "—"}</div>
                        {c.image_digests.length > 0 && (
                          <div
                            className="mt-0.5 truncate font-mono text-[10px] text-slate-500"
                            title={c.image_digests[0]}
                          >
                            {c.image_digests[0]}
                          </div>
                        )}
                      </div>
                      <div>
                        <div className="text-[11px] text-slate-500">Restart Count</div>
                        <div className="font-mono text-slate-200 tabular-nums">{c.restart_count}</div>
                      </div>
                      <div>
                        <div className="text-[11px] text-slate-500">Networks</div>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {c.networks.map((net) => (
                            <span
                              key={net}
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                                net === "hub_ingress"
                                  ? "border-emerald-500/40 bg-emerald-950/40 text-emerald-300"
                                  : "border-slate-700 bg-slate-800/60 text-slate-300"
                              }`}
                            >
                              {net}
                            </span>
                          ))}
                        </div>
                      </div>
                      <div className="sm:col-span-2 lg:col-span-3">
                        <div className="text-[11px] text-slate-500">Volumes</div>
                        <div className="mt-1 font-mono text-[11px] text-slate-300">
                          {c.named_volumes.length > 0
                            ? c.named_volumes.map(formatVolume).join(", ")
                            : "None"}
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
