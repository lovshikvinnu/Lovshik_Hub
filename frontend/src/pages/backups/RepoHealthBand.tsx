import { Archive, CloudUpload, DatabaseBackup, ShieldCheck, Trash2 } from "lucide-react";
import type { BackupRepoStatusResponse } from "../../api/types";
import { StateBadge } from "../../components/StateBadge";
import { formatBytes, formatTimestamp } from "../../lib/format";

export interface OffsiteDerivedState {
  enabled: boolean;
  custodyOk: boolean;
  custodyError: string | null;
  initialized: boolean;
  endpointHost: string | null;
  syncRunning: boolean;
  lastSyncAt: string | null;
  lastSyncOk: boolean | null;
  lastCopied: number | null;
  lastSkipped: number | null;
  canInit: boolean;
  actionsDisabled: boolean;
  disabledReason: string | null;
}

export function RepoHealthBand({
  status,
  localActionsDisabled,
  localDisabledReason,
  canInitLocal,
  triggerPending,
  offsite,
  offsiteSyncPending,
  offsiteCheckPending,
  onInitLocal,
  onTriggerLocal,
  onOpenCheck,
  onOpenPrune,
  onInitOffsite,
  onSyncOffsite,
  onCheckOffsite,
}: {
  status: BackupRepoStatusResponse;
  localActionsDisabled: boolean;
  localDisabledReason: string | null;
  canInitLocal: boolean;
  triggerPending: boolean;
  offsite: OffsiteDerivedState;
  offsiteSyncPending: boolean;
  offsiteCheckPending: boolean;
  onInitLocal: () => void;
  onTriggerLocal: (layer: "layer1" | "full") => void;
  onOpenCheck: () => void;
  onOpenPrune: () => void;
  onInitOffsite: () => void;
  onSyncOffsite: () => void;
  onCheckOffsite: () => void;
}) {
  return (
    <div className="ui-panel grid divide-y divide-hairline overflow-hidden text-xs lg:grid-cols-2 lg:divide-x lg:divide-y-0">
      {/* Local Primary Repository */}
      <section className="flex flex-col">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-[13px] font-semibold text-ink">Repository Health</h2>
            <StateBadge value={status.backend} />
            <StateBadge value={status.repo_initialized ? "healthy" : "pending"} />
            {status.repo_busy && <StateBadge value="running" />}
          </div>
          {canInitLocal && (
            <button
              type="button"
              onClick={onInitLocal}
              className="ui-btn-primary py-1 text-[11px]"
            >
              Initialize Repository
            </button>
          )}
        </div>

        <div className="flex flex-1 flex-col gap-4 p-4">
          <div className="grid gap-3 text-[11px] sm:grid-cols-2">
            <div>
              <div className="text-ink-muted">Restic Binary</div>
              <div className="mt-0.5 font-mono text-ink tabular-nums">
                {status.restic_available ? (
                  status.restic_version ?? "available"
                ) : (
                  <span className="text-[var(--status-warning-text)]">
                    Missing (see docs/runbooks/backup-and-dr.md)
                  </span>
                )}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Password Custody</div>
              <div className="mt-0.5 font-mono">
                {status.password_custody_ok ? (
                  <span className="text-[var(--status-healthy-text)]">OK (0600)</span>
                ) : (
                  <span className="text-[var(--status-critical-text)]">
                    {status.password_custody_error ?? "Unavailable"}
                  </span>
                )}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Free Disk Space</div>
              <div className="mt-0.5 font-mono tabular-nums">
                <span
                  className={
                    status.free_bytes_ok ? "text-ink" : "text-[var(--status-warning-text)]"
                  }
                >
                  {formatBytes(status.free_bytes)}{" "}
                  {!status.free_bytes_ok && status.agent_reachable ? "(low)" : ""}
                </span>
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Scheduler / Counts</div>
              <div className="mt-0.5 font-mono text-ink tabular-nums">
                {status.scheduler_enabled ? "enabled" : "disabled"} · {status.total_succeeded} ok /{" "}
                {status.failed_24h} fail(24h)
              </div>
            </div>
          </div>

          <div className="grid gap-3 border-t border-hairline pt-3 text-[11px] sm:grid-cols-2">
            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-ink-muted">Last Check</span>
                {status.check_running ? (
                  <StateBadge value="running" />
                ) : status.last_check_ok !== null ? (
                  <StateBadge value={status.last_check_ok ? "succeeded" : "failed"} />
                ) : (
                  <span className="text-ink-muted">Never</span>
                )}
              </div>
              <div className="mt-1 font-mono text-ink-secondary tabular-nums">
                {formatTimestamp(status.last_check_at)}
                {status.last_check_subset ? ` · subset=${status.last_check_subset}` : ""}
              </div>
              {status.last_check_summary && (
                <div className="mt-0.5 truncate font-mono text-ink-muted" title={status.last_check_summary}>
                  {status.last_check_summary}
                </div>
              )}
            </div>

            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-ink-muted">Last Prune</span>
                {status.prune_running ? (
                  <StateBadge value="running" />
                ) : status.last_prune_ok !== null ? (
                  <StateBadge value={status.last_prune_ok ? "succeeded" : "failed"} />
                ) : (
                  <span className="text-ink-muted">Never</span>
                )}
              </div>
              <div className="mt-1 font-mono text-ink-secondary tabular-nums">
                {formatTimestamp(status.last_prune_at)}
                {status.last_prune_dry_run !== null
                  ? ` · ${status.last_prune_dry_run ? "dry-run" : "live"}`
                  : ""}
                {status.last_prune_kept_count !== null
                  ? ` · kept=${status.last_prune_kept_count} removed=${status.last_prune_removed_count ?? 0}`
                  : ""}
              </div>
              {status.last_prune_summary && (
                <div className="mt-0.5 truncate font-mono text-ink-muted" title={status.last_prune_summary}>
                  {status.last_prune_summary}
                </div>
              )}
            </div>
          </div>

          <div className="mt-auto space-y-2 border-t border-hairline pt-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={localActionsDisabled || triggerPending}
                title={localDisabledReason ?? undefined}
                onClick={() => onTriggerLocal("layer1")}
                className="ui-btn-primary py-1 text-[11px]"
              >
                <DatabaseBackup className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Backup Layer 1
              </button>
              <button
                type="button"
                disabled={localActionsDisabled || triggerPending}
                title={localDisabledReason ?? undefined}
                onClick={() => onTriggerLocal("full")}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <Archive className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Backup Full
              </button>
              <button
                type="button"
                disabled={localActionsDisabled}
                title={localDisabledReason ?? undefined}
                onClick={onOpenCheck}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <ShieldCheck className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Check Integrity
              </button>
              <button
                type="button"
                disabled={localActionsDisabled}
                title={localDisabledReason ?? undefined}
                onClick={onOpenPrune}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <Trash2 className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Retention / Prune
              </button>
            </div>
            {localDisabledReason && (
              <p className="text-[11px] text-ink-muted">{localDisabledReason}</p>
            )}
          </div>
        </div>
      </section>

      {/* Offsite S3 Repository */}
      <section data-testid="offsite-s3-card" className="flex flex-col">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-[13px] font-semibold text-ink">Offsite S3 Replication</h2>
            <StateBadge value="s3" />
            {!offsite.enabled ? (
              <StateBadge value="disabled" />
            ) : !offsite.custodyOk ? (
              <StateBadge value="failed" />
            ) : offsite.initialized ? (
              <StateBadge value="healthy" />
            ) : (
              <StateBadge value="pending" />
            )}
            {offsite.syncRunning && <StateBadge value="running" />}
          </div>
          {offsite.canInit && (
            <button
              type="button"
              onClick={onInitOffsite}
              className="ui-btn-primary py-1 text-[11px]"
            >
              Initialize Offsite S3
            </button>
          )}
        </div>

        <div className="flex flex-1 flex-col gap-4 p-4">
          <div className="grid gap-3 text-[11px] sm:grid-cols-2">
            <div>
              <div className="text-ink-muted">Status</div>
              <div className="mt-0.5 break-words font-mono text-ink">
                {!offsite.enabled
                  ? "Disabled"
                  : !offsite.custodyOk
                    ? `Custody Error: ${offsite.custodyError ?? "Unavailable"}`
                    : offsite.initialized
                      ? "Initialized"
                      : "Uninitialized"}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Endpoint Host</div>
              <div className="mt-0.5 break-all font-mono text-ink">
                {offsite.endpointHost ?? "—"}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Credentials Custody</div>
              <div className="mt-0.5 font-mono">
                {!offsite.enabled ? (
                  <span className="text-ink-muted">—</span>
                ) : offsite.custodyOk ? (
                  <span className="text-[var(--status-healthy-text)]">Custody OK (0600)</span>
                ) : (
                  <span className="text-[var(--status-critical-text)]">Custody Error</span>
                )}
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Last Offsite Sync</div>
              <div className="mt-0.5 font-mono text-ink tabular-nums">
                {offsite.lastSyncAt ? formatTimestamp(offsite.lastSyncAt) : "Never"}
                {offsite.lastSyncOk !== null
                  ? ` · copied=${offsite.lastCopied ?? 0} skipped=${offsite.lastSkipped ?? 0}`
                  : ""}
              </div>
            </div>
          </div>

          <div className="mt-auto space-y-2 border-t border-hairline pt-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={offsite.actionsDisabled || offsiteSyncPending}
                title={offsite.disabledReason ?? undefined}
                onClick={onSyncOffsite}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <CloudUpload className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Sync Now
              </button>
              <button
                type="button"
                disabled={offsite.actionsDisabled || offsiteCheckPending}
                title={offsite.disabledReason ?? undefined}
                onClick={onCheckOffsite}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <ShieldCheck className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                Check Offsite
              </button>
            </div>
            {offsite.disabledReason && (
              <p className="text-[11px] text-ink-muted">{offsite.disabledReason}</p>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
