import { useQuery } from "@tanstack/react-query";
import { Activity, RefreshCw, ServerOff } from "lucide-react";
import { HubProblemError } from "../../api/client";
import { runtimeApi } from "../../api/endpoints";
import type { AppDetail, RuntimeVolumeMount } from "../../api/types";
import { EmptyState } from "../../components/EmptyState";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

function formatVolume(vol: string | RuntimeVolumeMount): string {
  if (typeof vol === "string") return vol;
  const label = vol.name || vol.type || "volume";
  return vol.destination ? `${label} -> ${vol.destination}` : label;
}

export function RuntimeTab({ app }: { app: AppDetail }) {
  const query = useQuery({
    queryKey: ["runtime", app.app_id],
    queryFn: () => runtimeApi.get(app.app_id),
  });

  const isUnavailable =
    query.error instanceof HubProblemError &&
    (query.error.status === 503 || query.error.code === "AGENT_UNAVAILABLE");

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">Live Runtime Snapshot</h2>
          <p className="text-xs text-slate-400">
            Read-only container state inspected via the execution agent.
          </p>
        </div>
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

      {isUnavailable ? (
        <EmptyState
          icon={<ServerOff className="h-5 w-5 text-amber-400" />}
          title="Execution agent unavailable"
          description="Execution agent or Docker is currently unavailable. Start hub-agent and retry inspection."
          action={
            <button
              type="button"
              onClick={() => void query.refetch()}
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
              {query.data.containers.map((c) => (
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
                    <div className="flex items-center gap-2">
                      <StateBadge value={c.state} />
                      <StateBadge value={c.health_status} />
                    </div>
                  </div>

                  <div className="mt-3 grid gap-3 border-t border-slate-800/70 pt-3 sm:grid-cols-2 lg:grid-cols-3">
                    <div>
                      <div className="text-[11px] text-slate-500">Image</div>
                      <div className="break-all font-mono text-slate-200">{c.image_ref ?? "—"}</div>
                      {c.image_digests.length > 0 && (
                        <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500" title={c.image_digests[0]}>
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
              ))}
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
