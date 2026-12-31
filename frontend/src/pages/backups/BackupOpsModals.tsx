import { AlertTriangle } from "lucide-react";
import type { BackupResponse } from "../../api/types";
import { Banner } from "../../components/Banner";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";

export function BackupOpsModals({
  error,
  initModalOpen,
  onCloseInit,
  onConfirmInit,
  initPending,
  offsiteInitModalOpen,
  onCloseOffsiteInit,
  onConfirmOffsiteInit,
  offsiteInitPending,
  checkModalOpen,
  onCloseCheck,
  checkSubset,
  onCheckSubsetChange,
  checkReason,
  onCheckReasonChange,
  onConfirmCheck,
  checkPending,
  pruneModalOpen,
  onClosePrune,
  pruneKeepLast,
  onPruneKeepLastChange,
  pruneKeepDaily,
  onPruneKeepDailyChange,
  pruneKeepWeekly,
  onPruneKeepWeeklyChange,
  pruneKeepMonthly,
  onPruneKeepMonthlyChange,
  pruneTags,
  onPruneTagsChange,
  pruneDryRun,
  onPruneDryRunChange,
  pruneConfirm,
  onPruneConfirmChange,
  pruneReason,
  onPruneReasonChange,
  onConfirmPrune,
  prunePending,
  restoreTarget,
  onCloseRestore,
  restoreMode,
  confirmBackupId,
  onConfirmBackupIdChange,
  confirmAppId,
  onConfirmAppIdChange,
  confirmOverwrite,
  onConfirmOverwriteChange,
  stopAppFirst,
  onStopAppFirstChange,
  skipSafetyBackup,
  onSkipSafetyBackupChange,
  restoreReason,
  onRestoreReasonChange,
  liveConfirmValid,
  onConfirmRestore,
  restorePending,
}: {
  error?: unknown;
  initModalOpen: boolean;
  onCloseInit: () => void;
  onConfirmInit: () => void;
  initPending: boolean;
  offsiteInitModalOpen: boolean;
  onCloseOffsiteInit: () => void;
  onConfirmOffsiteInit: () => void;
  offsiteInitPending: boolean;
  checkModalOpen: boolean;
  onCloseCheck: () => void;
  checkSubset: "none" | "5%" | "10%" | "all";
  onCheckSubsetChange: (v: "none" | "5%" | "10%" | "all") => void;
  checkReason: string;
  onCheckReasonChange: (v: string) => void;
  onConfirmCheck: () => void;
  checkPending: boolean;
  pruneModalOpen: boolean;
  onClosePrune: () => void;
  pruneKeepLast: number;
  onPruneKeepLastChange: (v: number) => void;
  pruneKeepDaily: number;
  onPruneKeepDailyChange: (v: number) => void;
  pruneKeepWeekly: number;
  onPruneKeepWeeklyChange: (v: number) => void;
  pruneKeepMonthly: number;
  onPruneKeepMonthlyChange: (v: number) => void;
  pruneTags: string;
  onPruneTagsChange: (v: string) => void;
  pruneDryRun: boolean;
  onPruneDryRunChange: (v: boolean) => void;
  pruneConfirm: boolean;
  onPruneConfirmChange: (v: boolean) => void;
  pruneReason: string;
  onPruneReasonChange: (v: string) => void;
  onConfirmPrune: () => void;
  prunePending: boolean;
  restoreTarget: BackupResponse | null;
  onCloseRestore: () => void;
  restoreMode: "drill" | "stage" | "live";
  confirmBackupId: string;
  onConfirmBackupIdChange: (v: string) => void;
  confirmAppId: string;
  onConfirmAppIdChange: (v: string) => void;
  confirmOverwrite: boolean;
  onConfirmOverwriteChange: (v: boolean) => void;
  stopAppFirst: boolean;
  onStopAppFirstChange: (v: boolean) => void;
  skipSafetyBackup: boolean;
  onSkipSafetyBackupChange: (v: boolean) => void;
  restoreReason: string;
  onRestoreReasonChange: (v: string) => void;
  liveConfirmValid: boolean;
  onConfirmRestore: () => void;
  restorePending: boolean;
}) {
  return (
    <>
      <Modal
        open={initModalOpen}
        title="Initialize Restic Repository"
        subtitle="Creates the encrypted local repository using the configured 0600 password file."
        onClose={onCloseInit}
      >
        <div className="space-y-4 text-xs text-ink-secondary">
          {error != null && <ProblemAlert error={error} />}
          <p className="leading-relaxed">
            Ensure your Restic password file is backed up in offline key escrow before
            initializing. Losing this password permanently renders all backups unreadable.
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={onCloseInit} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={initPending}
              onClick={onConfirmInit}
              className="ui-btn-primary"
            >
              Confirm Initialize
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={offsiteInitModalOpen}
        title="Initialize Offsite S3 Repository"
        onClose={onCloseOffsiteInit}
      >
        <div className="space-y-4 text-xs text-ink-secondary">
          {error != null && <ProblemAlert error={error} />}
          <p className="leading-relaxed">
            Initialize the configured S3 offsite Restic repository using chunker parameters copied
            from the local primary repository (
            <code className="font-mono text-ink">--copy-chunker-params</code>)?
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={onCloseOffsiteInit} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={offsiteInitPending}
              onClick={onConfirmOffsiteInit}
              className="ui-btn-primary"
            >
              Confirm Initialize
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={checkModalOpen}
        title="Check Repository Integrity"
        subtitle="Runs restic check asynchronously and stamps last_verified_at on success."
        onClose={onCloseCheck}
      >
        <div className="space-y-4 text-xs">
          {error != null && <ProblemAlert error={error} />}
          <label className="block">
            <span className="ui-label">Data Subset</span>
            <select
              value={checkSubset}
              onChange={(e) =>
                onCheckSubsetChange(e.target.value as "none" | "5%" | "10%" | "all")
              }
              className="ui-input py-1.5 text-xs"
            >
              <option value="none">Metadata only (none)</option>
              <option value="5%">5% data sample</option>
              <option value="10%">10% data sample</option>
              <option value="all">Full data verification (all)</option>
            </select>
          </label>
          <label className="block">
            <span className="ui-label">Reason (optional)</span>
            <input
              type="text"
              value={checkReason}
              onChange={(e) => onCheckReasonChange(e.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </label>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={onCloseCheck} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={checkPending}
              onClick={onConfirmCheck}
              className="ui-btn-primary"
            >
              Start Check
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={pruneModalOpen}
        title="Retention / Prune Policy"
        subtitle="Runs restic forget. Dry-run is enabled by default."
        onClose={onClosePrune}
      >
        <div className="space-y-4 text-xs">
          {error != null && <ProblemAlert error={error} />}
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="ui-label">keep_last</span>
              <input
                type="number"
                min={1}
                value={pruneKeepLast}
                onChange={(e) => onPruneKeepLastChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_daily</span>
              <input
                type="number"
                min={0}
                value={pruneKeepDaily}
                onChange={(e) => onPruneKeepDailyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_weekly</span>
              <input
                type="number"
                min={0}
                value={pruneKeepWeekly}
                onChange={(e) => onPruneKeepWeeklyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_monthly</span>
              <input
                type="number"
                min={0}
                value={pruneKeepMonthly}
                onChange={(e) => onPruneKeepMonthlyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
          </div>
          <label className="block">
            <span className="ui-label">Tags (comma-separated, optional)</span>
            <input
              type="text"
              value={pruneTags}
              onChange={(e) => onPruneTagsChange(e.target.value)}
              placeholder="layer2, app:akira"
              className="ui-input py-1.5 font-mono text-xs"
            />
          </label>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={pruneDryRun}
              onChange={(e) => {
                onPruneDryRunChange(e.target.checked);
                if (e.target.checked) onPruneConfirmChange(false);
              }}
            />
            Dry run only (safe preview)
          </label>
          {!pruneDryRun && (
            <div className="space-y-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-canvas p-3 text-ink-secondary">
              <div className="flex items-center gap-1.5 font-medium text-[var(--status-critical-text)]">
                <AlertTriangle className="h-3.5 w-3.5 text-[var(--status-critical)]" strokeWidth={1.75} aria-hidden="true" />
                Destructive prune permanently removes unreferenced snapshots.
              </div>
              <label className="flex items-center gap-2 text-ink">
                <input
                  type="checkbox"
                  checked={pruneConfirm}
                  onChange={(e) => onPruneConfirmChange(e.target.checked)}
                />
                I confirm permanent snapshot pruning
              </label>
              <label className="block">
                <span className="ui-label">Reason (required)</span>
                <input
                  type="text"
                  value={pruneReason}
                  onChange={(e) => onPruneReasonChange(e.target.value)}
                  className="ui-input py-1.5 text-xs"
                />
              </label>
            </div>
          )}
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={onClosePrune} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={prunePending || (!pruneDryRun && (!pruneConfirm || !pruneReason.trim()))}
              onClick={onConfirmPrune}
              className={pruneDryRun ? "ui-btn-primary" : "ui-btn-danger-solid"}
            >
              {pruneDryRun ? "Run Dry-Run" : "Prune Snapshots"}
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={restoreTarget !== null}
        title={
          restoreMode === "live"
            ? "Confirm Live Layer 2 Restore"
            : restoreMode === "stage"
              ? "Stage Layer 1 Snapshot"
              : "Run Restore Drill"
        }
        subtitle={
          restoreTarget
            ? `Backup ${restoreTarget.id} (${restoreTarget.layer}${restoreTarget.app_id ? ` / ${restoreTarget.app_id}` : ""})`
            : undefined
        }
        onClose={onCloseRestore}
      >
        {restoreTarget && (
          <div className="space-y-4 text-xs">
            {error != null && <ProblemAlert error={error} />}
            {restoreMode === "stage" && (
              <Banner tone="warning">
                Staging extracts to disk for offline cutover. Once complete, stop hub-api and run{" "}
                <code className="font-mono text-[11px] text-[var(--status-warning-text)]">
                  python -m hub.cli backup restore-control-plane
                </code>
                .
              </Banner>
            )}
            {restoreMode === "live" && (
              <div className="space-y-3 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-canvas p-3 text-ink-secondary">
                <div className="font-medium text-[var(--status-critical-text)]">
                  Live restore overwrites declared Docker volumes for {restoreTarget.app_id}.
                </div>
                <label className="block">
                  <span className="text-ink">Type exact Backup ID ({restoreTarget.id})</span>
                  <input
                    type="text"
                    aria-label="Confirm backup ID"
                    value={confirmBackupId}
                    onChange={(e) => onConfirmBackupIdChange(e.target.value)}
                    className="ui-input mt-1 py-1.5 font-mono text-xs"
                  />
                </label>
                <label className="block">
                  <span className="text-ink">Type exact App ID ({restoreTarget.app_id})</span>
                  <input
                    type="text"
                    aria-label="Confirm app ID"
                    value={confirmAppId}
                    onChange={(e) => onConfirmAppIdChange(e.target.value)}
                    className="ui-input mt-1 py-1.5 font-mono text-xs"
                  />
                </label>
                <label className="flex items-center gap-2 text-ink">
                  <input
                    type="checkbox"
                    checked={confirmOverwrite}
                    onChange={(e) => onConfirmOverwriteChange(e.target.checked)}
                  />
                  I confirm overwriting current volume contents
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={stopAppFirst}
                    onChange={(e) => onStopAppFirstChange(e.target.checked)}
                  />
                  Stop application automatically before restoring
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={skipSafetyBackup}
                    onChange={(e) => onSkipSafetyBackupChange(e.target.checked)}
                  />
                  Skip pre-restore safety backup (not recommended)
                </label>
              </div>
            )}
            <label className="block">
              <span className="ui-label">Reason (required)</span>
              <input
                type="text"
                aria-label="Restore reason"
                value={restoreReason}
                onChange={(e) => onRestoreReasonChange(e.target.value)}
                className="ui-input py-1.5 text-xs"
              />
            </label>
            <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
              <button type="button" onClick={onCloseRestore} className="ui-btn-secondary">
                Cancel
              </button>
              <button
                type="button"
                disabled={restorePending || !restoreReason.trim() || !liveConfirmValid}
                onClick={onConfirmRestore}
                className={restoreMode === "live" ? "ui-btn-danger-solid" : "ui-btn-primary"}
              >
                {restoreMode === "live"
                  ? "Execute Live Restore"
                  : restoreMode === "stage"
                    ? "Stage Snapshot"
                    : "Start Drill"}
              </button>
            </div>
          </div>
        )}
      </Modal>
    </>
  );
}
