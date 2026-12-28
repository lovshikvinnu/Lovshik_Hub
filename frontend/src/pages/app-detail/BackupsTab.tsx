import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Archive, CheckCircle2, ShieldAlert, ShieldCheck } from "lucide-react";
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
        <div className="flex items-center justify-between rounded-lg border border-emerald-500/40 bg-emerald-950/30 px-4 py-2 text-emerald-200">
          <span className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            {notice}
          </span>
          <button type="button" onClick={() => setNotice(null)} className="opacity-70 hover:opacity-100">
            Dismiss
          </button>
        </div>
      )}

      {/* Backup Volumes & Action */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Archive className="h-4 w-4 text-sky-400" />
            <h2 className="text-sm font-semibold text-slate-100">Backup Volumes</h2>
          </div>
          <button
            type="button"
            disabled={Boolean(hookBlockedReason) || backupNowMutation.isPending}
            onClick={() => backupNowMutation.mutate()}
            className="rounded-md bg-sky-600 px-3 py-1.5 font-medium text-white hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Backup App Now
          </button>
        </div>
        {hookBlockedReason && (
          <p className="mt-2 text-[11px] text-amber-300">{hookBlockedReason}</p>
        )}
        {hooksData && hooksData.backup_volumes.length > 0 ? (
          <ul className="mt-3 grid gap-2 sm:grid-cols-2">
            {hooksData.backup_volumes.map((v) => (
              <li
                key={v.volume}
                className="flex items-center justify-between rounded border border-slate-800 bg-slate-950/50 px-3 py-2 font-mono text-[11px]"
              >
                <span className="text-slate-100">{v.volume}</span>
                <span className="text-slate-400">{v.mount_path}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-slate-500">No persistent volumes marked with backup: true.</p>
        )}
      </div>

      {/* Pre-Backup Hook Approval */}
      {hooksData && (
        <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-400" />
              <h2 className="text-sm font-semibold text-slate-100">Pre-Backup Hook Approval</h2>
              {hooksData.strategy && <StateBadge value={hooksData.strategy} />}
            </div>
            <div className="flex items-center gap-2">
              {hooksData.pre_backup_hook &&
                (!hooksData.active_approval || hooksData.drift_detected) && (
                  <button
                    type="button"
                    onClick={() => setApproveOpen(true)}
                    className="rounded-md bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500"
                  >
                    Approve Hook
                  </button>
                )}
              {hooksData.active_approval && (
                <button
                  type="button"
                  onClick={() => setRevokeOpen(true)}
                  className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 font-medium text-rose-200 hover:bg-rose-500/20"
                >
                  Revoke Approval
                </button>
              )}
            </div>
          </div>

          {hooksData.hook_validation_error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-950/30 p-3 text-rose-200">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <span>{hooksData.hook_validation_error}</span>
            </div>
          )}

          {hooksData.drift_detected && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-950/30 p-3 text-amber-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <div>
                <div className="font-semibold">Drift Detected</div>
                <div className="mt-1 font-mono text-[11px]">
                  Approved SHA: {hooksData.active_approval?.hook_spec_sha256 ?? "—"}
                </div>
                <div className="font-mono text-[11px]">
                  Manifest SHA: {hooksData.pre_backup_hook?.hook_spec_sha256 ?? "invalid"}
                </div>
              </div>
            </div>
          )}

          {hooksData.pre_backup_hook ? (
            <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 font-mono text-[11px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-slate-400">service:</span>
                <span className="text-slate-100">{hooksData.pre_backup_hook.service}</span>
                <span className="text-slate-400">timeout:</span>
                <span className="text-slate-100">{hooksData.pre_backup_hook.timeout_s}s</span>
                {hooksData.pre_backup_hook.allowlisted && (
                  <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-sans text-[10px] text-emerald-300">
                    allowlisted
                  </span>
                )}
              </div>
              <div>
                <span className="text-slate-400">executable: </span>
                <span className="text-sky-300">{hooksData.pre_backup_hook.executable}</span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-slate-400">args:</span>
                {hooksData.pre_backup_hook.args.map((arg, idx) => (
                  <span
                    key={`${idx}-${arg}`}
                    className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-200"
                  >
                    {arg}
                  </span>
                ))}
              </div>
              {hooksData.pre_backup_hook.working_dir && (
                <div>
                  <span className="text-slate-400">working_dir: </span>
                  <span className="text-slate-200">{hooksData.pre_backup_hook.working_dir}</span>
                </div>
              )}
              <div className="break-all">
                <span className="text-slate-400">sha256: </span>
                <span className="text-slate-200">{hooksData.pre_backup_hook.hook_spec_sha256}</span>
              </div>
            </div>
          ) : (
            !hooksData.hook_validation_error && (
              <p className="text-slate-500">No pre_backup_hook declared in hub-app.yaml.</p>
            )
          )}
        </div>
      )}

      {/* App Backups Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Application Backups</h2>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-[11px]">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="py-1.5 pr-3">Created</th>
                <th className="py-1.5 pr-3">Status</th>
                <th className="py-1.5 pr-3">Snapshot</th>
                <th className="py-1.5 pr-3">Size</th>
                <th className="py-1.5 pr-3">Hook</th>
                <th className="py-1.5">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {backups.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-4 text-center text-slate-500">
                    No backups yet for {app.app_id}.
                  </td>
                </tr>
              ) : (
                backups.map((b) => (
                  <tr key={b.id}>
                    <td className="py-2 pr-3 font-mono text-slate-300">
                      {new Date(b.created_at).toLocaleString()}
                    </td>
                    <td className="py-2 pr-3">
                      <StateBadge value={b.status} />
                    </td>
                    <td className="py-2 pr-3 font-mono text-slate-300">
                      {b.restic_snapshot_id ? b.restic_snapshot_id.slice(0, 12) : "—"}
                    </td>
                    <td className="py-2 pr-3 font-mono text-slate-300">{formatBytes(b.size_bytes)}</td>
                    <td className="py-2 pr-3 font-mono text-slate-300">
                      {b.hook_executed ? `exit ${b.hook_exit_code ?? "?"}` : "—"}
                    </td>
                    <td className="py-2">
                      {b.status === "succeeded" ? (
                        <div className="flex gap-1.5">
                          <button
                            type="button"
                            onClick={() => {
                              setRestoreTarget(b);
                              setRestoreMode("drill");
                              setRestoreReason("");
                            }}
                            className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-200"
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
                            className="rounded border border-rose-500/40 bg-rose-500/10 px-2 py-0.5 text-rose-200"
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
      </div>

      {/* App Restores */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Application Restore Jobs</h2>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-[11px]">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="py-1.5 pr-3">Created</th>
                <th className="py-1.5 pr-3">Mode</th>
                <th className="py-1.5 pr-3">Backup</th>
                <th className="py-1.5 pr-3">Status</th>
                <th className="py-1.5">Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {restores.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-4 text-center text-slate-500">
                    No restore jobs yet.
                  </td>
                </tr>
              ) : (
                restores.map((r) => (
                  <tr key={r.id}>
                    <td className="py-2 pr-3 font-mono text-slate-300">
                      {new Date(r.created_at).toLocaleString()}
                    </td>
                    <td className="py-2 pr-3">
                      <StateBadge value={r.mode} />
                    </td>
                    <td className="py-2 pr-3 font-mono text-slate-300">{r.backup_id.slice(0, 8)}</td>
                    <td className="py-2 pr-3">
                      <StateBadge value={r.status} />
                    </td>
                    <td className="py-2 text-slate-300">{r.reason}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Approve Hook Modal */}
      <Modal
        open={approveOpen}
        title="Approve Pre-Backup Hook"
        subtitle="Approves the exact canonical SHA-256 of the current manifest hook."
        onClose={() => setApproveOpen(false)}
      >
        <div className="space-y-3 text-xs">
          <div className="break-all rounded border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-200">
            {hooksData?.pre_backup_hook?.hook_spec_sha256}
          </div>
          <label className="block">
            <span className="text-slate-300">Approval reason (required)</span>
            <input
              type="text"
              aria-label="Approval reason"
              value={approveReason}
              onChange={(e) => setApproveReason(e.target.value)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-200"
            />
          </label>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setApproveOpen(false)}
              className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={approveMutation.isPending || !approveReason.trim()}
              onClick={() => approveMutation.mutate()}
              className="rounded bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500 disabled:opacity-40"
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
        <div className="space-y-4 text-xs text-slate-300">
          <p>
            Revoking pauses future Layer 2 backups for <strong>{app.app_id}</strong> until re-approved.
          </p>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setRevokeOpen(false)}
              className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={revokeMutation.isPending}
              onClick={() => revokeMutation.mutate()}
              className="rounded bg-rose-600 px-3 py-1.5 font-medium text-white hover:bg-rose-500"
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
          <div className="space-y-3 text-xs">
            {restoreMode === "live" && (
              <div className="space-y-2 rounded-lg border border-rose-500/40 bg-rose-950/30 p-3 text-rose-200">
                <label className="block">
                  <span>Type exact Backup ID ({restoreTarget.id})</span>
                  <input
                    type="text"
                    value={confirmBackupId}
                    onChange={(e) => setConfirmBackupId(e.target.value)}
                    className="mt-1 w-full rounded border border-rose-500/40 bg-slate-950 px-2 py-1 font-mono text-slate-200"
                  />
                </label>
                <label className="block">
                  <span>Type exact App ID ({app.app_id})</span>
                  <input
                    type="text"
                    value={confirmAppId}
                    onChange={(e) => setConfirmAppId(e.target.value)}
                    className="mt-1 w-full rounded border border-rose-500/40 bg-slate-950 px-2 py-1 font-mono text-slate-200"
                  />
                </label>
                <label className="flex items-center gap-2">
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
              <span className="text-slate-300">Reason (required)</span>
              <input
                type="text"
                value={restoreReason}
                onChange={(e) => setRestoreReason(e.target.value)}
                className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-200"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setRestoreTarget(null)}
                className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={
                  restoreMutation.isPending || !restoreReason.trim() || !liveConfirmValid
                }
                onClick={() => restoreMutation.mutate()}
                className={`rounded px-3 py-1.5 font-medium text-white disabled:opacity-40 ${
                  restoreMode === "live"
                    ? "bg-rose-600 hover:bg-rose-500"
                    : "bg-sky-600 hover:bg-sky-500"
                }`}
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
