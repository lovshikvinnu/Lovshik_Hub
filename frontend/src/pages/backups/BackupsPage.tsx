import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { backupsApi } from "../../api/endpoints";
import type {
  BackupRepoStatusResponse,
  BackupResponse,
  BackupScheduleResponse,
  RestoreJobResponse,
} from "../../api/types";
import { Banner } from "../../components/Banner";
import { PageHeader } from "../../components/PageHeader";
import { ProblemAlert } from "../../components/ProblemAlert";
import { SkeletonBar } from "../../components/Skeleton";
import { BackupHistorySection, type BackupFilterState } from "./BackupHistorySection";
import { BackupOpsModals } from "./BackupOpsModals";
import { RepoHealthBand, type OffsiteDerivedState } from "./RepoHealthBand";
import { RestoreJobsSection } from "./RestoreJobsSection";
import { ScheduleModals } from "./ScheduleModals";
import { SchedulesSection } from "./SchedulesSection";

function deriveLocalDisabledReason(st: BackupRepoStatusResponse | undefined): string | null {
  if (!st) return "Loading repository status.";
  if (!st.agent_reachable) return "Disabled while execution agent is unreachable.";
  if (!st.restic_available) return "Disabled because the Restic binary is not installed.";
  if (!st.password_custody_ok) return "Disabled until local password file custody (0600) is fixed.";
  if (!st.repo_initialized) return "Disabled until the local repository is initialized.";
  if (st.repo_busy) return "Disabled while another repository operation is running.";
  return null;
}

function deriveOffsiteState(st: BackupRepoStatusResponse | undefined): OffsiteDerivedState {
  const o = st?.offsite;
  const enabled = Boolean(o?.enabled ?? st?.offsite_enabled);
  const custodyOk = Boolean(o?.credentials_custody_ok ?? st?.offsite_credentials_custody_ok);
  const custodyError = o?.credentials_custody_error ?? st?.offsite_credentials_custody_error ?? null;
  const initialized = Boolean(o?.repo_initialized ?? st?.offsite_repo_initialized);
  const endpointHost = o?.endpoint_host ?? st?.offsite_endpoint_host ?? null;
  const syncRunning = Boolean(o?.sync_running ?? st?.offsite_sync_running);
  const lastSyncAt = o?.last_sync_at ?? st?.last_offsite_sync_at ?? null;
  const lastSyncOk = o?.last_sync_ok ?? st?.last_offsite_sync_ok ?? null;
  const lastCopied = o?.last_copied_count ?? st?.last_offsite_copied_count ?? null;
  const lastSkipped = o?.last_skipped_count ?? st?.last_offsite_skipped_count ?? null;

  const canInit =
    Boolean(st?.agent_reachable) &&
    Boolean(st?.restic_available) &&
    Boolean(st?.repo_initialized) &&
    enabled &&
    custodyOk &&
    !initialized;

  let disabledReason: string | null = null;
  if (!st?.agent_reachable) disabledReason = "Disabled while execution agent is unreachable.";
  else if (!st?.restic_available) disabledReason = "Disabled because the Restic binary is unavailable.";
  else if (!enabled) disabledReason = "Disabled because S3 offsite replication is not configured.";
  else if (!custodyOk) disabledReason = "Disabled until S3 credentials custody (0600) is fixed.";
  else if (!initialized) disabledReason = "Disabled until the S3 offsite repository is initialized.";
  else if (st?.repo_busy || syncRunning) disabledReason = "Disabled while a repository or sync operation is running.";

  return {
    enabled,
    custodyOk,
    custodyError,
    initialized,
    endpointHost,
    syncRunning,
    lastSyncAt,
    lastSyncOk,
    lastCopied,
    lastSkipped,
    canInit,
    actionsDisabled: disabledReason !== null,
    disabledReason,
  };
}

