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
        <div className="py-12 text-center text-xs text-ink-secondary">Loading deployments…</div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<History className="h-5 w-5" strokeWidth={1.5} />}
          title="No deployments yet"
          description="Trigger Deploy from the Overview tab to create the first deployment provenance record."
        />
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th className="ui-th">Action</th>
                  <th className="ui-th">Status</th>
                  <th className="ui-th">Revision</th>
                  <th className="ui-th">Failure</th>
                  <th className="ui-th">Created</th>
                  <th className="ui-th">Finished</th>
                  <th className="ui-th text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {items.map((dep) => (
                  <tr
                    key={dep.id}
                    className="cursor-pointer transition-colors hover:bg-subtle"
                    onClick={() => setSelectedId(dep.id)}
                  >
                    <td className="ui-td">
                      <StateBadge value={dep.action} />
                    </td>
                    <td className="ui-td">
                      <StateBadge value={dep.status} />
                    </td>
                    <td
                      className="ui-td ui-mono-id text-ink-secondary"
                      title={dep.source_revision ?? ""}
                    >
                      {dep.source_revision ? dep.source_revision.slice(0, 12) : "—"}
                    </td>
                    <td className="ui-td text-[var(--status-critical-text)]">
                      {dep.failure_phase || dep.error_code
                        ? `${dep.failure_phase ?? "error"} / ${dep.error_code ?? ""}`
                        : "—"}
                    </td>
                    <td className="ui-td text-ink-secondary tabular-nums">
                      {formatTs(dep.created_at)}
                    </td>
                    <td className="ui-td text-ink-secondary tabular-nums">
                      {formatTs(dep.finished_at)}
                    </td>
                    <td
                      className="ui-td text-right"
                      onClick={(ev) => ev.stopPropagation()}
                    >
                      {dep.status === "succeeded" && (
                        <button
                          type="button"
                          disabled={isDeploymentActive}
                          onClick={() => setRollbackTarget(dep)}
                          className="ui-btn-secondary py-1 text-[11px]"
                        >
                          <RotateCcw className="h-3 w-3" strokeWidth={1.75} />
                          Rollback
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="border-t border-hairline">
            <CursorLoadMore
              hasMore={Boolean(listQuery.hasNextPage)}
              loading={listQuery.isFetchingNextPage}
              onLoadMore={() => void listQuery.fetchNextPage()}
              loadedCount={items.length}
            />
          </div>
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
          <div className="py-8 text-center text-xs text-ink-secondary">Loading deployment…</div>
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
                  className="ui-btn-secondary"
                >
                  <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Rollback to this deployment
                </button>
              )}
            </div>

            {(detail.failure_phase || detail.error_code || detail.error_summary) && (
              <div className="rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-subtle p-3 text-xs">
                <div className="font-mono text-[11px] font-medium text-[var(--status-critical-text)]">
                  Failure: {detail.failure_phase ?? "unknown"} ({detail.error_code ?? "error"})
                </div>
                {detail.error_summary && (
                  <p className="mt-1 text-ink-secondary">{detail.error_summary}</p>
                )}
              </div>
            )}

            <div className="overflow-hidden rounded-md border border-hairline bg-canvas">
              <table className="w-full text-left text-xs">
                <tbody className="divide-y divide-hairline">
                  <tr>
                    <th className="w-44 px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      source_revision
                    </th>
                    <td className="break-all px-3.5 py-2 font-mono text-[11px] text-ink tabular-nums">
                      {detail.source_revision ?? "—"}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      rollback_of_deployment_id
                    </th>
                    <td className="break-all px-3.5 py-2 font-mono text-[11px] text-ink tabular-nums">
                      {detail.rollback_of_deployment_id ?? "—"}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      manifest_sha256
                    </th>
                    <td className="break-all px-3.5 py-2 font-mono text-[11px] text-ink-secondary tabular-nums">
                      {detail.manifest_sha256}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      compose_sha256
                    </th>
                    <td className="break-all px-3.5 py-2 font-mono text-[11px] text-ink-secondary tabular-nums">
                      {detail.compose_sha256}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      override_sha256
                    </th>
                    <td className="break-all px-3.5 py-2 font-mono text-[11px] text-ink-secondary tabular-nums">
                      {detail.override_sha256 ?? "—"}
                    </td>
                  </tr>
                  <tr>
                    <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-ink-muted">
                      config_override_version
                    </th>
                    <td className="px-3.5 py-2 font-mono text-[11px] text-ink tabular-nums">
                      {overrideVer !== undefined && overrideVer !== null
                        ? `v${String(overrideVer)}`
                        : "none"}
                      {overrideSha ? ` (${String(overrideSha).slice(0, 12)})` : ""}
                    </td>
                  </tr>
                  {clampedFields.length > 0 && (
                    <tr>
                      <th className="px-3.5 py-2 font-mono text-[11px] font-normal text-[var(--status-warning-text)]">
                        clamped_fields
                      </th>
                      <td className="px-3.5 py-2 font-mono text-[11px] text-[var(--status-warning-text)]">
                        {clampedFields.join(", ")}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>

            <div>
              <h3 className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Image Tags
              </h3>
              <pre className="overflow-x-auto rounded-md border border-hairline bg-canvas p-3 font-mono text-[11px] leading-relaxed text-ink">
                {JSON.stringify(detail.image_tags, null, 2)}
              </pre>
            </div>

            <div>
              <h3 className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Effective Config Snapshot
              </h3>
              <pre className="overflow-x-auto rounded-md border border-hairline bg-canvas p-3 font-mono text-[11px] leading-relaxed text-ink">
                {JSON.stringify(detail.effective_config, null, 2)}
              </pre>
            </div>

            <div>
              <h3 className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                Log Tail
              </h3>
              <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md border border-hairline bg-canvas p-3 font-mono text-[11px] leading-relaxed text-ink">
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
        <p className="text-xs leading-relaxed text-ink-secondary">
          Rollback creates a <strong className="font-medium text-ink">new deployment record</strong>{" "}
          pinning the target deployment’s source revision and immutable image tags. Lovshik Hub never
          runs rollback automatically on failure.
        </p>
        <div className="mt-5 flex justify-end gap-2 border-t border-hairline pt-3.5">
          <button
            type="button"
            onClick={() => setRollbackTarget(null)}
            className="ui-btn-secondary"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => void confirmRollback()}
            className="ui-btn-primary"
          >
            {submitting ? "Starting…" : "Confirm rollback"}
          </button>
        </div>
      </Modal>
    </div>
  );
}
