import type { BackupResponse } from "../../api/types";
import { CursorLoadMore } from "../../components/CursorLoadMore";
import { SkeletonRows } from "../../components/Skeleton";
import { StateBadge } from "../../components/StateBadge";
import { formatBytes, formatTimestamp } from "../../lib/format";

export interface BackupFilterState {
  layer: string;
  appId: string;
  status: string;
  trigger: string;
  backend: string;
}

export function BackupHistorySection({
  backups,
  loading,
  filters,
  onFiltersChange,
  hasMore,
  loadingMore,
  onLoadMore,
  onOpenRestore,
}: {
  backups: BackupResponse[];
  loading: boolean;
  filters: BackupFilterState;
  onFiltersChange: (next: BackupFilterState) => void;
  hasMore: boolean;
  loadingMore: boolean;
  onLoadMore: () => void;
  onOpenRestore: (backup: BackupResponse, mode: "drill" | "stage" | "live") => void;
}) {
  return (
    <section className="ui-panel overflow-hidden text-xs">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline bg-subtle px-4 py-2.5">
        <div>
          <h2 className="text-[13px] font-semibold text-ink">Backup History</h2>
          <p className="mt-0.5 text-[11px] text-ink-muted">
            Layer 1 control-plane live cutover runs offline via CLI after staging (never hot
            online).
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter by layer"
            value={filters.layer}
            onChange={(e) => onFiltersChange({ ...filters, layer: e.target.value })}
            className="ui-input w-auto py-1 text-[11px]"
          >
            <option value="">All layers</option>
            <option value="layer1">layer1</option>
            <option value="layer2">layer2</option>
          </select>
          <input
            type="text"
            aria-label="Filter by app ID"
            placeholder="app_id"
            value={filters.appId}
            onChange={(e) => onFiltersChange({ ...filters, appId: e.target.value })}
            className="ui-input w-28 py-1 font-mono text-[11px]"
          />
          <select
            aria-label="Filter by status"
            value={filters.status}
            onChange={(e) => onFiltersChange({ ...filters, status: e.target.value })}
            className="ui-input w-auto py-1 text-[11px]"
          >
            <option value="">All statuses</option>
            <option value="queued">queued</option>
            <option value="running">running</option>
            <option value="succeeded">succeeded</option>
            <option value="failed">failed</option>
            <option value="pruned">pruned</option>
          </select>
          <select
            aria-label="Filter by trigger"
            value={filters.trigger}
            onChange={(e) => onFiltersChange({ ...filters, trigger: e.target.value })}
            className="ui-input w-auto py-1 text-[11px]"
          >
            <option value="">All triggers</option>
            <option value="manual">manual</option>
            <option value="scheduled">scheduled</option>
            <option value="pre_restore_safety">pre_restore_safety</option>
          </select>
          <select
            aria-label="Filter by backend"
            value={filters.backend}
            onChange={(e) => onFiltersChange({ ...filters, backend: e.target.value })}
            className="ui-input w-auto py-1 text-[11px]"
          >
            <option value="">All backends</option>
            <option value="local">local</option>
            <option value="s3">s3</option>
          </select>
        </div>
      </div>

      {loading ? (
        <SkeletonRows rows={4} columns={6} />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs [&_td]:px-3 [&_th]:px-3">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th scope="col" className="ui-th">Created</th>
                <th scope="col" className="ui-th">Layer</th>
                <th scope="col" className="ui-th">App</th>
                <th scope="col" className="ui-th">Trigger</th>
                <th scope="col" className="ui-th">Status</th>
                <th scope="col" className="ui-th">Snapshot</th>
                <th scope="col" className="ui-th">Size / Files</th>
                <th scope="col" className="ui-th">Hook</th>
                <th scope="col" className="ui-th">Verified</th>
                <th scope="col" className="ui-th sticky right-0 bg-surface text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {backups.length === 0 ? (
                <tr>
                  <td colSpan={10} className="px-4 py-8 text-center text-ink-muted">
                    No backups recorded yet.
                  </td>
                </tr>
              ) : (
                backups.map((b) => (
                  <tr key={b.id} className="group hover:bg-subtle">
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {formatTimestamp(b.created_at)}
                    </td>
                    <td className="ui-td">
                      <div className="flex flex-wrap items-center gap-1">
                        <StateBadge value={b.layer} />
                        <StateBadge value={b.repo_backend} />
                      </div>
                    </td>
                    <td className="ui-td ui-mono-id text-ink">{b.app_id ?? "hub"}</td>
                    <td className="ui-td whitespace-nowrap text-ink-secondary">{b.trigger_type}</td>
                    <td className="ui-td whitespace-nowrap">
                      <StateBadge value={b.status} />
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {b.restic_snapshot_id ? b.restic_snapshot_id.slice(0, 12) : "—"}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {formatBytes(b.size_bytes)} / {b.files_count ?? "—"}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {b.hook_executed ? `exit ${b.hook_exit_code ?? "?"}` : "—"}
                    </td>
                    <td className="ui-td">
                      <div className="flex flex-wrap gap-1">
                        {b.last_verified_at && (
                          <span className="whitespace-nowrap rounded border border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-healthy-text)]">
                            Repo Checked
                          </span>
                        )}
                        {b.restore_verified_at && (
                          <span className="whitespace-nowrap rounded border border-[var(--status-info-border)] bg-[var(--status-info-bg)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-info-text)]">
                            Restore Verified
                          </span>
                        )}
                        {!b.last_verified_at && !b.restore_verified_at && (
                          <span className="text-ink-muted">—</span>
                        )}
                      </div>
                    </td>
                    <td className="ui-td sticky right-0 whitespace-nowrap bg-surface text-right group-hover:bg-subtle">
                      {b.status === "succeeded" ? (
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onOpenRestore(b, "drill")}
                            className="ui-btn-secondary py-1 text-[11px]"
                          >
                            Drill
                          </button>
                          {b.layer === "layer1" ? (
                            <button
                              type="button"
                              onClick={() => onOpenRestore(b, "stage")}
                              className="ui-btn-secondary py-1 text-[11px] text-[var(--status-warning-text)]"
                            >
                              Stage
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => onOpenRestore(b, "live")}
                              className="ui-btn-danger py-1 text-[11px]"
                            >
                              Live Restore
                            </button>
                          )}
                        </div>
                      ) : (
                        <span className="text-ink-muted">—</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      <div className="border-t border-hairline">
        <CursorLoadMore
          hasMore={hasMore}
          loading={loadingMore}
          onLoadMore={onLoadMore}
          loadedCount={backups.length}
        />
      </div>
    </section>
  );
}