export function BackupsPage() {
  const queryClient = useQueryClient();

  const [filters, setFilters] = useState<BackupFilterState>({
    layer: "",
    appId: "",
    status: "",
    trigger: "",
    backend: "",
  });
  const [extraBackups, setExtraBackups] = useState<BackupResponse[]>([]);
  const [backupsCursor, setBackupsCursor] = useState<string | null>(null);
  const [loadingMoreBackups, setLoadingMoreBackups] = useState(false);

  const [extraRestores, setExtraRestores] = useState<RestoreJobResponse[]>([]);
  const [restoresCursor, setRestoresCursor] = useState<string | null>(null);
  const [loadingMoreRestores, setLoadingMoreRestores] = useState(false);

  // Ops modals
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

  // Schedule modals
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
      if (d && (d.repo_busy || d.check_running || d.prune_running || d.offsite_sync_running || d.offsite?.sync_running || d.offsite?.check_running || d.offsite?.prune_running)) {
        return 3_000;
      }
      return 10_000;
    },
  });

  const backupsQuery = useQuery({
    queryKey: ["backups-list", filters.layer, filters.appId, filters.status, filters.trigger, filters.backend],
    queryFn: () =>
      backupsApi.listBackups({
        layer: filters.layer || undefined,
        app_id: filters.appId.trim() || undefined,
        status: filters.status || undefined,
        trigger_type: filters.trigger || undefined,
        repo_backend: filters.backend || undefined,
        limit: 20,
      }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) =>
      (q.state.data?.items ?? []).some((b) => b.status === "queued" || b.status === "running") ? 3_000 : false,
  });

  useEffect(() => {
    setExtraBackups([]);
    setBackupsCursor(null);
  }, [filters.layer, filters.appId, filters.status, filters.trigger, filters.backend]);

  const restoresQuery = useQuery({
    queryKey: ["backups-restores"],
    queryFn: () => backupsApi.listRestores({ limit: 20 }),
    refetchIntervalInBackground: false,
    refetchInterval: (q) =>
      (q.state.data?.items ?? []).some((r) => r.status === "queued" || r.status === "running") ? 3_000 : false,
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
    onSuccess: () => { setInitModalOpen(false); setActionError(null); setNotice("Restic repository initialized."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const offsiteInitMutation = useMutation({
    mutationFn: () => backupsApi.initOffsiteRepo({ confirm_init: true }),
    onSuccess: () => { setOffsiteInitModalOpen(false); setActionError(null); setNotice("S3 offsite repository initialized."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const offsiteSyncMutation = useMutation({
    mutationFn: () => backupsApi.syncOffsiteBackups({}),
    onSuccess: () => { setActionError(null); setNotice("Offsite S3 sync scheduled."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const offsiteCheckMutation = useMutation({
    mutationFn: () => backupsApi.checkOffsiteRepo({ read_data_subset: "none" }),
    onSuccess: () => { setActionError(null); setNotice("Offsite S3 integrity check scheduled."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const triggerMutation = useMutation({
    mutationFn: (layer: "layer1" | "full") => backupsApi.triggerBackup({ layer }),
    onSuccess: (res, layer) => { setActionError(null); setNotice(`Queued ${layer} backup (${res.backups.length} job${res.backups.length === 1 ? "" : "s"}).`); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const checkMutation = useMutation({
    mutationFn: () => backupsApi.checkRepo({ read_data_subset: checkSubset, reason: checkReason.trim() || undefined }),
    onSuccess: () => { setCheckModalOpen(false); setCheckReason(""); setActionError(null); setNotice(`Repository integrity check (${checkSubset}) scheduled.`); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const pruneMutation = useMutation({
    mutationFn: () =>
      backupsApi.pruneBackups({
        keep_last: pruneKeepLast, keep_daily: pruneKeepDaily, keep_weekly: pruneKeepWeekly, keep_monthly: pruneKeepMonthly,
        dry_run: pruneDryRun, confirm_prune: pruneDryRun ? false : pruneConfirm,
        tags: pruneTags.split(",").map((t) => t.trim()).filter(Boolean),
        reason: pruneReason.trim() || undefined,
      }),
    onSuccess: () => { setPruneModalOpen(false); setPruneDryRun(true); setPruneConfirm(false); setPruneReason(""); setActionError(null); setNotice(pruneDryRun ? "Retention dry-run scheduled." : "Destructive retention prune scheduled."); invalidateAll(); },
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
    onSuccess: (job) => { setRestoreTarget(null); setRestoreReason(""); setConfirmBackupId(""); setConfirmAppId(""); setConfirmOverwrite(false); setStopAppFirst(false); setSkipSafetyBackup(false); setActionError(null); setNotice(`Restore job ${job.id.slice(0, 8)} (${job.mode}) queued.`); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const saveSchedMutation = useMutation({
    mutationFn: () => {
      const common = {
        name: schedName.trim(), enabled: schedEnabled, schedule_kind: schedKind,
        interval_hours: schedKind === "interval_hours" ? schedIntervalHours : null,
        time_utc: schedKind !== "interval_hours" ? schedTimeUtc : null,
        day_of_week: schedKind === "weekly_utc" ? schedDayOfWeek : null,
        keep_last: schedKeepLast, keep_daily: schedKeepDaily, keep_weekly: schedKeepWeekly, keep_monthly: schedKeepMonthly, auto_prune: schedAutoPrune,
      };
      return editingSched ? backupsApi.updateSchedule(editingSched.id, common) : backupsApi.createSchedule({ ...common, layer: schedLayer, app_id: schedLayer === "layer1" ? null : schedAppId.trim() || null });
    },
    onSuccess: () => { setSchedModalOpen(false); setEditingSched(null); setActionError(null); setNotice(editingSched ? "Schedule updated." : "Schedule created."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });
  const toggleSchedMutation = useMutation({
    mutationFn: (s: BackupScheduleResponse) => backupsApi.updateSchedule(s.id, { enabled: !s.enabled }),
    onSuccess: () => invalidateAll(),
    onError: (err) => setActionError(err),
  });
  const deleteSchedMutation = useMutation({
    mutationFn: (id: string) => backupsApi.deleteSchedule(id),
    onSuccess: () => { setDeleteSchedTarget(null); setNotice("Schedule deleted."); invalidateAll(); },
    onError: (err) => setActionError(err),
  });

  function openPruneModal() {
    setActionError(null);
    setPruneDryRun(true);
    setPruneConfirm(false);
    setPruneReason("");
    setPruneModalOpen(true);
  }
  function openRestoreModal(bkp: BackupResponse, mode: "drill" | "stage" | "live") {
    setActionError(null); setRestoreTarget(bkp); setRestoreMode(mode); setRestoreReason(""); setConfirmBackupId(""); setConfirmAppId(""); setConfirmOverwrite(false); setStopAppFirst(false); setSkipSafetyBackup(false);
  }
  function openCreateSchedule() {
    setActionError(null); setEditingSched(null); setSchedName(""); setSchedEnabled(true); setSchedLayer("layer1"); setSchedAppId(""); setSchedKind("daily_utc"); setSchedIntervalHours(24); setSchedTimeUtc("03:00"); setSchedDayOfWeek(0); setSchedKeepLast(7); setSchedKeepDaily(7); setSchedKeepWeekly(4); setSchedKeepMonthly(6); setSchedAutoPrune(false); setSchedModalOpen(true);
  }
  function openEditSchedule(s: BackupScheduleResponse) {
    setActionError(null); setEditingSched(s); setSchedName(s.name); setSchedEnabled(s.enabled); setSchedLayer(s.layer as "layer1" | "layer2" | "full"); setSchedAppId(s.app_id ?? ""); setSchedKind(s.schedule_kind as "interval_hours" | "daily_utc" | "weekly_utc"); setSchedIntervalHours(s.interval_hours ?? 24); setSchedTimeUtc(s.time_utc ?? "03:00"); setSchedDayOfWeek(s.day_of_week ?? 0); setSchedKeepLast(s.keep_last); setSchedKeepDaily(s.keep_daily); setSchedKeepWeekly(s.keep_weekly); setSchedKeepMonthly(s.keep_monthly); setSchedAutoPrune(s.auto_prune); setSchedModalOpen(true);
  }

  async function loadMoreBackups() {
    const cursor = backupsCursor ?? backupsQuery.data?.pagination.next_cursor;
    if (!cursor) return;
    setLoadingMoreBackups(true);
    try {
      const page = await backupsApi.listBackups({ layer: filters.layer || undefined, app_id: filters.appId.trim() || undefined, status: filters.status || undefined, trigger_type: filters.trigger || undefined, repo_backend: filters.backend || undefined, cursor, limit: 20 });
      setExtraBackups((prev) => [...prev, ...page.items]);
      setBackupsCursor(page.pagination.next_cursor);
    } finally { setLoadingMoreBackups(false); }
  }
  async function loadMoreRestores() {
    const cursor = restoresCursor ?? restoresQuery.data?.pagination.next_cursor;
    if (!cursor) return;
    setLoadingMoreRestores(true);
    try {
      const page = await backupsApi.listRestores({ cursor, limit: 20 });
      setExtraRestores((prev) => [...prev, ...page.items]);
      setRestoresCursor(page.pagination.next_cursor);
    } finally { setLoadingMoreRestores(false); }
  }

  const st = statusQuery.data;
  const backups = [...(backupsQuery.data?.items ?? []), ...extraBackups];
  const hasMoreBackups = backupsCursor !== null ? Boolean(backupsCursor) : Boolean(backupsQuery.data?.pagination.has_more);
  const restores = [...(restoresQuery.data?.items ?? []), ...extraRestores];
  const hasMoreRestores = restoresCursor !== null ? Boolean(restoresCursor) : Boolean(restoresQuery.data?.pagination.has_more);
  const schedules = schedulesQuery.data?.items ?? [];

  const localDisabledReason = deriveLocalDisabledReason(st);
  const canInitLocal = Boolean(st && st.agent_reachable && st.restic_available && st.password_custody_ok && !st.repo_initialized);
  const offsite = deriveOffsiteState(st);
  const liveConfirmValid = restoreMode !== "live" || (restoreTarget !== null && confirmBackupId === restoreTarget.id && confirmAppId === (restoreTarget.app_id ?? "") && confirmOverwrite && restoreReason.trim().length > 0);

  const anyModalOpen =
    initModalOpen ||
    offsiteInitModalOpen ||
    checkModalOpen ||
    pruneModalOpen ||
    restoreTarget !== null ||
    schedModalOpen ||
    deleteSchedTarget !== null;

  return (
    <div className="space-y-5">
      <PageHeader
        title="Backups & Recovery"
        description="Restic local repository status, Layer 1 control-plane snapshots, Layer 2 volume backups, drills, and schedules."
        actions={
          <button type="button" onClick={() => invalidateAll()} className="ui-btn-secondary">
            <RefreshCw className={`h-3.5 w-3.5 ${statusQuery.isFetching ? "animate-spin" : ""}`} strokeWidth={1.75} aria-hidden="true" />
            Refresh
          </button>
        }
      />

      {!anyModalOpen && actionError != null && <ProblemAlert error={actionError} />}
      {statusQuery.error != null && <ProblemAlert error={statusQuery.error} />}
      {notice && <Banner tone="healthy" onDismiss={() => setNotice(null)}>{notice}</Banner>}

      {st && !st.agent_reachable && (
        <Banner tone="warning" title="Execution agent unreachable">
          Execution agent is unreachable. Repository status and backup actions are paused.
          Cached SQLite history remains visible below.
        </Banner>
      )}

      {statusQuery.isLoading ? (
        <SkeletonBar className="h-44 w-full" />
      ) : (
        st && (
          <RepoHealthBand
            status={st}
            localActionsDisabled={localDisabledReason !== null}
            localDisabledReason={localDisabledReason}
            canInitLocal={canInitLocal}
            triggerPending={triggerMutation.isPending}
            offsite={offsite}
            offsiteSyncPending={offsiteSyncMutation.isPending}
            offsiteCheckPending={offsiteCheckMutation.isPending}
            onInitLocal={() => { setActionError(null); setInitModalOpen(true); }}
            onTriggerLocal={(layer) => triggerMutation.mutate(layer)}
            onOpenCheck={() => { setActionError(null); setCheckModalOpen(true); }}
            onOpenPrune={openPruneModal}
            onInitOffsite={() => { setActionError(null); setOffsiteInitModalOpen(true); }}
            onSyncOffsite={() => offsiteSyncMutation.mutate()}
            onCheckOffsite={() => offsiteCheckMutation.mutate()}
          />
        )
      )}

      {backupsQuery.error != null && <ProblemAlert error={backupsQuery.error} />}
      <BackupHistorySection
        backups={backups}
        loading={backupsQuery.isLoading}
        filters={filters}
        onFiltersChange={setFilters}
        hasMore={hasMoreBackups}
        loadingMore={loadingMoreBackups}
        onLoadMore={() => void loadMoreBackups()}
        onOpenRestore={openRestoreModal}
      />

      {restoresQuery.error != null && <ProblemAlert error={restoresQuery.error} />}
      <RestoreJobsSection
        restores={restores}
        loading={restoresQuery.isLoading}
        hasMore={hasMoreRestores}
        loadingMore={loadingMoreRestores}
        onLoadMore={() => void loadMoreRestores()}
      />

      {schedulesQuery.error != null && <ProblemAlert error={schedulesQuery.error} />}
      <SchedulesSection
        schedules={schedules}
        loading={schedulesQuery.isLoading}
        onCreate={openCreateSchedule}
        onToggle={(s) => toggleSchedMutation.mutate(s)}
        onEdit={openEditSchedule}
        onDelete={(s) => { setActionError(null); setDeleteSchedTarget(s); }}
      />

      <BackupOpsModals
        error={actionError}
        initModalOpen={initModalOpen} onCloseInit={() => setInitModalOpen(false)} onConfirmInit={() => initMutation.mutate()} initPending={initMutation.isPending}
        offsiteInitModalOpen={offsiteInitModalOpen} onCloseOffsiteInit={() => setOffsiteInitModalOpen(false)} onConfirmOffsiteInit={() => offsiteInitMutation.mutate()} offsiteInitPending={offsiteInitMutation.isPending}
        checkModalOpen={checkModalOpen} onCloseCheck={() => setCheckModalOpen(false)} checkSubset={checkSubset} onCheckSubsetChange={setCheckSubset} checkReason={checkReason} onCheckReasonChange={setCheckReason} onConfirmCheck={() => checkMutation.mutate()} checkPending={checkMutation.isPending}
        pruneModalOpen={pruneModalOpen} onClosePrune={() => { setPruneModalOpen(false); setPruneDryRun(true); setPruneConfirm(false); }} pruneKeepLast={pruneKeepLast} onPruneKeepLastChange={setPruneKeepLast} pruneKeepDaily={pruneKeepDaily} onPruneKeepDailyChange={setPruneKeepDaily} pruneKeepWeekly={pruneKeepWeekly} onPruneKeepWeeklyChange={setPruneKeepWeekly} pruneKeepMonthly={pruneKeepMonthly} onPruneKeepMonthlyChange={setPruneKeepMonthly} pruneTags={pruneTags} onPruneTagsChange={setPruneTags} pruneDryRun={pruneDryRun} onPruneDryRunChange={setPruneDryRun} pruneConfirm={pruneConfirm} onPruneConfirmChange={setPruneConfirm} pruneReason={pruneReason} onPruneReasonChange={setPruneReason} onConfirmPrune={() => pruneMutation.mutate()} prunePending={pruneMutation.isPending}
        restoreTarget={restoreTarget} onCloseRestore={() => setRestoreTarget(null)} restoreMode={restoreMode} confirmBackupId={confirmBackupId} onConfirmBackupIdChange={setConfirmBackupId} confirmAppId={confirmAppId} onConfirmAppIdChange={setConfirmAppId} confirmOverwrite={confirmOverwrite} onConfirmOverwriteChange={setConfirmOverwrite} stopAppFirst={stopAppFirst} onStopAppFirstChange={setStopAppFirst} skipSafetyBackup={skipSafetyBackup} onSkipSafetyBackupChange={setSkipSafetyBackup} restoreReason={restoreReason} onRestoreReasonChange={setRestoreReason} liveConfirmValid={liveConfirmValid} onConfirmRestore={() => restoreMutation.mutate()} restorePending={restoreMutation.isPending}
      />

      <ScheduleModals
        error={actionError}
        schedModalOpen={schedModalOpen} onCloseSched={() => setSchedModalOpen(false)} editingSched={editingSched} schedName={schedName} onSchedNameChange={setSchedName} schedEnabled={schedEnabled} onSchedEnabledChange={setSchedEnabled} schedLayer={schedLayer} onSchedLayerChange={setSchedLayer} schedAppId={schedAppId} onSchedAppIdChange={setSchedAppId} schedKind={schedKind} onSchedKindChange={setSchedKind} schedIntervalHours={schedIntervalHours} onSchedIntervalHoursChange={setSchedIntervalHours} schedTimeUtc={schedTimeUtc} onSchedTimeUtcChange={setSchedTimeUtc} schedDayOfWeek={schedDayOfWeek} onSchedDayOfWeekChange={setSchedDayOfWeek} schedKeepLast={schedKeepLast} onSchedKeepLastChange={setSchedKeepLast} schedKeepDaily={schedKeepDaily} onSchedKeepDailyChange={setSchedKeepDaily} schedKeepWeekly={schedKeepWeekly} onSchedKeepWeeklyChange={setSchedKeepWeekly} schedKeepMonthly={schedKeepMonthly} onSchedKeepMonthlyChange={setSchedKeepMonthly} schedAutoPrune={schedAutoPrune} onSchedAutoPruneChange={setSchedAutoPrune} onSaveSched={() => saveSchedMutation.mutate()} savePending={saveSchedMutation.isPending}
        deleteSchedTarget={deleteSchedTarget} onCloseDelete={() => setDeleteSchedTarget(null)} onConfirmDelete={(id) => deleteSchedMutation.mutate(id)} deletePending={deleteSchedMutation.isPending}
      />
    </div>
  );
}
