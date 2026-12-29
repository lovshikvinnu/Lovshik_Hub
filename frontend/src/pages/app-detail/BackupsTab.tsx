import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ShieldAlert } from "lucide-react";
import { backupsApi } from "../../api/endpoints";
import type { AppDetail, BackupResponse } from "../../api/types";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}

export function BackupsTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const [actionError, setActionError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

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
      setRestoreReason("");
      setConfirmBackupId("");
      setConfirmAppId("");
      setConfirmOverwrite(false);
      setActionError(null);
      setNotice(`Restore (${restoreMode}) queued for ${app.app_id}.`);
      invalidate();
    },
    onError: (err) => setActionError(err),
  });

  const hooksData = hooksQuery.data;
  const backups = backupsQuery.data?.items ?? [];
  const restores = restoresQuery.data?.items ?? [];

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

  return (
    <div className="space-y-5 text-xs">
      {actionError != null && <ProblemAlert error={actionError} />}
      {hooksQuery.error != null && <ProblemAlert error={hooksQuery.error} />}
      {notice && (
        <div
          role="status"
          className="flex items-center justify-between rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2 text-ink"
        >
          <span className="flex items-center gap-2">
            <CheckCircle2 className="h-3.5 w-3.5 text-[var(--status-healthy)]" strokeWidth={2} />
            {notice}
          </span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="text-ink-muted transition-colors hover:text-ink"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Backup Volumes & Action */}
      <section className="ui-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Backup Volumes</h2>
          <button
            type="button"
            disabled={Boolean(hookBlockedReason) || backupNowMutation.isPending}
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
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline">
              <tr>
                <th className="ui-th">Volume</th>
                <th className="ui-th">Mount Path</th>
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
              <h2 className="text-xs font-semibold text-ink">Pre-Backup Hook Approval</h2>
              {hooksData.strategy && <StateBadge value={hooksData.strategy} />}
            </div>
            <div className="flex items-center gap-2">
              {hooksData.pre_backup_hook &&
                (!hooksData.active_approval || hooksData.drift_detected) && (
                  <button
                    type="button"
                    onClick={() => setApproveOpen(true)}
                    className="ui-btn-primary py-1 text-[11px]"
                  >
                    Approve Hook
                  </button>
                )}
              {hooksData.active_approval && (
                <button
                  type="button"
                  onClick={() => setRevokeOpen(true)}
                  className="ui-btn-danger py-1 text-[11px]"
                >
                  Revoke Approval
                </button>
              )}
            </div>
          </div>

          <div className="space-y-3 p-4">
            {hooksData.hook_validation_error && (
              <div className="flex items-start gap-2 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-subtle p-3 text-[var(--status-critical-text)]">
                <ShieldAlert
                  className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-critical)]"
                  strokeWidth={1.75}
                />
                <span>{hooksData.hook_validation_error}</span>
              </div>
            )}

            {hooksData.drift_detected && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle p-3 text-[var(--status-warning-text)]"
              >
                <AlertTriangle
                  className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-warning)]"
                  strokeWidth={1.75}
                />
                <div className="min-w-0 space-y-1">
                  <div className="font-semibold">Drift Detected</div>
                  <div className="break-all font-mono text-[11px] text-ink-secondary">
                    Approved SHA: {hooksData.active_approval?.hook_spec_sha256 ?? "—"}
                  </div>
                  <div className="break-all font-mono text-[11px] text-ink-secondary">
                    Manifest SHA: {hooksData.pre_backup_hook?.hook_spec_sha256 ?? "invalid"}
                  </div>
                </div>
              </div>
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
                    <span className="rounded border border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] px-1.5 py-0.5 font-sans text-[10px] leading-none text-[var(--status-healthy-text)]">
                      allowlisted
                    </span>
                  )}
                </div>
                <div>
                  <span className="text-ink-muted">executable: </span>
                  <span className="text-[var(--status-info-text)]">{hooksData.pre_backup_hook.executable}</span>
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
                <div className="break-all">
                  <span className="text-ink-muted">sha256: </span>
                  <span className="text-ink-secondary">
                    {hooksData.pre_backup_hook.hook_spec_sha256}
                  </span>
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
          <h2 className="text-xs font-semibold text-ink">Application Backups</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Created</th>
                <th className="ui-th">Status</th>
                <th className="ui-th">Snapshot</th>
                <th className="ui-th">Size</th>
                <th className="ui-th">Hook</th>
                <th className="ui-th text-right">Actions</th>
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
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {new Date(b.created_at).toLocaleString()}
                    </td>
                    <td className="ui-td">
                      <StateBadge value={b.status} />
                    </td>
                    <td className="ui-td ui-mono-id text-ink">
                      {b.restic_snapshot_id ? b.restic_snapshot_id.slice(0, 12) : "—"}
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {formatBytes(b.size_bytes)}
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {b.hook_executed ? `exit ${b.hook_exit_code ?? "?"}` : "—"}
                    </td>
                    <td className="ui-td text-right">
                      {b.status === "succeeded" ? (
                        <div className="inline-flex gap-1.5">
                          <button
                            type="button"
                            onClick={() => {
                              setRestoreTarget(b);
                              setRestoreMode("drill");
                              setRestoreReason("");
                            }}
                            className="ui-btn-secondary py-1 text-[11px]"
                          >
                            Drill
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setRestoreTarget(b);
                              setRestoreMode("live");
                              setRestoreReason("");
                              setConfirmBackupId("");
                              setConfirmAppId("");
                              setConfirmOverwrite(false);
                              setStopAppFirst(false);
                              setSkipSafetyBackup(false);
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
      </section>

      {/* App Restores */}
      <section className="ui-panel overflow-hidden">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Application Restore Jobs</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Created</th>
                <th className="ui-th">Mode</th>
                <th className="ui-th">Backup</th>
                <th className="ui-th">Status</th>
                <th className="ui-th">Reason</th>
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
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {new Date(r.created_at).toLocaleString()}
                    </td>
                    <td className="ui-td">
                      <StateBadge value={r.mode} />
                    </td>
                    <td className="ui-td ui-mono-id text-ink">{r.backup_id.slice(0, 8)}</td>
                    <td className="ui-td">
                      <StateBadge value={r.status} />
                    </td>
                    <td className="ui-td text-ink-secondary">{r.reason}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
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
              className="inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:opacity-50"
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
        onClose={() => setRestoreTarget(null)}
      >
        {restoreTarget && (
          <div className="space-y-4 text-xs">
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
                onClick={() => setRestoreTarget(null)}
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
                className={
                  restoreMode === "live"
                    ? "inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:opacity-40"
                    : "ui-btn-primary"
                }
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
