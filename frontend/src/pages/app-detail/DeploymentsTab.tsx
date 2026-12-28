import { useEffect, useMemo, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { History, RotateCcw } from "lucide-react";
import { deploymentsApi } from "../../api/endpoints";
import type { AppDetail, DeploymentSummary } from "../../api/types";
import { CursorLoadMore } from "../../components/CursorLoadMore";
import { EmptyState } from "../../components/EmptyState";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function DeploymentsTab({
  app,
  isDeploymentActive,
  onDeploymentStarted,
  initialInspectId,
  onClearInitialInspect,
}: {
  app: AppDetail;
  isDeploymentActive: boolean;
  onDeploymentStarted: (deploymentId: string) => void;
  initialInspectId: string | null;
  onClearInitialInspect: () => void;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [rollbackTarget, setRollbackTarget] = useState<DeploymentSummary | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (initialInspectId) {
      setSelectedId(initialInspectId);
      onClearInitialInspect();
    }
  }, [initialInspectId, onClearInitialInspect]);

  const listQuery = useInfiniteQuery({
    queryKey: ["deployments", app.app_id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => deploymentsApi.list(app.app_id, { limit: 20, cursor: pageParam }),
    getNextPageParam: (lastPage) =>
      lastPage.pagination.has_more ? lastPage.pagination.next_cursor : undefined,
  });

  const detailQuery = useQuery({
    queryKey: ["deployment-detail", selectedId],
    queryFn: () => deploymentsApi.get(selectedId!),
    enabled: Boolean(selectedId),
  });

  const items = useMemo<DeploymentSummary[]>(
    () => listQuery.data?.pages.flatMap((p) => p.items) ?? [],
    [listQuery.data],
  );

  async function confirmRollback() {
    if (!rollbackTarget) return;
    setActionError(null);
    setSubmitting(true);
    try {
      const res = await deploymentsApi.rollback(app.app_id, rollbackTarget.id);
      setRollbackTarget(null);
      setSelectedId(null);
      if (res.deployment_id) {
        onDeploymentStarted(res.deployment_id);
      }
    } catch (err) {
      setRollbackTarget(null);
      setActionError(err);
    } finally {
      setSubmitting(false);
    }
  }

  const detail = detailQuery.data;
  const effCfg = detail?.effective_config ?? {};
  const overrideVer = effCfg["config_override_version"];
  const overrideSha = effCfg["config_override_sha256"];
  const clampedFields = Array.isArray(effCfg["clamped_fields"])
    ? (effCfg["clamped_fields"] as string[])
    : [];

  return (
    <div className="space-y-4">
      {actionError != null && <ProblemAlert error={actionError} />}
      {listQuery.error != null && <ProblemAlert error={listQuery.error} />}

      {listQuery.isLoading ? (
        <div className="py-12 text-center text-sm text-slate-400">Loading deployments…</div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<History className="h-5 w-5" />}
          title="No deployments yet"
          description="Trigger Deploy from the Overview tab to create the first deployment provenance record."
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-3 font-medium">Action</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 font-medium">Revision</th>
                  <th className="px-4 py-3 font-medium">Failure</th>
                  <th className="px-4 py-3 font-medium">Created</th>
                  <th className="px-4 py-3 font-medium">Finished</th>
                  <th className="px-4 py-3 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {items.map((dep) => (
                  <tr
                    key={dep.id}
                    className="cursor-pointer transition hover:bg-slate-800/30"
                    onClick={() => setSelectedId(dep.id)}
                  >
                    <td className="px-4 py-3">
                      <StateBadge value={dep.action} />
                    </td>
                    <td className="px-4 py-3">
                      <StateBadge value={dep.status} />
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300" title={dep.source_revision ?? ""}>
                      {dep.source_revision ? dep.source_revision.slice(0, 12) : "—"}
                    </td>
                    <td className="px-4 py-3 text-rose-300/90">
                      {dep.failure_phase || dep.error_code
                        ? `${dep.failure_phase ?? "error"} / ${dep.error_code ?? ""}`
                        : "—"}
                    </td>
                    <td className="px-4 py-3 text-slate-400 tabular-nums">
                      {formatTs(dep.created_at)}
                    </td>
                    <td className="px-4 py-3 text-slate-400 tabular-nums">
                      {formatTs(dep.finished_at)}
                    </td>
                    <td
                      className="px-4 py-3 text-right"
                      onClick={(ev) => ev.stopPropagation()}
                    >
                      {dep.status === "succeeded" && (
                        <button
                          type="button"
                          disabled={isDeploymentActive}
                          onClick={() => setRollbackTarget(dep)}
                          className="inline-flex items-center gap-1 rounded border border-violet-500/40 px-2.5 py-1 text-[11px] font-medium text-violet-200 hover:bg-violet-900/30 disabled:opacity-40"
                        >
                          <RotateCcw className="h-3 w-3" />
                          Rollback
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <CursorLoadMore
            hasMore={Boolean(listQuery.hasNextPage)}
            loading={listQuery.isFetchingNextPage}
            onLoadMore={() => void listQuery.fetchNextPage()}
            loadedCount={items.length}
          />
        </div>
      )}

      <Modal
        open={Boolean(selectedId)}
        onClose={() => setSelectedId(null)}
        title="Deployment Details"
        subtitle={selectedId ?? undefined}
        drawer
      >
        {detailQuery.isLoading ? (
          <div className="py-8 text-center text-xs text-slate-400">Loading deployment…</div>
        ) : detailQuery.error != null ? (
          <ProblemAlert error={detailQuery.error} />
        ) : detail ? (
          <div className="space-y-5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <StateBadge value={detail.action} />
                <StateBadge value={detail.status} />
              </div>
              {detail.status === "succeeded" && (
                <button
                  type="button"
                  disabled={isDeploymentActive}
                  onClick={() => setRollbackTarget(detail)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-violet-500/40 px-3 py-1.5 text-xs font-medium text-violet-200 hover:bg-violet-900/30 disabled:opacity-40"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Rollback to this deployment
                </button>
              )}
            </div>

            {(detail.failure_phase || detail.error_code || detail.error_summary) && (
              <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-3 text-rose-100">
                <div className="font-medium">
                  Failure: {detail.failure_phase ?? "unknown"} ({detail.error_code ?? "error"})
                </div>
                {detail.error_summary && <p className="mt-1 opacity-90">{detail.error_summary}</p>}
              </div>
            )}

            <div className="grid gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-4 sm:grid-cols-2">
              <div>
                <div className="text-[11px] text-slate-500">source_revision</div>
                <div className="break-all font-mono text-slate-200">
                  {detail.source_revision ?? "—"}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-500">rollback_of_deployment_id</div>
                <div className="break-all font-mono text-slate-200">
                  {detail.rollback_of_deployment_id ?? "—"}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-500">manifest_sha256</div>
                <div className="break-all font-mono text-[11px] text-slate-300">
                  {detail.manifest_sha256}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-500">compose_sha256</div>
                <div className="break-all font-mono text-[11px] text-slate-300">
                  {detail.compose_sha256}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-500">override_sha256</div>
                <div className="break-all font-mono text-[11px] text-slate-300">
                  {detail.override_sha256 ?? "—"}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-500">config_override_version</div>
                <div className="font-mono text-slate-200">
                  {overrideVer !== undefined && overrideVer !== null ? `v${String(overrideVer)}` : "none"}
                  {overrideSha ? ` (${String(overrideSha).slice(0, 12)})` : ""}
                </div>
              </div>
              {clampedFields.length > 0 && (
                <div className="sm:col-span-2">
                  <div className="text-[11px] text-amber-400">clamped_fields</div>
                  <div className="font-mono text-amber-200">{clampedFields.join(", ")}</div>
                </div>
              )}
            </div>

            <div>
              <h3 className="mb-1.5 font-semibold text-slate-200">Image Tags</h3>
              <pre className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                {JSON.stringify(detail.image_tags, null, 2)}
              </pre>
            </div>

            <div>
              <h3 className="mb-1.5 font-semibold text-slate-200">Effective Config Snapshot</h3>
              <pre className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                {JSON.stringify(detail.effective_config, null, 2)}
              </pre>
            </div>

            <div>
              <h3 className="mb-1.5 font-semibold text-slate-200">Log Tail</h3>
              <pre className="max-h-72 overflow-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-slate-200 whitespace-pre-wrap">
                {detail.log_tail || "No log tail recorded."}
              </pre>
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(rollbackTarget)}
        onClose={() => setRollbackTarget(null)}
        title="Confirm Explicit Rollback"
        subtitle={rollbackTarget ? `Target deployment ${rollbackTarget.id}` : undefined}
      >
        <p className="text-xs text-slate-300">
          Rollback creates a <strong>new deployment record</strong> pinning the target deployment’s
          source revision and immutable image tags. Lovshik Hub never runs rollback automatically on
          failure.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => setRollbackTarget(null)}
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => void confirmRollback()}
            className="rounded-md bg-violet-500 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-violet-400 disabled:opacity-50"
          >
            {submitting ? "Starting…" : "Confirm rollback"}
          </button>
        </div>
      </Modal>
    </div>
  );
}
