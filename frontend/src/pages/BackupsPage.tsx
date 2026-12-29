import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  CloudUpload,
  DatabaseBackup,
  RefreshCw,
  ServerOff,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { backupsApi } from "../api/endpoints";
import type {
  BackupResponse,
  BackupScheduleResponse,
  RestoreJobResponse,
} from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}

function offlineCliCommand(jobId: string): string {
  return `python -m hub.cli backup restore-control-plane --stage-id stage-${jobId} --confirm hub-control-plane --i-stopped-hub-api`;
}

export function BackupsPage() {
  const queryClient = useQueryClient();

  // Filters
  const [layerFilter, setLayerFilter] = useState("");
  const [appFilter, setAppFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [triggerFilter, setTriggerFilter] = useState("");
  const [backendFilter, setBackendFilter] = useState("");

  // Loaded pages
  const [extraBackups, setExtraBackups] = useState<BackupResponse[]>([]);
  const [backupsCursor, setBackupsCursor] = useState<string | null>(null);
  const [loadingMoreBackups, setLoadingMoreBackups] = useState(false);

  const [extraRestores, setExtraRestores] = useState<RestoreJobResponse[]>([]);
  const [restoresCursor, setRestoresCursor] = useState<string | null>(null);
  const [loadingMoreRestores, setLoadingMoreRestores] = useState(false);

  // Modals
  const [initModalOpen, setInitModalOpen] = useState(false);
  const [offsiteInitModalOpen, setOffsiteInitModalOpen] = useState(false);
  const [checkModalOpen, setCheckModalOpen] = useState(false);
  const [checkSubset, setCheckSubset] = useState<"none" | "5%" | "10%" | "all">("none");
  const [checkReason, setCheckReason] = useState("");

  const [pruneModalOpen, setPruneModalOpen] = useState(false);
  const [pruneKeepLast, setPruneKeepLast] = useState(7);
  const [pruneKeepDaily, setPruneKeepDaily] = useState(7);
  const [pruneKeepWeekly, setPruneKeepWeekly] = useState(4);
  const [pruneKeepMonthly, setPruneKeepMonthly] = useState(6);
  const [pruneTags, setPruneTags] = useState("");
  const [pruneDryRun, setPruneDryRun] = useState(true);
  const [pruneConfirm, setPruneConfirm] = useState(false);
  const [pruneReason, setPruneReason] = useState("");

  const [restoreTarget, setRestoreTarget] = useState<BackupResponse | null>(null);
  const [restoreMode, setRestoreMode] = useState<"drill" | "stage" | "live">("drill");
  const [restoreReason, setRestoreReason] = useState("");
  const [confirmBackupId, setConfirmBackupId] = useState("");
  const [confirmAppId, setConfirmAppId] = useState("");
  const [confirmOverwrite, setConfirmOverwrite] = useState(false);
  const [stopAppFirst, setStopAppFirst] = useState(false);
  const [skipSafetyBackup, setSkipSafetyBackup] = useState(false);

  const [schedModalOpen, setSchedModalOpen] = useState(false);
  const [editingSched, setEditingSched] = useState<BackupScheduleResponse | null>(null);
  const [schedName, setSchedName] = useState("");
  const [schedEnabled, setSchedEnabled] = useState(true);
  const [schedLayer, setSchedLayer] = useState<"layer1" | "layer2" | "full">("layer1");
  const [schedAppId, setSchedAppId] = useState("");
  const [schedKind, setSchedKind] = useState<"interval_hours" | "daily_utc" | "weekly_utc">("daily_utc");
  const [schedIntervalHours, setSchedIntervalHours] = useState(24);
  const [schedTimeUtc, setSchedTimeUtc] = useState("03:00");
  const [schedDayOfWeek, setSchedDayOfWeek] = useState(0);
  const [schedKeepLast, setSchedKeepLast] = useState(7);
  const [schedKeepDaily, setSchedKeepDaily] = useState(7);
  const [schedKeepWeekly, setSchedKeepWeekly] = useState(4);
  const [schedKeepMonthly, setSchedKeepMonthly] = useState(6);
  const [schedAutoPrune, setSchedAutoPrune] = useState(false);
  const [deleteSchedTarget, setDeleteSchedTarget] = useState<BackupScheduleResponse | null>(null);

  const [actionError, setActionError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const statusQuery = useQuery({
    queryKey: ["backups-status"],
    queryFn: () => backupsApi.getStatus(),
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const d = q.state.data;
      if (
        d &&
        (d.repo_busy ||
          d.check_running ||
          d.prune_running ||
          d.offsite_sync_running ||
          d.offsite?.sync_running ||
          d.offsite?.check_running ||
          d.offsite?.prune_running)
      ) {
        return 3_000;
      }
      return 10_000;
    },
  });

  const backupsQuery = useQuery({
    queryKey: ["backups-list", layerFilter, appFilter, statusFilter, triggerFilter, backendFilter],
    queryFn: () =>
      backupsApi.listBackups({
        layer: layerFilter || undefined,
        app_id: appFilter.trim() || undefined,
        status: statusFilter || undefined,
        trigger_type: triggerFilter || undefined,
        repo_backend: backendFilter || undefined,
        limit: 20,
      }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const hasActive = (q.state.data?.items ?? []).some(
        (b) => b.status === "queued" || b.status === "running",
      );
      return hasActive ? 3_000 : false;
    },
  });

  useEffect(() => {
    setExtraBackups([]);
    setBackupsCursor(null);
  }, [layerFilter, appFilter, statusFilter, triggerFilter, backendFilter]);

  const restoresQuery = useQuery({
    queryKey: ["backups-restores"],
    queryFn: () => backupsApi.listRestores({ limit: 20 }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) => {
      const hasActive = (q.state.data?.items ?? []).some(
        (r) => r.status === "queued" || r.status === "running",
      );
      return hasActive ? 3_000 : false;
    },
  });

  const schedulesQuery = useQuery({
    queryKey: ["backups-schedules"],
    queryFn: () => backupsApi.listSchedules({ limit: 50 }),
  });

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["backups-status"] });
    void queryClient.invalidateQueries({ queryKey: ["backups-list"] });
    void queryClient.invalidateQueries({ queryKey: ["backups-restores"] });
    void queryClient.invalidateQueries({ queryKey: ["backups-schedules"] });
    void queryClient.invalidateQueries({ queryKey: ["system-status"] });
  }

  const initMutation = useMutation({
    mutationFn: () => backupsApi.initRepo({ confirm_init: true }),
    onSuccess: () => {
      setInitModalOpen(false);
      setActionError(null);
      setNotice("Restic repository initialized.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const offsiteInitMutation = useMutation({
    mutationFn: () => backupsApi.initOffsiteRepo({ confirm_init: true }),
    onSuccess: () => {
      setOffsiteInitModalOpen(false);
      setActionError(null);
      setNotice("S3 offsite repository initialized.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const offsiteSyncMutation = useMutation({
    mutationFn: () => backupsApi.syncOffsiteBackups({}),
    onSuccess: () => {
      setActionError(null);
      setNotice("Offsite S3 sync scheduled.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const offsiteCheckMutation = useMutation({
    mutationFn: () => backupsApi.checkOffsiteRepo({ read_data_subset: "none" }),
    onSuccess: () => {
      setActionError(null);
      setNotice("Offsite S3 integrity check scheduled.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const triggerMutation = useMutation({
    mutationFn: (layer: "layer1" | "full") => backupsApi.triggerBackup({ layer }),
    onSuccess: (res, layer) => {
      setActionError(null);
      setNotice(`Queued ${layer} backup (${res.backups.length} job${res.backups.length === 1 ? "" : "s"}).`);
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const checkMutation = useMutation({
    mutationFn: () =>
      backupsApi.checkRepo({
        read_data_subset: checkSubset,
        reason: checkReason.trim() || undefined,
      }),
    onSuccess: () => {
      setCheckModalOpen(false);
      setCheckReason("");
      setActionError(null);
      setNotice(`Repository integrity check (${checkSubset}) scheduled.`);
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const pruneMutation = useMutation({
    mutationFn: () =>
      backupsApi.pruneBackups({
        keep_last: pruneKeepLast,
        keep_daily: pruneKeepDaily,
        keep_weekly: pruneKeepWeekly,
        keep_monthly: pruneKeepMonthly,
        dry_run: pruneDryRun,
        confirm_prune: pruneDryRun ? false : pruneConfirm,
        tags: pruneTags
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        reason: pruneReason.trim() || undefined,
      }),
    onSuccess: () => {
      setPruneModalOpen(false);
      setPruneConfirm(false);
      setPruneReason("");
      setActionError(null);
      setNotice(pruneDryRun ? "Retention dry-run scheduled." : "Destructive retention prune scheduled.");
      invalidateAll();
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
    onSuccess: (job) => {
      setRestoreTarget(null);
      setRestoreReason("");
      setConfirmBackupId("");
      setConfirmAppId("");
      setConfirmOverwrite(false);
      setStopAppFirst(false);
      setSkipSafetyBackup(false);
      setActionError(null);
      setNotice(`Restore job ${job.id.slice(0, 8)} (${job.mode}) queued.`);
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const saveSchedMutation = useMutation({
    mutationFn: () => {
      const common = {
        name: schedName.trim(),
        enabled: schedEnabled,
        schedule_kind: schedKind,
        interval_hours: schedKind === "interval_hours" ? schedIntervalHours : null,
        time_utc: schedKind !== "interval_hours" ? schedTimeUtc : null,
        day_of_week: schedKind === "weekly_utc" ? schedDayOfWeek : null,
        keep_last: schedKeepLast,
        keep_daily: schedKeepDaily,
        keep_weekly: schedKeepWeekly,
        keep_monthly: schedKeepMonthly,
        auto_prune: schedAutoPrune,
      };
      if (editingSched) {
        return backupsApi.updateSchedule(editingSched.id, common);
      }
      return backupsApi.createSchedule({
        ...common,
        layer: schedLayer,
        app_id: schedLayer === "layer1" ? null : schedAppId.trim() || null,
      });
    },
    onSuccess: () => {
      setSchedModalOpen(false);
      setEditingSched(null);
      setActionError(null);
      setNotice(editingSched ? "Schedule updated." : "Schedule created.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  const toggleSchedMutation = useMutation({
    mutationFn: (s: BackupScheduleResponse) =>
      backupsApi.updateSchedule(s.id, { enabled: !s.enabled }),
    onSuccess: () => invalidateAll(),
    onError: (err) => setActionError(err),
  });

  const deleteSchedMutation = useMutation({
    mutationFn: (id: string) => backupsApi.deleteSchedule(id),
    onSuccess: () => {
      setDeleteSchedTarget(null);
      setNotice("Schedule deleted.");
      invalidateAll();
    },
    onError: (err) => setActionError(err),
  });

  function openRestoreModal(bkp: BackupResponse, mode: "drill" | "stage" | "live") {
    setActionError(null);
    setRestoreTarget(bkp);
    setRestoreMode(mode);
    setRestoreReason("");
    setConfirmBackupId("");
    setConfirmAppId("");
    setConfirmOverwrite(false);
    setStopAppFirst(false);
    setSkipSafetyBackup(false);
  }

  function openCreateSchedule() {
    setEditingSched(null);
    setSchedName("");
    setSchedEnabled(true);
    setSchedLayer("layer1");
    setSchedAppId("");
    setSchedKind("daily_utc");
    setSchedIntervalHours(24);
    setSchedTimeUtc("03:00");
    setSchedDayOfWeek(0);
    setSchedKeepLast(7);
    setSchedKeepDaily(7);
    setSchedKeepWeekly(4);
    setSchedKeepMonthly(6);
    setSchedAutoPrune(false);
    setSchedModalOpen(true);
  }

  function openEditSchedule(s: BackupScheduleResponse) {
    setEditingSched(s);
    setSchedName(s.name);
    setSchedEnabled(s.enabled);
    setSchedLayer(s.layer as "layer1" | "layer2" | "full");
    setSchedAppId(s.app_id ?? "");
    setSchedKind(s.schedule_kind as "interval_hours" | "daily_utc" | "weekly_utc");
    setSchedIntervalHours(s.interval_hours ?? 24);
    setSchedTimeUtc(s.time_utc ?? "03:00");
    setSchedDayOfWeek(s.day_of_week ?? 0);
    setSchedKeepLast(s.keep_last);
    setSchedKeepDaily(s.keep_daily);
    setSchedKeepWeekly(s.keep_weekly);
    setSchedKeepMonthly(s.keep_monthly);
    setSchedAutoPrune(s.auto_prune);
    setSchedModalOpen(true);
  }

  async function loadMoreBackups() {
    const cursor = backupsCursor ?? backupsQuery.data?.pagination.next_cursor;
    if (!cursor) return;
    setLoadingMoreBackups(true);
    try {
      const page = await backupsApi.listBackups({
        layer: layerFilter || undefined,
        app_id: appFilter.trim() || undefined,
        status: statusFilter || undefined,
        trigger_type: triggerFilter || undefined,
        repo_backend: backendFilter || undefined,
        cursor,
        limit: 20,
      });
      setExtraBackups((prev) => [...prev, ...page.items]);
      setBackupsCursor(page.pagination.next_cursor);
    } finally {
      setLoadingMoreBackups(false);
    }
  }

  async function loadMoreRestores() {
    const cursor = restoresCursor ?? restoresQuery.data?.pagination.next_cursor;
    if (!cursor) return;
    setLoadingMoreRestores(true);
    try {
      const page = await backupsApi.listRestores({ cursor, limit: 20 });
      setExtraRestores((prev) => [...prev, ...page.items]);
      setRestoresCursor(page.pagination.next_cursor);
    } finally {
      setLoadingMoreRestores(false);
    }
  }

  const st = statusQuery.data;
  const backups = [...(backupsQuery.data?.items ?? []), ...extraBackups];
  const hasMoreBackups =
    backupsCursor !== null
      ? Boolean(backupsCursor)
      : Boolean(backupsQuery.data?.pagination.has_more);
  const restores = [...(restoresQuery.data?.items ?? []), ...extraRestores];
  const hasMoreRestores =
    restoresCursor !== null
      ? Boolean(restoresCursor)
      : Boolean(restoresQuery.data?.pagination.has_more);
  const schedules = schedulesQuery.data?.items ?? [];

  const actionsDisabled =
    !st ||
    !st.agent_reachable ||
    !st.restic_available ||
    !st.password_custody_ok ||
    !st.repo_initialized ||
    st.repo_busy;

  const canInitRepo =
    Boolean(st) &&
    st!.agent_reachable &&
    st!.restic_available &&
    st!.password_custody_ok &&
    !st!.repo_initialized;

  const offsite = st?.offsite;
  const offsiteEnabled = Boolean(offsite?.enabled ?? st?.offsite_enabled);
  const offsiteCustodyOk = Boolean(
    offsite?.credentials_custody_ok ?? st?.offsite_credentials_custody_ok,
  );
  const offsiteCustodyError =
    offsite?.credentials_custody_error ?? st?.offsite_credentials_custody_error ?? null;
  const offsiteInitialized = Boolean(
    offsite?.repo_initialized ?? st?.offsite_repo_initialized,
  );
  const offsiteEndpointHost =
    offsite?.endpoint_host ?? st?.offsite_endpoint_host ?? null;
  const offsiteSyncRunning = Boolean(
    offsite?.sync_running ?? st?.offsite_sync_running,
  );
  const offsiteLastSyncAt = offsite?.last_sync_at ?? st?.last_offsite_sync_at ?? null;
  const offsiteLastSyncOk = offsite?.last_sync_ok ?? st?.last_offsite_sync_ok ?? null;
  const offsiteLastCopied = offsite?.last_copied_count ?? st?.last_offsite_copied_count ?? null;
  const offsiteLastSkipped = offsite?.last_skipped_count ?? st?.last_offsite_skipped_count ?? null;
  const canInitOffsite =
    Boolean(st?.agent_reachable) &&
    Boolean(st?.restic_available) &&
    Boolean(st?.repo_initialized) &&
    offsiteEnabled &&
    offsiteCustodyOk &&
    !offsiteInitialized;
  const offsiteActionsDisabled =
    !st?.agent_reachable ||
    !st?.restic_available ||
    !offsiteEnabled ||
    !offsiteCustodyOk ||
    !offsiteInitialized ||
    Boolean(st?.repo_busy) ||
    offsiteSyncRunning;

  const liveConfirmValid =
    restoreMode !== "live" ||
    (restoreTarget !== null &&
      confirmBackupId === restoreTarget.id &&
      confirmAppId === (restoreTarget.app_id ?? "") &&
      confirmOverwrite &&
      restoreReason.trim().length > 0);

  return (
    <div className="space-y-5">
      <PageHeader
        title="Backups & Recovery"
        description="Restic local repository status, Layer 1 control-plane snapshots, Layer 2 volume backups, drills, and schedules."
        actions={
          <button
            type="button"
            onClick={() => invalidateAll()}
            className="ui-btn-secondary"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${statusQuery.isFetching ? "animate-spin" : ""}`}
              strokeWidth={1.75}
            />
            Refresh
          </button>
        }
      />

      {actionError != null && <ProblemAlert error={actionError} />}
      {notice && (
        <div
          role="status"
          className="flex items-center justify-between rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2 text-xs text-ink"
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

      {st && !st.agent_reachable && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle px-3.5 py-3 text-xs text-ink"
        >
          <ServerOff
            className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-warning)]"
            strokeWidth={1.75}
          />
          <div>
            <div className="font-medium text-[var(--status-warning-text)]">Execution agent unreachable</div>
            <p className="mt-0.5 text-ink-secondary">
              Execution agent is unreachable. Repository status and backup actions are paused.
              Cached SQLite history remains visible below.
            </p>
          </div>
        </div>
      )}

      {/* Unified Local Primary + Offsite S3 Hairline Band */}
      {st && (
        <div className="ui-panel grid divide-y divide-hairline overflow-hidden text-xs lg:grid-cols-2 lg:divide-x lg:divide-y-0">
          {/* Local Primary Repository */}
          <section className="flex flex-col">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xs font-semibold text-ink">Repository Health</h2>
                <StateBadge value={st.backend} />
                <StateBadge value={st.repo_initialized ? "healthy" : "pending"} />
                {st.repo_busy && <StateBadge value="running" />}
              </div>
              {canInitRepo && (
                <button
                  type="button"
                  onClick={() => setInitModalOpen(true)}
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
                    {st.restic_available ? (
                      st.restic_version ?? "available"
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
                    {st.password_custody_ok ? (
                      <span className="text-[var(--status-healthy-text)]">OK (0600)</span>
                    ) : (
                      <span className="text-[var(--status-critical-text)]">
                        {st.password_custody_error ?? "Unavailable"}
                      </span>
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-ink-muted">Free Disk Space</div>
                  <div className="mt-0.5 font-mono tabular-nums">
                    <span className={st.free_bytes_ok ? "text-ink" : "text-[var(--status-warning-text)]"}>
                      {formatBytes(st.free_bytes)}{" "}
                      {!st.free_bytes_ok && st.agent_reachable ? "(low)" : ""}
                    </span>
                  </div>
                </div>
                <div>
                  <div className="text-ink-muted">Scheduler / Counts</div>
                  <div className="mt-0.5 font-mono text-ink tabular-nums">
                    {st.scheduler_enabled ? "enabled" : "disabled"} · {st.total_succeeded} ok /{" "}
                    {st.failed_24h} fail(24h)
                  </div>
                </div>
              </div>

              <div className="grid gap-3 border-t border-hairline pt-3 text-[11px] sm:grid-cols-2">
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-ink-muted">Last Check</span>
                    {st.check_running ? (
                      <StateBadge value="running" />
                    ) : st.last_check_ok !== null ? (
                      <StateBadge value={st.last_check_ok ? "succeeded" : "failed"} />
                    ) : (
                      <span className="text-ink-muted">Never</span>
                    )}
                  </div>
                  <div className="mt-1 font-mono text-ink-secondary tabular-nums">
                    {st.last_check_at ? new Date(st.last_check_at).toLocaleString() : "—"}
                    {st.last_check_subset ? ` · subset=${st.last_check_subset}` : ""}
                  </div>
                  {st.last_check_summary && (
                    <div className="mt-0.5 truncate font-mono text-ink-muted">
                      {st.last_check_summary}
                    </div>
                  )}
                </div>

                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-ink-muted">Last Prune</span>
                    {st.prune_running ? (
                      <StateBadge value="running" />
                    ) : st.last_prune_ok !== null ? (
                      <StateBadge value={st.last_prune_ok ? "succeeded" : "failed"} />
                    ) : (
                      <span className="text-ink-muted">Never</span>
                    )}
                  </div>
                  <div className="mt-1 font-mono text-ink-secondary tabular-nums">
                    {st.last_prune_at ? new Date(st.last_prune_at).toLocaleString() : "—"}
                    {st.last_prune_dry_run !== null
                      ? ` · ${st.last_prune_dry_run ? "dry-run" : "live"}`
                      : ""}
                    {st.last_prune_kept_count !== null
                      ? ` · kept=${st.last_prune_kept_count} removed=${st.last_prune_removed_count ?? 0}`
                      : ""}
                  </div>
                  {st.last_prune_summary && (
                    <div className="mt-0.5 truncate font-mono text-ink-muted">
                      {st.last_prune_summary}
                    </div>
                  )}
                </div>
              </div>

              <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-hairline pt-3">
                <button
                  type="button"
                  disabled={actionsDisabled || triggerMutation.isPending}
                  onClick={() => triggerMutation.mutate("layer1")}
                  className="ui-btn-primary py-1 text-[11px]"
                >
                  <DatabaseBackup className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Backup Layer 1
                </button>
                <button
                  type="button"
                  disabled={actionsDisabled || triggerMutation.isPending}
                  onClick={() => triggerMutation.mutate("full")}
                  className="ui-btn-secondary py-1 text-[11px]"
                >
                  <Archive className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Backup Full
                </button>
                <button
                  type="button"
                  disabled={actionsDisabled}
                  onClick={() => setCheckModalOpen(true)}
                  className="ui-btn-secondary py-1 text-[11px]"
                >
                  <ShieldCheck className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Check Integrity
                </button>
                <button
                  type="button"
                  disabled={actionsDisabled}
                  onClick={() => setPruneModalOpen(true)}
                  className="ui-btn-secondary py-1 text-[11px]"
                >
                  <Trash2 className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Retention / Prune
                </button>
              </div>
            </div>
          </section>

          {/* Offsite S3 Repository */}
          <section data-testid="offsite-s3-card" className="flex flex-col">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xs font-semibold text-ink">Offsite S3 Replication</h2>
                <StateBadge value="s3" />
                {!offsiteEnabled ? (
                  <StateBadge value="disabled" />
                ) : !offsiteCustodyOk ? (
                  <StateBadge value="failed" />
                ) : offsiteInitialized ? (
                  <StateBadge value="healthy" />
                ) : (
                  <StateBadge value="pending" />
                )}
                {offsiteSyncRunning && <StateBadge value="running" />}
              </div>
              {canInitOffsite && (
                <button
                  type="button"
                  onClick={() => setOffsiteInitModalOpen(true)}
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
                  <div className="mt-0.5 font-mono text-ink">
                    {!offsiteEnabled
                      ? "Disabled"
                      : !offsiteCustodyOk
                        ? `Custody Error: ${offsiteCustodyError ?? "Unavailable"}`
                        : offsiteInitialized
                          ? "Initialized"
                          : "Uninitialized"}
                  </div>
                </div>
                <div>
                  <div className="text-ink-muted">Endpoint Host</div>
                  <div className="mt-0.5 font-mono text-ink">{offsiteEndpointHost ?? "—"}</div>
                </div>
                <div>
                  <div className="text-ink-muted">Credentials Custody</div>
                  <div className="mt-0.5 font-mono">
                    {!offsiteEnabled ? (
                      <span className="text-ink-muted">—</span>
                    ) : offsiteCustodyOk ? (
                      <span className="text-[var(--status-healthy-text)]">Custody OK (0600)</span>
                    ) : (
                      <span className="text-[var(--status-critical-text)]">Custody Error</span>
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-ink-muted">Last Offsite Sync</div>
                  <div className="mt-0.5 font-mono text-ink tabular-nums">
                    {offsiteLastSyncAt ? new Date(offsiteLastSyncAt).toLocaleString() : "Never"}
                    {offsiteLastSyncOk !== null
                      ? ` · copied=${offsiteLastCopied ?? 0} skipped=${offsiteLastSkipped ?? 0}`
                      : ""}
                  </div>
                </div>
              </div>

              <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-hairline pt-3">
                <button
                  type="button"
                  disabled={offsiteActionsDisabled || offsiteSyncMutation.isPending}
                  onClick={() => offsiteSyncMutation.mutate()}
                  className="ui-btn-secondary py-1 text-[11px]"
                >
                  <CloudUpload className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Sync Now
                </button>
                <button
                  type="button"
                  disabled={offsiteActionsDisabled || offsiteCheckMutation.isPending}
                  onClick={() => offsiteCheckMutation.mutate()}
                  className="ui-btn-secondary py-1 text-[11px]"
                >
                  <ShieldCheck className="h-3.5 w-3.5" strokeWidth={1.75} />
                  Check Offsite
                </button>
              </div>
            </div>
          </section>
        </div>
      )}

      {/* Backups History */}
      <section className="ui-panel overflow-hidden text-xs">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline bg-subtle px-4 py-2.5">
          <div>
            <h2 className="text-xs font-semibold text-ink">Backup History</h2>
            <p className="mt-0.5 text-[11px] text-ink-muted">
              Layer 1 control-plane live cutover runs offline via CLI after staging (never hot
              online).
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter by layer"
              value={layerFilter}
              onChange={(e) => setLayerFilter(e.target.value)}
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
              value={appFilter}
              onChange={(e) => setAppFilter(e.target.value)}
              className="ui-input w-28 py-1 font-mono text-[11px]"
            />
            <select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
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
              value={triggerFilter}
              onChange={(e) => setTriggerFilter(e.target.value)}
              className="ui-input w-auto py-1 text-[11px]"
            >
              <option value="">All triggers</option>
              <option value="manual">manual</option>
              <option value="scheduled">scheduled</option>
              <option value="pre_restore_safety">pre_restore_safety</option>
            </select>
            <select
              aria-label="Filter by backend"
              value={backendFilter}
              onChange={(e) => setBackendFilter(e.target.value)}
              className="ui-input w-auto py-1 text-[11px]"
            >
              <option value="">All backends</option>
              <option value="local">local</option>
              <option value="s3">s3</option>
            </select>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Created</th>
                <th className="ui-th">Layer</th>
                <th className="ui-th">App</th>
                <th className="ui-th">Trigger</th>
                <th className="ui-th">Status</th>
                <th className="ui-th">Snapshot</th>
                <th className="ui-th">Size / Files</th>
                <th className="ui-th">Hook</th>
                <th className="ui-th">Verified</th>
                <th className="ui-th text-right">Actions</th>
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
                  <tr key={b.id} className="hover:bg-subtle">
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {new Date(b.created_at).toLocaleString()}
                    </td>
                    <td className="ui-td">
                      <div className="flex flex-wrap items-center gap-1">
                        <StateBadge value={b.layer} />
                        <StateBadge value={b.repo_backend} />
                      </div>
                    </td>
                    <td className="ui-td ui-mono-id text-ink">{b.app_id ?? "hub"}</td>
                    <td className="ui-td text-ink-secondary">{b.trigger_type}</td>
                    <td className="ui-td">
                      <StateBadge value={b.status} />
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {b.restic_snapshot_id ? b.restic_snapshot_id.slice(0, 12) : "—"}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {formatBytes(b.size_bytes)} / {b.files_count ?? "—"}
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {b.hook_executed ? `exit ${b.hook_exit_code ?? "?"}` : "—"}
                    </td>
                    <td className="ui-td">
                      <div className="flex flex-wrap gap-1">
                        {b.last_verified_at && (
                          <span className="rounded border border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-healthy-text)]">
                            Repo Checked
                          </span>
                        )}
                        {b.restore_verified_at && (
                          <span className="rounded border border-[rgba(96,165,250,0.28)] bg-[rgba(59,130,246,0.08)] px-1.5 py-0.5 text-[10px] leading-none text-[var(--status-info-text)]">
                            Restore Verified
                          </span>
                        )}
                        {!b.last_verified_at && !b.restore_verified_at && (
                          <span className="text-ink-muted">—</span>
                        )}
                      </div>
                    </td>
                    <td className="ui-td whitespace-nowrap text-right">
                      {b.status === "succeeded" ? (
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => openRestoreModal(b, "drill")}
                            className="ui-btn-secondary py-1 text-[11px]"
                          >
                            Drill
                          </button>
                          {b.layer === "layer1" ? (
                            <button
                              type="button"
                              onClick={() => openRestoreModal(b, "stage")}
                              className="ui-btn-secondary py-1 text-[11px] text-[var(--status-warning-text)]"
                            >
                              Stage
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => openRestoreModal(b, "live")}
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
        <div className="border-t border-hairline">
          <CursorLoadMore
            hasMore={hasMoreBackups}
            loading={loadingMoreBackups}
            onLoadMore={() => void loadMoreBackups()}
            loadedCount={backups.length}
          />
        </div>
      </section>

      {/* Restore Jobs */}
      <section className="ui-panel overflow-hidden text-xs">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Restore Jobs</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Created</th>
                <th className="ui-th">Mode</th>
                <th className="ui-th">Layer / App</th>
                <th className="ui-th">Backup</th>
                <th className="ui-th">Safety</th>
                <th className="ui-th">Status</th>
                <th className="ui-th">Verification / Details</th>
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
                  return (
                    <tr key={r.id} className="hover:bg-subtle">
                      <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                        {new Date(r.created_at).toLocaleString()}
                      </td>
                      <td className="ui-td">
                        <StateBadge value={r.mode} />
                      </td>
                      <td className="ui-td ui-mono-id text-ink-secondary">
                        {r.target_layer} / {r.app_id ?? "hub"}
                      </td>
                      <td className="ui-td ui-mono-id text-ink">{r.backup_id.slice(0, 8)}</td>
                      <td className="ui-td ui-mono-id text-ink-secondary">
                        {r.safety_backup_id ? r.safety_backup_id.slice(0, 8) : "—"}
                      </td>
                      <td className="ui-td">
                        <StateBadge value={r.status} />
                      </td>
                      <td className="ui-td font-mono text-[10px] text-ink-secondary">
                        {r.error_summary && (
                          <div className="mb-1 text-[var(--status-critical-text)]">{r.error_summary}</div>
                        )}
                        <div className="flex flex-wrap gap-1 tabular-nums">
                          {typeof v.integrity_check === "string" && (
                            <span className="rounded border border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
                              integrity={v.integrity_check}
                            </span>
                          )}
                          {v.manifest_valid === true && (
                            <span className="rounded border border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
                              manifest=ok
                            </span>
                          )}
                          {v.tar_validated === true && (
                            <span className="rounded border border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] px-1.5 py-0.5 text-[var(--status-healthy-text)]">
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
                          <div className="mt-1.5 rounded border border-hairline border-l-2 border-l-[var(--status-warning)] bg-canvas px-2.5 py-1.5 text-[10px] text-[var(--status-warning-text)]">
                            {offlineCliCommand(r.id)}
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
        <div className="border-t border-hairline">
          <CursorLoadMore
            hasMore={hasMoreRestores}
            loading={loadingMoreRestores}
            onLoadMore={() => void loadMoreRestores()}
            loadedCount={restores.length}
          />
        </div>
      </section>

      {/* Schedules */}
      <section className="ui-panel overflow-hidden text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Backup Schedules (UTC)</h2>
          <button
            type="button"
            onClick={openCreateSchedule}
            className="ui-btn-primary py-1 text-[11px]"
          >
            New Schedule
          </button>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Name</th>
                <th className="ui-th">Enabled</th>
                <th className="ui-th">Scope</th>
                <th className="ui-th">Cadence</th>
                <th className="ui-th">Retention (L/D/W/M)</th>
                <th className="ui-th">Next Run (UTC)</th>
                <th className="ui-th">Last</th>
                <th className="ui-th text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {schedules.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-ink-muted">
                    No schedules configured.
                  </td>
                </tr>
              ) : (
                schedules.map((s) => (
                  <tr key={s.id} className="hover:bg-subtle">
                    <td className="ui-td font-medium text-ink">{s.name}</td>
                    <td className="ui-td">
                      <button
                        type="button"
                        onClick={() => toggleSchedMutation.mutate(s)}
                        className={`rounded border px-2 py-0.5 text-[10px] font-medium leading-none transition-colors ${
                          s.enabled
                            ? "border-[rgba(34,197,94,0.25)] bg-[rgba(34,197,94,0.08)] text-[var(--status-healthy-text)] hover:bg-[rgba(34,197,94,0.14)]"
                            : "border-hairline bg-canvas text-ink-muted hover:text-ink-secondary"
                        }`}
                      >
                        {s.enabled ? "Enabled" : "Paused"}
                      </button>
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {s.layer}
                      {s.app_id ? ` / ${s.app_id}` : ""}
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {s.schedule_kind === "interval_hours"
                        ? `every ${s.interval_hours}h`
                        : s.schedule_kind === "daily_utc"
                          ? `daily ${s.time_utc}`
                          : `${DAY_NAMES[s.day_of_week ?? 0]} ${s.time_utc}`}
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {s.keep_last}/{s.keep_daily}/{s.keep_weekly}/{s.keep_monthly}
                      {s.auto_prune && (
                        <span className="ml-1.5 rounded border border-[rgba(234,179,8,0.28)] bg-[rgba(234,179,8,0.08)] px-1 py-0.5 text-[10px] text-[var(--status-warning-text)]">
                          auto-prune
                        </span>
                      )}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {s.next_run_at ? new Date(s.next_run_at).toLocaleString() : "—"}
                    </td>
                    <td className="ui-td">
                      {s.last_status ? <StateBadge value={s.last_status} /> : "—"}
                    </td>
                    <td className="ui-td whitespace-nowrap text-right">
                      <div className="inline-flex items-center gap-3 text-[11px]">
                        <button
                          type="button"
                          onClick={() => openEditSchedule(s)}
                          className="font-medium text-[var(--status-info-text)] transition-colors hover:text-ink"
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          onClick={() => setDeleteSchedTarget(s)}
                          className="font-medium text-[var(--status-critical-text)] transition-colors hover:text-ink"
                        >
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Init Repo Modal */}
      <Modal
        open={initModalOpen}
        title="Initialize Restic Repository"
        subtitle="Creates the encrypted local repository using the configured 0600 password file."
        onClose={() => setInitModalOpen(false)}
      >
        <div className="space-y-4 text-xs text-ink-secondary">
          <p className="leading-relaxed">
            Ensure your Restic password file is backed up in offline key escrow before
            initializing. Losing this password permanently renders all backups unreadable.
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button
              type="button"
              onClick={() => setInitModalOpen(false)}
              className="ui-btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={initMutation.isPending}
              onClick={() => initMutation.mutate()}
              className="ui-btn-primary"
            >
              Confirm Initialize
            </button>
          </div>
        </div>
      </Modal>

      {/* Check Integrity Modal */}
      <Modal
        open={checkModalOpen}
        title="Check Repository Integrity"
        subtitle="Runs restic check asynchronously and stamps last_verified_at on success."
        onClose={() => setCheckModalOpen(false)}
      >
        <div className="space-y-4 text-xs">
          <label className="block">
            <span className="ui-label">Data Subset</span>
            <select
              value={checkSubset}
              onChange={(e) => setCheckSubset(e.target.value as "none" | "5%" | "10%" | "all")}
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
              onChange={(e) => setCheckReason(e.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </label>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button
              type="button"
              onClick={() => setCheckModalOpen(false)}
              className="ui-btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={checkMutation.isPending}
              onClick={() => checkMutation.mutate()}
              className="ui-btn-primary"
            >
              Start Check
            </button>
          </div>
        </div>
      </Modal>

      {/* Prune Modal */}
      <Modal
        open={pruneModalOpen}
        title="Retention / Prune Policy"
        subtitle="Runs restic forget. Dry-run is enabled by default."
        onClose={() => setPruneModalOpen(false)}
      >
        <div className="space-y-4 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="ui-label">keep_last</span>
              <input
                type="number"
                min={1}
                value={pruneKeepLast}
                onChange={(e) => setPruneKeepLast(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_daily</span>
              <input
                type="number"
                min={0}
                value={pruneKeepDaily}
                onChange={(e) => setPruneKeepDaily(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_weekly</span>
              <input
                type="number"
                min={0}
                value={pruneKeepWeekly}
                onChange={(e) => setPruneKeepWeekly(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label">keep_monthly</span>
              <input
                type="number"
                min={0}
                value={pruneKeepMonthly}
                onChange={(e) => setPruneKeepMonthly(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
          </div>
          <label className="block">
            <span className="ui-label">Tags (comma-separated, optional)</span>
            <input
              type="text"
              value={pruneTags}
              onChange={(e) => setPruneTags(e.target.value)}
              placeholder="layer2, app:akira"
              className="ui-input py-1.5 font-mono text-xs"
            />
          </label>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={pruneDryRun}
              onChange={(e) => {
                setPruneDryRun(e.target.checked);
                if (e.target.checked) setPruneConfirm(false);
              }}
            />
            Dry run only (safe preview)
          </label>
          {!pruneDryRun && (
            <div className="space-y-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-canvas p-3 text-ink-secondary">
              <div className="flex items-center gap-1.5 font-medium text-[var(--status-critical-text)]">
                <AlertTriangle className="h-3.5 w-3.5 text-[var(--status-critical)]" strokeWidth={1.75} />
                Destructive prune permanently removes unreferenced snapshots.
              </div>
              <label className="flex items-center gap-2 text-ink">
                <input
                  type="checkbox"
                  checked={pruneConfirm}
                  onChange={(e) => setPruneConfirm(e.target.checked)}
                />
                I confirm permanent snapshot pruning
              </label>
              <label className="block">
                <span className="ui-label">Reason (required)</span>
                <input
                  type="text"
                  value={pruneReason}
                  onChange={(e) => setPruneReason(e.target.value)}
                  className="ui-input py-1.5 text-xs"
                />
              </label>
            </div>
          )}
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button
              type="button"
              onClick={() => setPruneModalOpen(false)}
              className="ui-btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={
                pruneMutation.isPending ||
                (!pruneDryRun && (!pruneConfirm || !pruneReason.trim()))
              }
              onClick={() => pruneMutation.mutate()}
              className={
                pruneDryRun
                  ? "ui-btn-primary"
                  : "inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:opacity-40"
              }
            >
              {pruneDryRun ? "Run Dry-Run" : "Prune Snapshots"}
            </button>
          </div>
        </div>
      </Modal>

      {/* Restore Modal */}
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
        onClose={() => setRestoreTarget(null)}
      >
        {restoreTarget && (
          <div className="space-y-4 text-xs">
            {restoreMode === "stage" && (
              <div className="rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-canvas p-3 text-ink-secondary">
                Staging extracts to disk for offline cutover. Once complete, stop hub-api and run{" "}
                <code className="font-mono text-[11px] text-[var(--status-warning-text)]">
                  python -m hub.cli backup restore-control-plane
                </code>
                .
              </div>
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
                    onChange={(e) => setConfirmBackupId(e.target.value)}
                    className="ui-input mt-1 py-1.5 font-mono text-xs"
                  />
                </label>
                <label className="block">
                  <span className="text-ink">Type exact App ID ({restoreTarget.app_id})</span>
                  <input
                    type="text"
                    aria-label="Confirm app ID"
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
                  I confirm overwriting current volume contents
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={stopAppFirst}
                    onChange={(e) => setStopAppFirst(e.target.checked)}
                  />
                  Stop application automatically before restoring
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={skipSafetyBackup}
                    onChange={(e) => setSkipSafetyBackup(e.target.checked)}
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

      {/* Schedule Create/Edit Modal */}
      <Modal
        open={schedModalOpen}
        title={editingSched ? "Edit Backup Schedule" : "Create Backup Schedule"}
        onClose={() => setSchedModalOpen(false)}
      >
        <div className="space-y-3.5 text-xs">
          <label className="block">
            <span className="ui-label">Schedule Name</span>
            <input
              type="text"
              aria-label="Schedule name"
              value={schedName}
              onChange={(e) => setSchedName(e.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </label>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={schedEnabled}
              onChange={(e) => setSchedEnabled(e.target.checked)}
            />
            Enabled
          </label>
          {!editingSched && (
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <span className="ui-label">Layer</span>
                <select
                  aria-label="Schedule layer"
                  value={schedLayer}
                  onChange={(e) => setSchedLayer(e.target.value as "layer1" | "layer2" | "full")}
                  className="ui-input py-1.5 text-xs"
                >
                  <option value="layer1">layer1</option>
                  <option value="layer2">layer2</option>
                  <option value="full">full</option>
                </select>
              </label>
              {schedLayer !== "layer1" && (
                <label className="block">
                  <span className="ui-label">App ID (optional for full)</span>
                  <input
                    type="text"
                    value={schedAppId}
                    onChange={(e) => setSchedAppId(e.target.value)}
                    className="ui-input py-1.5 font-mono text-xs"
                  />
                </label>
              )}
            </div>
          )}
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="ui-label">Schedule Kind</span>
              <select
                aria-label="Schedule kind"
                value={schedKind}
                onChange={(e) =>
                  setSchedKind(e.target.value as "interval_hours" | "daily_utc" | "weekly_utc")
                }
                className="ui-input py-1.5 text-xs"
              >
                <option value="interval_hours">interval_hours</option>
                <option value="daily_utc">daily_utc</option>
                <option value="weekly_utc">weekly_utc</option>
              </select>
            </label>
            {schedKind === "interval_hours" ? (
              <label className="block">
                <span className="ui-label">Interval (hours)</span>
                <input
                  type="number"
                  min={1}
                  max={720}
                  value={schedIntervalHours}
                  onChange={(e) => setSchedIntervalHours(Number(e.target.value))}
                  className="ui-input py-1.5 font-mono text-xs tabular-nums"
                />
              </label>
            ) : (
              <label className="block">
                <span className="ui-label">Time (UTC HH:MM)</span>
                <input
                  type="text"
                  value={schedTimeUtc}
                  onChange={(e) => setSchedTimeUtc(e.target.value)}
                  className="ui-input py-1.5 font-mono text-xs tabular-nums"
                />
              </label>
            )}
          </div>
          {schedKind === "weekly_utc" && (
            <label className="block">
              <span className="ui-label">Day of Week (0=Mon..6=Sun)</span>
              <select
                aria-label="Day of week"
                value={schedDayOfWeek}
                onChange={(e) => setSchedDayOfWeek(Number(e.target.value))}
                className="ui-input py-1.5 text-xs"
              >
                {DAY_NAMES.map((name, idx) => (
                  <option key={name} value={idx}>
                    {idx} — {name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="grid grid-cols-4 gap-2">
            <label className="block">
              <span className="ui-label text-[11px]">keep_last</span>
              <input
                type="number"
                min={1}
                value={schedKeepLast}
                onChange={(e) => setSchedKeepLast(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">daily</span>
              <input
                type="number"
                min={0}
                value={schedKeepDaily}
                onChange={(e) => setSchedKeepDaily(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">weekly</span>
              <input
                type="number"
                min={0}
                value={schedKeepWeekly}
                onChange={(e) => setSchedKeepWeekly(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">monthly</span>
              <input
                type="number"
                min={0}
                value={schedKeepMonthly}
                onChange={(e) => setSchedKeepMonthly(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
          </div>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={schedAutoPrune}
              onChange={(e) => setSchedAutoPrune(e.target.checked)}
            />
            Auto-prune after successful scheduled run
          </label>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button
              type="button"
              onClick={() => setSchedModalOpen(false)}
              className="ui-btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={saveSchedMutation.isPending || !schedName.trim()}
              onClick={() => saveSchedMutation.mutate()}
              className="ui-btn-primary"
            >
              Save Schedule
            </button>
          </div>
        </div>
      </Modal>

      {/* Delete Schedule Confirm Modal */}
      <Modal
        open={deleteSchedTarget !== null}
        title="Delete Backup Schedule"
        onClose={() => setDeleteSchedTarget(null)}
      >
        {deleteSchedTarget && (
          <div className="space-y-4 text-xs text-ink-secondary">
            <p>
              Delete schedule <strong className="font-medium text-ink">{deleteSchedTarget.name}</strong>?
              Historical backup records will remain intact.
            </p>
            <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
              <button
                type="button"
                onClick={() => setDeleteSchedTarget(null)}
                className="ui-btn-secondary"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleteSchedMutation.isPending}
                onClick={() => deleteSchedMutation.mutate(deleteSchedTarget.id)}
                className="inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:opacity-50"
              >
                Delete
              </button>
            </div>
          </div>
        )}
      </Modal>

      {/* Initialize Offsite S3 Repo Modal */}
      <Modal
        open={offsiteInitModalOpen}
        title="Initialize Offsite S3 Repository"
        onClose={() => setOffsiteInitModalOpen(false)}
      >
        <div className="space-y-4 text-xs text-ink-secondary">
          <p className="leading-relaxed">
            Initialize the configured S3 offsite Restic repository using chunker parameters copied
            from the local primary repository (
            <code className="font-mono text-ink">--copy-chunker-params</code>)?
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button
              type="button"
              onClick={() => setOffsiteInitModalOpen(false)}
              className="ui-btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={offsiteInitMutation.isPending}
              onClick={() => offsiteInitMutation.mutate()}
              className="ui-btn-primary"
            >
              Confirm Initialize
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
