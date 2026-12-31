import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { backupsApi } from "../../api/endpoints";
import type { AppDetail, BackupResponse, RestoreJobResponse } from "../../api/types";
import { Banner } from "../../components/Banner";
import { CopyButton } from "../../components/CopyButton";
import { CursorLoadMore } from "../../components/CursorLoadMore";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { SkeletonRows } from "../../components/Skeleton";
import { StateBadge } from "../../components/StateBadge";
import { formatBytes, formatTimestamp } from "../../lib/format";

type ExtraPageState<T> = {
  appId: string;
  items: T[];
  hasLoadedMore: boolean;
  hasMore: boolean;
  nextCursor: string | null;
};

function createEmptyExtraState<T>(appId: string): ExtraPageState<T> {
  return { appId, items: [], hasLoadedMore: false, hasMore: false, nextCursor: null };
}

function mergeUniqueById<T extends { id: string }>(primary: T[], secondary: T[]): T[] {
  const seen = new Set<string>();
  const merged: T[] = [];
  for (const item of primary) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    merged.push(item);
  }
  for (const item of secondary) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    merged.push(item);
  }
  return merged;
}

export function BackupsTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const appIdRef = useRef(app.app_id);
  appIdRef.current = app.app_id;

  const [actionError, setActionError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [backupsExtra, setBackupsExtra] = useState<ExtraPageState<BackupResponse>>(() =>
    createEmptyExtraState(app.app_id),
  );
  const [loadingMoreBackupsAppId, setLoadingMoreBackupsAppId] = useState<string | null>(null);

  const [restoresExtra, setRestoresExtra] = useState<ExtraPageState<RestoreJobResponse>>(() =>
    createEmptyExtraState(app.app_id),
  );
  const [loadingMoreRestoresAppId, setLoadingMoreRestoresAppId] = useState<string | null>(null);

  const [approveOpen, setApproveOpen] = useState(false);
  const [approveReason, setApproveReason] = useState("");
  const [revokeOpen, setRevokeOpen] = useState(false);

  const [restoreTarget, setRestoreTarget] = useState<BackupResponse | null>(null);
  const [restoreMode, setRestoreMode] = useState<"drill" | "live">("drill");
  const [restoreReason, setRestoreReason] = useState("");
  const [confirmBackupId, setConfirmBackupId] = useState("");
  const [confirmAppId, setConfirmAppId] = useState("");
  const [confirmOverwrite, setConfirmOverwrite] = useState(false);
  const [stopAppFirst, setStopAppFirst] = useState(false);
  const [skipSafetyBackup, setSkipSafetyBackup] = useState(false);

  const hooksQuery = useQuery({
    queryKey: ["app-backup-hooks", app.app_id],
    queryFn: () => backupsApi.getAppBackupHooks(app.app_id),
  });

  const backupsQuery = useQuery({
    queryKey: ["app-backups", app.app_id],
    queryFn: () => backupsApi.listBackups({ app_id: app.app_id, limit: 20 }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const active = (q.state.data?.items ?? []).some(
        (b) => b.status === "queued" || b.status === "running",
      );
      return active ? 3_000 : false;
    },
  });

  const restoresQuery = useQuery({
    queryKey: ["app-restores", app.app_id],
    queryFn: () => backupsApi.listRestores({ app_id: app.app_id, limit: 20 }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const active = (q.state.data?.items ?? []).some(
        (r) => r.status === "queued" || r.status === "running",
      );
      return active ? 3_000 : false;
    },
  });

  function resetRestoreFlags() {
    setRestoreReason("");
    setConfirmBackupId("");
    setConfirmAppId("");
    setConfirmOverwrite(false);
    setStopAppFirst(false);
    setSkipSafetyBackup(false);
  }

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["app-backup-hooks", app.app_id] });
    void queryClient.invalidateQueries({ queryKey: ["app-backups", app.app_id] });
    void queryClient.invalidateQueries({ queryKey: ["app-restores", app.app_id] });
    void queryClient.invalidateQueries({ queryKey: ["backups-status"] });
    void queryClient.invalidateQueries({ queryKey: ["backups-list"] });
  }

  const backupNowMutation = useMutation({
    mutationFn: () => backupsApi.triggerBackup({ layer: "layer2", app_id: app.app_id }),
    onSuccess: () => {
      setActionError(null);
      setNotice(`Layer 2 backup queued for ${app.app_id}.`);
      invalidate();
    },
    onError: (err) => setActionError(err),
  });

  const approveMutation = useMutation({
    mutationFn: () => {
      const sha = hooksQuery.data?.pre_backup_hook?.hook_spec_sha256;
      if (!sha) throw new Error("No valid hook SHA-256 available.");
      return backupsApi.approveAppBackupHook(app.app_id, {
        expected_sha256: sha,
        reason: approveReason.trim(),
      });
    },
    onSuccess: () => {
      setApproveOpen(false);
      setApproveReason("");
      setActionError(null);
      setNotice("Pre-backup hook approved.");
      invalidate();
    },
    onError: (err) => setActionError(err),
  });

  const revokeMutation = useMutation({
    mutationFn: () => {
      const id = hooksQuery.data?.active_approval?.id;
      if (!id) throw new Error("No active approval to revoke.");
      return backupsApi.revokeAppBackupHook(app.app_id, id);
    },
    onSuccess: () => {
      setRevokeOpen(false);
      setActionError(null);
      setNotice("Pre-backup hook approval revoked.");
      invalidate();
    },
    onError: (err) => setActionError(err),
  });

  const restoreMutation = useMutation({
    mutationFn: () => {
      if (!restoreTarget) throw new Error("No backup selected.");
      return backupsApi.restoreBackup(restoreTarget.id, {
        mode: restoreMode,
        confirm_backup_id: restoreMode === "live" ? confirmBackupId : undefined,
        confirm_app_id: restoreMode === "live" ? confirmAppId : undefined,
        confirm_overwrite: restoreMode === "live" ? confirmOverwrite : false,
        stop_app_first: restoreMode === "live" ? stopAppFirst : false,
        skip_safety_backup: restoreMode === "live" ? skipSafetyBackup : false,
        reason: restoreReason.trim(),
      });
    },
    onSuccess: () => {
      setRestoreTarget(null);
      resetRestoreFlags();
      setActionError(null);
      setNotice(`Restore (${restoreMode}) queued for ${app.app_id}.`);
      invalidate();
    },
    onError: (err) => setActionError(err),
  });

  const activeBackupsExtra =
    backupsExtra.appId === app.app_id
      ? backupsExtra
      : createEmptyExtraState<BackupResponse>(app.app_id);
  const activeRestoresExtra =
    restoresExtra.appId === app.app_id
      ? restoresExtra
      : createEmptyExtraState<RestoreJobResponse>(app.app_id);

  const firstPageBackups = backupsQuery.data?.items ?? [];
  const backups = activeBackupsExtra.hasLoadedMore
    ? mergeUniqueById(firstPageBackups, activeBackupsExtra.items)
    : firstPageBackups;
  const backupsNextCursor = activeBackupsExtra.hasLoadedMore
    ? activeBackupsExtra.nextCursor
    : (backupsQuery.data?.pagination?.next_cursor ?? null);
  const hasMoreBackups = activeBackupsExtra.hasLoadedMore
    ? activeBackupsExtra.hasMore && Boolean(activeBackupsExtra.nextCursor)
    : Boolean(
        backupsQuery.data?.pagination?.has_more && backupsQuery.data?.pagination?.next_cursor,
      );

  const firstPageRestores = restoresQuery.data?.items ?? [];
  const restores = activeRestoresExtra.hasLoadedMore
    ? mergeUniqueById(firstPageRestores, activeRestoresExtra.items)
    : firstPageRestores;
  const restoresNextCursor = activeRestoresExtra.hasLoadedMore
    ? activeRestoresExtra.nextCursor
    : (restoresQuery.data?.pagination?.next_cursor ?? null);
  const hasMoreRestores = activeRestoresExtra.hasLoadedMore
    ? activeRestoresExtra.hasMore && Boolean(activeRestoresExtra.nextCursor)
    : Boolean(
        restoresQuery.data?.pagination?.has_more && restoresQuery.data?.pagination?.next_cursor,
      );

  const loadingMoreBackups = loadingMoreBackupsAppId === app.app_id;
  const loadingMoreRestores = loadingMoreRestoresAppId === app.app_id;

  async function loadMoreBackups() {
    if (loadingMoreBackups) return;
    if (!hasMoreBackups || !backupsNextCursor) return;
    const requestAppId = app.app_id;
    const cursor = backupsNextCursor;
    const seedItems = firstPageBackups;
    setLoadingMoreBackupsAppId(requestAppId);
    try {
      const page = await backupsApi.listBackups({ app_id: requestAppId, cursor, limit: 20 });
      if (appIdRef.current !== requestAppId) return;
      const nextCursor = page.pagination.next_cursor;
      const hasMore = Boolean(page.pagination.has_more && nextCursor);
      setBackupsExtra((prev) => {
        const base = prev.appId === requestAppId ? prev.items : [];
        return {
          appId: requestAppId,
          items: mergeUniqueById(seedItems, [...base, ...page.items]),
          hasLoadedMore: true,
          hasMore,
          nextCursor,
        };
      });
    } catch (err) {
      if (appIdRef.current === requestAppId) setActionError(err);
    } finally {
      setLoadingMoreBackupsAppId((prev) => (prev === requestAppId ? null : prev));
    }
  }

  async function loadMoreRestores() {
    if (loadingMoreRestores) return;
    if (!hasMoreRestores || !restoresNextCursor) return;
    const requestAppId = app.app_id;
    const cursor = restoresNextCursor;
    const seedItems = firstPageRestores;
    setLoadingMoreRestoresAppId(requestAppId);
    try {
      const page = await backupsApi.listRestores({ app_id: requestAppId, cursor, limit: 20 });
      if (appIdRef.current !== requestAppId) return;
      const nextCursor = page.pagination.next_cursor;
      const hasMore = Boolean(page.pagination.has_more && nextCursor);
      setRestoresExtra((prev) => {
        const base = prev.appId === requestAppId ? prev.items : [];
        return {
          appId: requestAppId,
          items: mergeUniqueById(seedItems, [...base, ...page.items]),
          hasLoadedMore: true,
          hasMore,
          nextCursor,
        };
      });
    } catch (err) {
      if (appIdRef.current === requestAppId) setActionError(err);
    } finally {
      setLoadingMoreRestoresAppId((prev) => (prev === requestAppId ? null : prev));
    }
  }

  const hooksData = hooksQuery.data;

  const hookBlockedReason: string | null = !hooksData
    ? null
    : hooksData.backup_volumes.length === 0
      ? "No storage[].backup=true volumes declared."
      : hooksData.hook_validation_error
        ? "Pre-backup hook failed Tier-1 validation."
        : hooksData.pre_backup_hook && !hooksData.active_approval
          ? "Pre-backup hook must be approved before running Layer 2 backups."
          : hooksData.drift_detected
            ? "Pre-backup hook drift detected; re-approve the updated manifest hook."
            : null;

  const liveConfirmValid =
    restoreMode !== "live" ||
    (restoreTarget !== null &&
      confirmBackupId === restoreTarget.id &&
      confirmAppId === app.app_id &&
      confirmOverwrite &&
      restoreReason.trim().length > 0);

  const anyModalOpen = approveOpen || revokeOpen || restoreTarget !== null;

  return (
    <div className="space-y-5 text-xs">
      {!anyModalOpen && actionError != null && <ProblemAlert error={actionError} />}
      {hooksQuery.error != null && <ProblemAlert error={hooksQuery.error} />}
      {notice && (
        <Banner tone="healthy" role="status" onDismiss={() => setNotice(null)}>
          {notice}
        </Banner>
      )}

      {/* Backup Volumes & Action */}
      <section className="ui-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-[13px] font-semibold text-ink">Backup Volumes</h2>
          <button
            type="button"
            disabled={Boolean(hookBlockedReason) || backupNowMutation.isPending}
            title={hookBlockedReason ?? undefined}
            onClick={() => backupNowMutation.mutate()}
            className="ui-btn-primary py-1 text-[11px]"
          >
            Backup App Now
          </button>
        </div>
        {hookBlockedReason && (
          <div className="border-b border-hairline border-l-2 border-l-[var(--status-warning)] bg-canvas px-4 py-2 text-[11px] text-[var(--status-warning-text)]">
            {hookBlockedReason}
          </div>
        )}
        {hooksData && hooksData.backup_volumes.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Volume</th>
                  <th scope="col" className="ui-th">Mount Path</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline font-mono text-[11px]">
                {hooksData.backup_volumes.map((v) => (
                  <tr key={v.volume} className="hover:bg-subtle">
                    <td className="px-4 py-2 text-ink">{v.volume}</td>
                    <td className="px-4 py-2 text-ink-secondary">{v.mount_path}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="px-4 py-4 text-ink-muted">
            No persistent volumes marked with backup: true.
          </p>
        )}
      </section>

      {/* Pre-Backup Hook Approval */}
      {hooksData && (
        <section className="ui-panel overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
            <div className="flex items-center gap-2">
              <h2 className="text-[13px] font-semibold text-ink">Pre-Backup Hook Approval</h2>
              {hooksData.strategy && <StateBadge value={hooksData.strategy} />}
            </div>
            <div className="flex items-center gap-2">
              {hooksData.pre_backup_hook &&
                (!hooksData.active_approval || hooksData.drift_detected) && (
                  <button
                    type="button"
                    onClick={() => {
                      setActionError(null);
                      setApproveReason("");
                      setApproveOpen(true);
                    }}
                    className="ui-btn-primary py-1 text-[11px]"
                  >
                    Approve Hook
                  </button>
                )}
              {hooksData.active_approval && (
                <button
                  type="button"
                  onClick={() => {
                    setActionError(null);
                    setRevokeOpen(true);
                  }}
                  className="ui-btn-danger py-1 text-[11px]"
                >
                  Revoke Approval
                </button>
              )}
            </div>
          </div>

          <div className="space-y-3 p-4">
            {hooksData.hook_validation_error && (
              <Banner tone="critical">{hooksData.hook_validation_error}</Banner>
            )}

            {hooksData.drift_detected && (
              <Banner tone="warning" title="Drift Detected">
                <div className="space-y-1 font-mono text-[11px]">
                  <div className="break-all">
                    Approved SHA: {hooksData.active_approval?.hook_spec_sha256 ?? "—"}
                  </div>
                  <div className="break-all">
                    Manifest SHA: {hooksData.pre_backup_hook?.hook_spec_sha256 ?? "invalid"}
                  </div>
                </div>
              </Banner>
            )}

            {hooksData.pre_backup_hook ? (
              <div className="space-y-2 rounded-md border border-hairline bg-canvas p-3 font-mono text-[11px]">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span>
                    <span className="text-ink-muted">service: </span>
                    <span className="text-ink">{hooksData.pre_backup_hook.service}</span>
                  </span>
                  <span className="tabular-nums">
                    <span className="text-ink-muted">timeout: </span>
                    <span className="text-ink">{hooksData.pre_backup_hook.timeout_s}s</span>
                  </span>
                  {hooksData.pre_backup_hook.allowlisted && (
                    <span className="rounded border border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] px-1.5 py-0.5 font-sans text-[10px] leading-none text-[var(--status-healthy-text)]">
                      allowlisted
                    </span>
                  )}
                </div>
                <div>
                  <span className="text-ink-muted">executable: </span>
                  <span className="text-[var(--status-info-text)]">
                    {hooksData.pre_backup_hook.executable}
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-ink-muted">args:</span>
                  {hooksData.pre_backup_hook.args.map((arg, idx) => (
                    <span
                      key={`${idx}-${arg}`}
                      className="rounded border border-hairline bg-surface px-1.5 py-0.5 text-ink"
                    >
                      {arg}
                    </span>
                  ))}
                </div>
                {hooksData.pre_backup_hook.working_dir && (
                  <div>
                    <span className="text-ink-muted">working_dir: </span>
                    <span className="text-ink">{hooksData.pre_backup_hook.working_dir}</span>
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="break-all">
                    <span className="text-ink-muted">sha256: </span>
                    <span className="text-ink-secondary">
                      {hooksData.pre_backup_hook.hook_spec_sha256}
                    </span>
                  </span>
                  <CopyButton
                    value={hooksData.pre_backup_hook.hook_spec_sha256}
                    label="Copy SHA"
                    ariaLabel="Copy hook SHA-256"
                  />
                </div>
              </div>
            ) : (
              !hooksData.hook_validation_error && (
                <p className="text-ink-muted">No pre_backup_hook declared in hub-app.yaml.</p>
              )
            )}
          </div>
        </section>
      )}

      {/* App Backups Table */}
      <section className="ui-panel overflow-hidden">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-[13px] font-semibold text-ink">Application Backups</h2>
        </div>
        {backupsQuery.error != null && (
          <div className="p-4">
            <ProblemAlert error={backupsQuery.error} />
          </div>
        )}
        {backupsQuery.isLoading ? (
          <SkeletonRows rows={3} columns={5} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Created</th>
                  <th scope="col" className="ui-th">Status</th>
                  <th scope="col" className="ui-th">Snapshot</th>
                  <th scope="col" className="ui-th">Size</th>
                  <th scope="col" className="ui-th">Hook</th>
                  <th scope="col" className="ui-th text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {backups.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-4 py-6 text-center text-ink-muted">
                      No backups yet for {app.app_id}.
                    </td>
                  </tr>
                ) : (
                  backups.map((b) => (
                    <tr key={b.id} className="hover:bg-subtle">
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {formatTimestamp(b.created_at)}
                      </td>
                      <td className="ui-td whitespace-nowrap">
                        <StateBadge value={b.status} />
                      </td>
                      <td className="ui-td ui-mono-id text-ink">
                        {b.restic_snapshot_id ? b.restic_snapshot_id.slice(0, 12) : "—"}
                      </td>
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {formatBytes(b.size_bytes)}
                      </td>
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {b.hook_executed ? `exit ${b.hook_exit_code ?? "?"}` : "—"}
                      </td>
                      <td className="ui-td whitespace-nowrap text-right">
                        {b.status === "succeeded" ? (
                          <div className="inline-flex gap-1.5">
                            <button
                              type="button"
                              onClick={() => {
                                setActionError(null);
                                resetRestoreFlags();
                                setRestoreTarget(b);
                                setRestoreMode("drill");
                              }}
                              className="ui-btn-secondary py-1 text-[11px]"
                            >
                              Drill
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setActionError(null);
                                resetRestoreFlags();
                                setRestoreTarget(b);
                                setRestoreMode("live");
                              }}
                              className="ui-btn-danger py-1 text-[11px]"
                            >
                              Live Restore
                            </button>
                          </div>
                        ) : (
                          "—"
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
            hasMore={hasMoreBackups}
            loading={loadingMoreBackups}
            onLoadMore={() => void loadMoreBackups()}
            loadedCount={backups.length}
          />
        </div>
      </section>

      {/* App Restores */}
      <section className="ui-panel overflow-hidden">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-[13px] font-semibold text-ink">Application Restore Jobs</h2>
        </div>
        {restoresQuery.error != null && (
          <div className="p-4">
            <ProblemAlert error={restoresQuery.error} />
          </div>
        )}
        {restoresQuery.isLoading ? (
          <SkeletonRows rows={3} columns={4} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Created</th>
                  <th scope="col" className="ui-th">Mode</th>
                  <th scope="col" className="ui-th">Backup</th>
                  <th scope="col" className="ui-th">Status</th>
                  <th scope="col" className="ui-th">Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {restores.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-ink-muted">
                      No restore jobs yet.
                    </td>
                  </tr>
                ) : (
                  restores.map((r) => (
                    <tr key={r.id} className="hover:bg-subtle">
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {formatTimestamp(r.created_at)}
                      </td>
                      <td className="ui-td whitespace-nowrap">
                        <StateBadge value={r.mode} />
                      </td>
                      <td className="ui-td ui-mono-id text-ink">{r.backup_id.slice(0, 8)}</td>
                      <td className="ui-td whitespace-nowrap">
                        <StateBadge value={r.status} />
                      </td>
                      <td className="ui-td text-ink-secondary">{r.reason}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}
        <div className="border-t border-hairline">
          <CursorLoadMore
            hasMore={hasMoreRestores}
            loading={loadingMoreRestores}
            onLoadMore={() => void loadMoreRestores()}
            loadedCount={restores.length}
          />
        </div>
      </section>

      {/* Approve Hook Modal */}
      <Modal
        open={approveOpen}
        title="Approve Pre-Backup Hook"
        subtitle="Approves the exact canonical SHA-256 of the current manifest hook."
        onClose={() => setApproveOpen(false)}
      >
        <div className="space-y-4 text-xs">
          {actionError != null && <ProblemAlert error={actionError} />}
          <div className="break-all rounded-md border border-hairline bg-canvas p-2.5 font-mono text-[11px] text-ink">
            {hooksData?.pre_backup_hook?.hook_spec_sha256}
          </div>
          <div>
            <label htmlFor="approve-hook-reason" className="ui-label">
              Approval reason (required)
            </label>
            <input
              id="approve-hook-reason"
              type="text"
              aria-label="Approval reason"
              value={approveReason}
              onChange={(e) => setApproveReason(e.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </div>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setApproveOpen(false)} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={approveMutation.isPending || !approveReason.trim()}
              onClick={() => approveMutation.mutate()}
              className="ui-btn-primary"
            >
              Confirm Approve
            </button>
          </div>
        </div>
      </Modal>

      {/* Revoke Modal */}
      <Modal
        open={revokeOpen}
        title="Revoke Hook Approval"
        onClose={() => setRevokeOpen(false)}
      >
        <div className="space-y-4 text-xs text-ink-secondary">
          {actionError != null && <ProblemAlert error={actionError} />}
          <p>
            Revoking pauses future Layer 2 backups for{" "}
            <strong className="font-medium text-ink">{app.app_id}</strong> until re-approved.
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setRevokeOpen(false)} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={revokeMutation.isPending}
              onClick={() => revokeMutation.mutate()}
              className="ui-btn-danger-solid"
            >
              Confirm Revoke
            </button>
          </div>
        </div>
      </Modal>

      {/* Restore Modal */}
      <Modal
        open={restoreTarget !== null}
        title={restoreMode === "live" ? "Confirm Live Layer 2 Restore" : "Run Restore Drill"}
        onClose={() => {
          setRestoreTarget(null);
          resetRestoreFlags();
        }}
      >
        {restoreTarget && (
          <div className="space-y-4 text-xs">
            {actionError != null && <ProblemAlert error={actionError} />}
            {restoreMode === "live" && (
              <div className="space-y-3 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-canvas p-3 text-ink-secondary">
                <label className="block">
                  <span className="text-ink">Type exact Backup ID ({restoreTarget.id})</span>
                  <input
                    type="text"
                    value={confirmBackupId}
                    onChange={(e) => setConfirmBackupId(e.target.value)}
                    className="ui-input mt-1 py-1.5 font-mono text-xs"
                  />
                </label>
                <label className="block">
                  <span className="text-ink">Type exact App ID ({app.app_id})</span>
                  <input
                    type="text"
                    value={confirmAppId}
                    onChange={(e) => setConfirmAppId(e.target.value)}
                    className="ui-input mt-1 py-1.5 font-mono text-xs"
                  />
                </label>
                <label className="flex items-center gap-2 text-ink">
                  <input
                    type="checkbox"
                    checked={confirmOverwrite}
                    onChange={(e) => setConfirmOverwrite(e.target.checked)}
                  />
                  Confirm overwriting current volume contents
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={stopAppFirst}
                    onChange={(e) => setStopAppFirst(e.target.checked)}
                  />
                  Stop app before restoring
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={skipSafetyBackup}
                    onChange={(e) => setSkipSafetyBackup(e.target.checked)}
                  />
                  Skip pre-restore safety backup
                </label>
              </div>
            )}
            <label className="block">
              <span className="ui-label">Reason (required)</span>
              <input
                type="text"
                value={restoreReason}
                onChange={(e) => setRestoreReason(e.target.value)}
                className="ui-input py-1.5 text-xs"
              />
            </label>
            <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
              <button
                type="button"
                onClick={() => {
                  setRestoreTarget(null);
                  resetRestoreFlags();
                }}
                className="ui-btn-secondary"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={
                  restoreMutation.isPending || !restoreReason.trim() || !liveConfirmValid
                }
                onClick={() => restoreMutation.mutate()}
                className={restoreMode === "live" ? "ui-btn-danger-solid" : "ui-btn-primary"}
              >
                {restoreMode === "live" ? "Execute Live Restore" : "Start Drill"}
              </button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
