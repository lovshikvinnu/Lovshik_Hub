import { useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown, ChevronUp } from "lucide-react";
import type { SystemStatusResponse } from "../../api/types";
import { MetricBar } from "../../components/MetricBar";
import { Skeleton } from "../../components/Skeleton";
import { formatBytes, formatGiB } from "../../lib/format";
import { formatAgeShort } from "./overviewHealth";

export function HostTelemetryHero({
  status,
  isLoading,
  hasError,
}: {
  status: SystemStatusResponse | undefined;
  isLoading: boolean;
  hasError: boolean;
}) {
  const [cpuExpanded, setCpuExpanded] = useState(false);
  const [ramExpanded, setRamExpanded] = useState(false);

  const isStale = Boolean(status && hasError);
  const snapshotAge = formatAgeShort(status?.collected_at);
  const host = status?.agent_reachable ? status.host : null;
  const cpuPct = host?.cpu_percent ?? null;
  const ramPct =
    host && host.memory.total_bytes > 0
      ? (host.memory.used_bytes / host.memory.total_bytes) * 100
      : null;

  const provenanceText = !status && isLoading
    ? "Connecting to telemetry…"
    : !status
      ? "telemetry unavailable"
      : !status.agent_reachable
        ? "agent offline"
        : isStale
          ? `cached${snapshotAge ? ` · ${snapshotAge}` : ""}`
          : snapshotAge
            ? `live · updated ${snapshotAge}`
            : "live snapshot";

  return (
    <section
      aria-label="Host telemetry"
      className="ui-panel overflow-hidden"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-5 py-2.5">
        <h2 className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
          Host Telemetry
        </h2>
        <div className="flex items-center gap-3 text-[11px] font-mono text-ink-muted tabular-nums">
          <span>{provenanceText}</span>
          <Link
            to="/system"
            className="font-sans text-[11px] font-medium text-accent-text transition-colors hover:text-ink"
          >
            System →
          </Link>
        </div>
      </div>

      <div className="grid divide-y divide-hairline md:grid-cols-2 md:divide-x md:divide-y-0">
        {/* CPU Column */}
        <div className="flex flex-col justify-between p-5 lg:p-6">
          <div>
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                CPU
              </span>
              {host && host.load_avg.length > 0 && (
                <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                  load {host.load_avg.map((v) => v.toFixed(2)).join(" ")}
                </span>
              )}
            </div>

            <div className="mt-2.5">
              {isLoading && !status ? (
                <Skeleton className="h-10 w-28" />
              ) : (
                <div className="font-mono text-[34px] font-semibold leading-none tracking-[-0.03em] text-ink tabular-nums lg:text-[40px]">
                  {cpuPct != null ? `${cpuPct.toFixed(1)}%` : "—"}
                </div>
              )}
            </div>

            <div className="mt-2 text-xs text-ink-secondary tabular-nums">
              {host
                ? `${host.cpu_count} cores${isStale ? " · cached" : ""}`
                : status && !status.agent_reachable
                  ? "agent offline"
                  : hasError
                    ? "telemetry unavailable"
                    : "not available"}
            </div>

            <div className="mt-4">
              {cpuPct != null ? (
                <MetricBar
                  value={cpuPct}
                  label="CPU utilization"
                  warningAt={80}
                  criticalAt={95}
                />
              ) : (
                <div className="h-1 w-full rounded-full bg-subtle" aria-hidden="true" />
              )}
            </div>
          </div>

          <div className="mt-4 border-t border-hairline pt-3">
            <button
              type="button"
              aria-expanded={cpuExpanded}
              aria-controls="overview-cpu-history"
              onClick={() => setCpuExpanded((v) => !v)}
              className="flex w-full items-center justify-between text-left text-[11px] font-medium text-ink-secondary transition-colors hover:text-ink"
            >
              <span>CPU history & breakdown</span>
              {cpuExpanded ? (
                <ChevronUp className="h-3.5 w-3.5 text-ink-muted" strokeWidth={1.75} aria-hidden="true" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 text-ink-muted" strokeWidth={1.75} aria-hidden="true" />
              )}
            </button>
            {cpuExpanded && (
              <div
                id="overview-cpu-history"
                className="mt-3 space-y-2 rounded-md border border-hairline bg-canvas/60 px-3.5 py-3 text-[11px] leading-5 text-ink-secondary"
              >
                <p>
                  No retained historical CPU time-series is available. The existing telemetry API
                  returns point-in-time snapshots only, and no historical collection pipeline is
                  configured.
                </p>
                {host && (
                  <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-hairline pt-2 font-mono text-ink tabular-nums">
                    <span>cores: {host.cpu_count}</span>
                    {host.load_avg.length >= 3 && (
                      <span>
                        1m/5m/15m: {host.load_avg.map((v) => v.toFixed(2)).join(" / ")}
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Memory Column */}
        <div className="flex flex-col justify-between p-5 lg:p-6">
          <div>
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-muted">
                RAM
              </span>
              {ramPct != null && (
                <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                  {ramPct.toFixed(1)}% used
                </span>
              )}
            </div>

            <div className="mt-2.5">
              {isLoading && !status ? (
                <Skeleton className="h-10 w-44" />
              ) : (
                <div className="font-mono text-[30px] font-semibold leading-none tracking-[-0.03em] text-ink tabular-nums lg:text-[36px]">
                  {host
                    ? `${formatGiB(host.memory.available_bytes)} / ${formatGiB(host.memory.total_bytes)}`
                    : "—"}
                </div>
              )}
            </div>

            <div className="mt-2 text-xs text-ink-secondary">
              {host
                ? `GiB available / total${isStale ? " · cached" : ""}`
                : status && !status.agent_reachable
                  ? "agent offline"
                  : hasError
                    ? "telemetry unavailable"
                    : "not available"}
            </div>

            <div className="mt-4">
              {ramPct != null ? (
                <MetricBar
                  value={ramPct}
                  label="Memory utilization"
                  warningAt={85}
                  criticalAt={95}
                />
              ) : (
                <div className="h-1 w-full rounded-full bg-subtle" aria-hidden="true" />
              )}
            </div>
          </div>

          <div className="mt-4 border-t border-hairline pt-3">
            <button
              type="button"
              aria-expanded={ramExpanded}
              aria-controls="overview-ram-history"
              onClick={() => setRamExpanded((v) => !v)}
              className="flex w-full items-center justify-between text-left text-[11px] font-medium text-ink-secondary transition-colors hover:text-ink"
            >
              <span>Memory history & breakdown</span>
              {ramExpanded ? (
                <ChevronUp className="h-3.5 w-3.5 text-ink-muted" strokeWidth={1.75} aria-hidden="true" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5 text-ink-muted" strokeWidth={1.75} aria-hidden="true" />
              )}
            </button>
            {ramExpanded && (
              <div
                id="overview-ram-history"
                className="mt-3 space-y-2 rounded-md border border-hairline bg-canvas/60 px-3.5 py-3 text-[11px] leading-5 text-ink-secondary"
              >
                <p>
                  No retained historical memory time-series is available. The existing telemetry API
                  returns point-in-time snapshots only, and no historical collection pipeline is
                  configured.
                </p>
                {host && (
                  <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-hairline pt-2 font-mono text-ink tabular-nums">
                    <span>used: {formatBytes(host.memory.used_bytes)}</span>
                    <span>avail: {formatBytes(host.memory.available_bytes)}</span>
                    <span>
                      swap: {formatBytes(host.memory.swap_used_bytes)} /{" "}
                      {formatBytes(host.memory.swap_total_bytes)}
                    </span>
                    {status?.memory_budget && (
                      <span>
                        budget: {formatGiB(status.memory_budget.allocated_limits_mb * 1024 * 1024)} /{" "}
                        {formatGiB(status.memory_budget.allocatable_mb * 1024 * 1024)} GiB
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
