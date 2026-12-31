import type { RestoreJobResponse } from "../../api/types";
import { CopyButton } from "../../components/CopyButton";
import { CursorLoadMore } from "../../components/CursorLoadMore";
import { SkeletonRows } from "../../components/Skeleton";
import { StateBadge } from "../../components/StateBadge";
import { formatTimestamp } from "../../lib/format";

export function offlineCliCommand(jobId: string): string {
  return `python -m hub.cli backup restore-control-plane --stage-id stage-${jobId} --confirm hub-control-plane --i-stopped-hub-api`;
}

export function RestoreJobsSection({
  restores,
  loading,
  hasMore,
  loadingMore,
  onLoadMore,
}: {
  restores: RestoreJobResponse[];
  loading: boolean;
  hasMore: boolean;
  loadingMore: boolean;
  onLoadMore: () => void;
}) {
  return (
    <section className="ui-panel overflow-hidden text-xs">
      <div className="border-b border-hairline bg-subtle px-4 py-2.5">
        <h2 className="text-[13px] font-semibold text-ink">Restore Jobs</h2>
      </div>

      {loading ? (
        <SkeletonRows rows={3} columns={5} />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th scope="col" className="ui-th">Created</th>
                <th scope="col" className="ui-th">Mode</th>
                <th scope="col" className="ui-th">Layer / App</th>
                <th scope="col" className="ui-th">Backup</th>
                <th scope="col" className="ui-th">Safety</th>
                <th scope="col" className="ui-th">Status</th>
                <th scope="col" className="ui-th">Verification / Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {restores.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-ink-muted">
                    No restore jobs yet.
                  </td>
                </tr>
              ) : (
                restores.map((r) => {
                  const v = r.verification ?? {};
                  const cmd = offlineCliCommand(r.id);
                  return (
                    <tr key={r.id} className="hover:bg-subtle">
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {formatTimestamp(r.created_at)}
                      </td>
                      <td className="ui-td whitespace-nowrap">
                        <StateBadge value={r.mode} />
                      </td>
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {r.target_layer} / {r.app_id ?? "hub"}
                      </td>
                      <td className="ui-td ui-mono-id text-ink">{r.backup_id.slice(0, 8)}</td>
                      <td className="ui-td ui-mono-id text-ink-secondary">
                        {r.safety_backup_id ? r.safety_backup_id.slice(0, 8) : "—"}
                      </td>
                      <td className="ui-td whitespace-nowrap">
                        <StateBadge value={r.status} />
                      </td>
                      <td className="ui-td font-mono text-[10px] text-ink-secondary">
                        {r.error_summary && (
                          <div className="mb-1 break-words text-[var(--status-critical-text)]">
                            {r.error_summary}
                          </div>
                        )}
                        <div className="flex flex-wrap gap-1 tabular-nums">
                          {typeof v.integrity_check === "string" && (
                            <span className="rounded border border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
                              integrity={v.integrity_check}
                            </span>
                          )}
                          {v.manifest_valid === true && (
                            <span className="rounded border border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
                              manifest=ok
                            </span>
                          )}
                          {v.tar_validated === true && (
                            <span className="rounded border border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
                              tar=validated
                            </span>
                          )}
                          {typeof v.enc_yaml_count === "number" && (
                            <span className="rounded border border-hairline bg-canvas px-1.5 py-0.5 text-ink-secondary">
                              enc={v.enc_yaml_count}
                            </span>
                          )}
                          {typeof v.files_count === "number" && (
                            <span className="rounded border border-hairline bg-canvas px-1.5 py-0.5 text-ink-secondary">
                              files={v.files_count}
                            </span>
                          )}
                        </div>
                        {r.mode === "stage" && r.status === "succeeded" && (
                          <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 rounded border border-hairline border-l-2 border-l-[var(--status-warning)] bg-canvas px-2.5 py-1.5 text-[10px] text-[var(--status-warning-text)]">
                            <code className="break-all">{cmd}</code>
                            <CopyButton
                              value={cmd}
                              label="Copy"
                              ariaLabel={`Copy offline restore CLI command for ${r.id}`}
                              className="shrink-0"
                            />
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })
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
          loadedCount={restores.length}
        />
      </div>
    </section>
  );
}
