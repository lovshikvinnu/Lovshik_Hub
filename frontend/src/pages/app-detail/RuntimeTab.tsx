import { useQuery } from "@tanstack/react-query";
import { Activity, RefreshCw, ServerOff } from "lucide-react";
import { HubProblemError } from "../../api/client";
import { observabilityApi, runtimeApi } from "../../api/endpoints";
import type { AppDetail, ContainerMetric, RuntimeVolumeMount } from "../../api/types";
import { Banner } from "../../components/Banner";
import { EmptyState } from "../../components/EmptyState";
import { MetricBar } from "../../components/MetricBar";
import { ProblemAlert } from "../../components/ProblemAlert";
import { SkeletonBar } from "../../components/Skeleton";
import { StateBadge } from "../../components/StateBadge";
import { formatBytes, formatUptime } from "../../lib/format";

function formatVolume(vol: string | RuntimeVolumeMount): string {
  if (typeof vol === "string") return vol;
  const label = vol.name || vol.type || "volume";
  return vol.destination ? `${label} -> ${vol.destination}` : label;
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
          <h2 className="text-[13px] font-semibold text-ink">Live Runtime Snapshot</h2>
          <p className="mt-0.5 text-xs text-ink-secondary">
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
          className="ui-btn-secondary"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${
              query.isFetching || metricsQuery.isFetching ? "animate-spin" : ""
            }`}
            strokeWidth={1.75}
            aria-hidden="true"
          />
          Refresh
        </button>
      </div>

      {isMetricsUnavailable && !isUnavailable && (
        <Banner
          tone="warning"
          role="status"
          action={
            <button
              type="button"
              onClick={() => void metricsQuery.refetch()}
              className="ui-btn-secondary py-1 text-[11px]"
            >
              Retry metrics
            </button>
          }
        >
          Live metrics temporarily unavailable (503 AGENT_UNAVAILABLE). Showing runtime snapshot.
        </Banner>
      )}

      {appWarnings.length > 0 && (
        <div className="space-y-1.5">
          {appWarnings.map((w, idx) => (
            <Banner
              key={`${w.code}-${w.target}-${idx}`}
              tone={w.severity === "critical" ? "critical" : "warning"}
            >
              <span className="inline-flex flex-wrap items-center gap-2">
                <StateBadge value={w.severity} />
                <span className="font-mono text-[11px] font-medium text-ink">{w.code}</span>
                <span className="text-ink-secondary">{w.message}</span>
              </span>
            </Banner>
          ))}
        </div>
      )}

      {isUnavailable ? (
        <EmptyState
          icon={<ServerOff className="h-5 w-5 text-[var(--status-warning)]" strokeWidth={1.5} aria-hidden="true" />}
          title="Execution agent unavailable"
          description="Execution agent or Docker is currently unavailable. Start hub-agent and retry inspection."
          action={
            <button
              type="button"
              onClick={() => {
                void query.refetch();
                void metricsQuery.refetch();
              }}
              className="ui-btn-secondary"
            >
              Retry
            </button>
          }
        />
      ) : query.error != null ? (
        <ProblemAlert error={query.error} />
      ) : query.isLoading ? (
        <div className="space-y-3" role="status" aria-label="Inspecting runtime">
          <SkeletonBar className="h-10 w-full" />
          <SkeletonBar className="h-32 w-full" />
        </div>
      ) : query.data ? (
        <div className="space-y-4">
          <div className="ui-panel flex flex-wrap items-center gap-x-5 gap-y-2 px-4 py-2.5 text-xs">
            <div className="flex items-center gap-2">
              <span className="text-ink-muted">Actual</span>
              <StateBadge value={query.data.actual_state} />
            </div>
            <div className="font-mono text-[11px] text-ink-secondary tabular-nums">
              <span className="text-ink-muted">deployment </span>
              {query.data.deployment_id ? query.data.deployment_id.slice(0, 8) : "—"}
            </div>
            <div className="font-mono text-[11px] text-ink-secondary tabular-nums">
              <span className="text-ink-muted">source_rev </span>
              {query.data.source_rev ? query.data.source_rev.slice(0, 12) : "—"}
            </div>
          </div>

          {query.data.containers.length === 0 ? (
            <EmptyState
              icon={<Activity className="h-5 w-5" strokeWidth={1.5} aria-hidden="true" />}
              title="No running containers"
              description="No managed containers are currently present for this application."
            />
          ) : (
            <div className="ui-panel divide-y divide-hairline overflow-hidden">
              {query.data.containers.map((c) => {
                const metric = findMetric(c.id, c.service, c.name);
                const targetKey = `${app.app_id}/${c.service || c.name}`;
                const hasRestartLoop = appWarnings.some(
                  (w) =>
                    w.code === "RESTART_LOOP" &&
                    (w.target === targetKey || w.target === `${app.app_id}/${c.name}`),
                );
                const memPct = metric?.mem_percent ?? null;

                return (
                  <div key={c.id} className="space-y-3.5 p-4 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="font-mono text-xs font-semibold text-ink">{c.name}</div>
                        <div className="mt-0.5 font-mono text-[11px] text-ink-muted tabular-nums">
                          service: {c.service || "—"} · id: {c.id}
                          {c.is_entrypoint ? " · entrypoint" : ""}
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {metric?.oom_killed && (
                          <span className="inline-flex items-center rounded border border-[var(--status-critical-border)] bg-[var(--status-critical-bg)] px-1.5 py-0.5 text-[11px] font-medium leading-none text-[var(--status-critical-text)]">
                            OOM Killed
                          </span>
                        )}
                        {hasRestartLoop && (
                          <span className="inline-flex items-center rounded border border-[var(--status-critical-border)] bg-[var(--status-critical-bg)] px-1.5 py-0.5 text-[11px] font-medium leading-none text-[var(--status-critical-text)]">
                            Restart Loop
                          </span>
                        )}
                        <StateBadge value={c.state} />
                        <StateBadge value={c.health_status} />
                      </div>
                    </div>

                    {metric && (
                      <div className="grid gap-px overflow-hidden rounded-md border border-hairline bg-hairline sm:grid-cols-2 lg:grid-cols-4">
                        <div className="bg-canvas px-3 py-2.5">
                          <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                            CPU
                          </div>
                          <div className="mt-1 font-mono text-xs text-ink tabular-nums">
                            {metric.cpu_percent !== null ? `${metric.cpu_percent.toFixed(1)}%` : "—"}
                            {metric.cpu_limit_cores !== null && (
                              <span className="text-ink-muted"> / {metric.cpu_limit_cores}c</span>
                            )}
                          </div>
                        </div>

                        <div className="bg-canvas px-3 py-2.5">
                          <div className="flex items-center justify-between text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                            <span>Memory</span>
                            <span className="font-mono text-ink-secondary tabular-nums">
                              {memPct !== null ? `${memPct.toFixed(1)}%` : "—"}
                            </span>
                          </div>
                          <div className="mt-1.5">
                            <MetricBar
                              value={memPct}
                              max={100}
                              warningAt={85}
                              criticalAt={95}
                              label={`${c.service || c.name} memory usage`}
                              testId={`mem-bar-${c.service || c.id}`}
                            />
                          </div>
                          <div className="mt-1 font-mono text-[10px] text-ink-muted tabular-nums">
                            {formatBytes(metric.mem_usage_bytes)} / {formatBytes(metric.mem_limit_bytes)}
                          </div>
                        </div>

                        <div className="bg-canvas px-3 py-2.5">
                          <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                            PIDs / Uptime
                          </div>
                          <div className="mt-1 font-mono text-xs text-ink tabular-nums">
                            {metric.pids_current ?? "—"} / {metric.pids_limit ?? "—"}
                          </div>
                          <div className="font-mono text-[10px] text-ink-muted tabular-nums">
                            up {formatUptime(metric.uptime_seconds)}
                          </div>
                        </div>

                        <div className="bg-canvas px-3 py-2.5">
                          <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                            Network I/O
                          </div>
                          <div className="mt-1 font-mono text-xs text-ink tabular-nums">
                            RX {formatBytes(metric.net_rx_bytes)}
                          </div>
                          <div className="font-mono text-[10px] text-ink-muted tabular-nums">
                            TX {formatBytes(metric.net_tx_bytes)}
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="grid gap-3 border-t border-hairline pt-3 sm:grid-cols-2 lg:grid-cols-3">
                      <div>
                        <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                          Image
                        </div>
                        <div className="mt-0.5 break-all font-mono text-[11px] text-ink">
                          {c.image_ref ?? "—"}
                        </div>
                        {c.image_digests.length > 0 && (
                          <div
                            className="mt-0.5 truncate font-mono text-[10px] text-ink-muted"
                            title={c.image_digests[0]}
                          >
                            {c.image_digests[0]}
                          </div>
                        )}
                      </div>
                      <div>
                        <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                          Restart Count
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-ink tabular-nums">
                          {c.restart_count}
                        </div>
                      </div>
                      <div>
                        <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                          Networks
                        </div>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {c.networks.map((net) => (
                            <span
                              key={net}
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] leading-none ${
                                net === "hub_ingress"
                                  ? "border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] text-[var(--status-healthy-text)]"
                                  : "border-hairline bg-subtle text-ink-secondary"
                              }`}
                            >
                              {net}
                            </span>
                          ))}
                        </div>
                      </div>
                      <div className="sm:col-span-2 lg:col-span-3">
                        <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                          Volumes
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-ink-secondary">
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
