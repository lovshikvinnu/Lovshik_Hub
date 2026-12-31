// Frontend unit tests for M5 BackupsPage, App Detail BackupsTab, SystemStatusPage, and HostTelemetryBar.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { backupsApi, observabilityApi } from "../api/endpoints";
import type {
  AppBackupHooksResponse,
  AppDetail,
  BackupRepoStatusResponse,
  BackupResponse,
  BackupScheduleResponse,
  RestoreJobResponse,
  SystemStatusResponse,
} from "../api/types";
import { HostTelemetryBar } from "../components/HostTelemetryBar";
import { BackupsTab } from "../pages/app-detail/BackupsTab";
import { BackupsPage } from "../pages/BackupsPage";
import { SystemStatusPage } from "../pages/SystemStatusPage";

vi.mock("../api/endpoints", async () => {
  const actual = await vi.importActual<typeof import("../api/endpoints")>("../api/endpoints");
  return {
    ...actual,
    backupsApi: {
      getStatus: vi.fn(),
      initRepo: vi.fn(),
      triggerBackup: vi.fn(),
      listBackups: vi.fn(),
      getBackup: vi.fn(),
      checkRepo: vi.fn(),
      pruneBackups: vi.fn(),
      initOffsiteRepo: vi.fn(),
      syncOffsiteBackups: vi.fn(),
      checkOffsiteRepo: vi.fn(),
      pruneOffsiteBackups: vi.fn(),
      restoreBackup: vi.fn(),
      listRestores: vi.fn(),
      getRestore: vi.fn(),
      listSchedules: vi.fn(),
      createSchedule: vi.fn(),
      updateSchedule: vi.fn(),
      deleteSchedule: vi.fn(),
      getAppBackupHooks: vi.fn(),
      approveAppBackupHook: vi.fn(),
      revokeAppBackupHook: vi.fn(),
    },
    observabilityApi: {
      getSystemStatus: vi.fn(),
      getAppMetrics: vi.fn(),
      getAppLogs: vi.fn(),
      buildLogsStreamUrl: vi.fn(),
    },
  };
});

function renderWithClient(ui: React.ReactElement, initialEntry = "/backups") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Routes>
          <Route path="/backups" element={ui} />
          <Route path="/system" element={ui} />
          <Route path="/apps/:appId" element={ui} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const BASE_STATUS: BackupRepoStatusResponse = {
  agent_reachable: true,
  backend: "local",
  restic_available: true,
  restic_version: "0.16.4",
  password_custody_ok: true,
  password_custody_error: null,
  repo_initialized: true,
  repo_busy: false,
  free_bytes_ok: true,
  free_bytes: 20 * 1024 * 1024 * 1024,
  scheduler_enabled: false,
  check_running: false,
  prune_running: false,
  last_check_at: "2026-12-28T10:00:00Z",
  last_check_ok: true,
  last_check_subset: "5%",
  last_check_errors_found: false,
  last_check_summary: "no errors were found",
  last_prune_at: "2026-12-28T11:00:00Z",
  last_prune_dry_run: true,
  last_prune_ok: true,
  last_prune_kept_count: 5,
  last_prune_removed_count: 1,
  last_prune_summary: "dry-run ok",
  last_succeeded_at: "2026-12-28T12:00:00Z",
  last_layer1_succeeded_at: "2026-12-28T12:00:00Z",
  last_layer2_succeeded_at: "2026-12-28T11:30:00Z",
  last_failed_at: null,
  last_verified_at: "2026-12-28T10:00:00Z",
  total_succeeded: 4,
  failed_24h: 0,
};

const L1_BACKUP: BackupResponse = {
  id: "bkp-layer1-1111",
  group_id: null,
  layer: "layer1",
  trigger_type: "manual",
  schedule_id: null,
  app_id: null,
  restic_snapshot_id: "abcdef1234567890",
  repo_backend: "local",
  tags: ["layer1"],
  included_targets: ["staged/hub.db"],
  hook_approval_id: null,
  hook_executed: false,
  hook_exit_code: null,
  hook_duration_ms: null,
  status: "succeeded",
  size_bytes: 2048,
  files_count: 3,
  duration_ms: 40,
  error_code: null,
  error_summary: null,
  reason: null,
  created_by_user_id: "u1",
  created_at: "2026-12-28T12:00:00Z",
  started_at: "2026-12-28T12:00:00Z",
  completed_at: "2026-12-28T12:00:01Z",
  last_verified_at: "2026-12-28T12:05:00Z",
  restore_verified_at: "2026-12-28T12:10:00Z",
  pruned_at: null,
};

const L2_BACKUP: BackupResponse = {
  ...L1_BACKUP,
  id: "bkp-layer2-2222",
  layer: "layer2",
  app_id: "akira",
  restic_snapshot_id: "9988776655443322",
  included_targets: ["volume:akira_data"],
  last_verified_at: null,
  restore_verified_at: null,
};

const STAGE_RESTORE: RestoreJobResponse = {
  id: "rst-stage-1",
  backup_id: L1_BACKUP.id,
  mode: "stage",
  target_layer: "layer1",
  app_id: null,
  target_volumes: [],
  safety_backup_id: null,
  status: "succeeded",
  verification: { integrity_check: "ok", manifest_valid: true, enc_yaml_count: 1 },
  duration_ms: 120,
  error_code: null,
  error_summary: null,
  reason: "cutover test",
  requested_by_user_id: "u1",
  created_at: "2026-12-28T12:15:00Z",
  started_at: "2026-12-28T12:15:00Z",
  completed_at: "2026-12-28T12:15:01Z",
};

const SAMPLE_SCHED: BackupScheduleResponse = {
  id: "sched-1",
  name: "nightly-l1",
  enabled: true,
  layer: "layer1",
  app_id: null,
  schedule_kind: "daily_utc",
  interval_hours: null,
  time_utc: "03:00",
  day_of_week: null,
  keep_last: 7,
  keep_daily: 7,
  keep_weekly: 4,
  keep_monthly: 6,
  auto_prune: false,
  last_run_at: null,
  next_run_at: "2026-12-29T03:00:00Z",
  last_backup_id: null,
  last_status: null,
  created_by_user_id: "u1",
  created_at: "2026-12-28T09:00:00Z",
  updated_at: "2026-12-28T09:00:00Z",
};

const SAMPLE_APP: AppDetail = {
  app_id: "akira",
  name: "Akira",
  description: null,
  source_type: "git",
  source_url: "https://github.com/example/akira.git",
  source_ref: "main",
  manifest_version: "1.0",
  subdomain: "akira",
  routing_enabled: false,
  desired_state: "stopped",
  actual_state: "running_healthy",
  created_at: "2026-12-28T09:00:00Z",
  updated_at: "2026-12-28T09:00:00Z",
};

describe("M5 Backups UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(backupsApi.getStatus).mockResolvedValue(BASE_STATUS);
    vi.mocked(backupsApi.listBackups).mockResolvedValue({
      items: [L1_BACKUP, L2_BACKUP],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    });
    vi.mocked(backupsApi.listRestores).mockResolvedValue({
      items: [STAGE_RESTORE],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    });
    vi.mocked(backupsApi.listSchedules).mockResolvedValue({
      items: [SAMPLE_SCHED],
      pagination: { limit: 50, next_cursor: null, has_more: false },
    });
  });

  it("renders degraded banner when agent unreachable while showing cached history", async () => {
    vi.mocked(backupsApi.getStatus).mockResolvedValue({ ...BASE_STATUS, agent_reachable: false });
    renderWithClient(<BackupsPage />);
    await screen.findByText(/Execution agent unreachable/i);
    expect(screen.getByText(/abcdef123456/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Backup Layer 1/ })).toBeDisabled();
    expect(screen.getAllByText(/Disabled while execution agent is unreachable/i).length).toBeGreaterThanOrEqual(1);
  });

  it("displays low disk warning and copy button on staged restore CLI command", async () => {
    vi.mocked(backupsApi.getStatus).mockResolvedValue({
      ...BASE_STATUS,
      free_bytes_ok: false,
      free_bytes: 512 * 1024 * 1024,
    });
    renderWithClient(<BackupsPage />);
    expect(await screen.findByText(/512\.0 MiB \(low\)/i)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Copy offline restore CLI command/i }),
    ).toBeInTheDocument();
  });

  it("resets prune dry_run back to true on cancel/reopen and displays mutation errors inside modal", async () => {
    vi.mocked(backupsApi.restoreBackup).mockRejectedValueOnce(new Error("Restore conflict"));
    renderWithClient(<BackupsPage />);

    // Uncheck dry-run, cancel, reopen -> dry-run MUST be checked again.
    fireEvent.click(await screen.findByRole("button", { name: "Retention / Prune" }));
    const dryRun1 = await screen.findByLabelText(/Dry run only/i);
    expect(dryRun1).toBeChecked();
    fireEvent.click(dryRun1);
    expect(dryRun1).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    fireEvent.click(screen.getByRole("button", { name: "Retention / Prune" }));
    const dryRun2 = await screen.findByLabelText(/Dry run only/i);
    expect(dryRun2).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // Mutation failure inside restore modal renders ProblemAlert inside dialog (not hidden behind scrim).
    fireEvent.click(screen.getAllByRole("button", { name: "Drill" })[0]);
    fireEvent.change(await screen.findByLabelText("Restore reason"), {
      target: { value: "drill check" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start Drill" }));
    const dialog = await screen.findByRole("dialog");
    expect(await screen.findByText("Restore conflict")).toBeInTheDocument();
    expect(dialog).toContainElement(screen.getByText("Restore conflict"));
  });

  it("supports init modal, layer1/full triggers, check subset, prune dry_run/confirm, and never offers layer1 live restore", async () => {
    vi.mocked(backupsApi.getStatus).mockResolvedValue({ ...BASE_STATUS, repo_initialized: false });
    vi.mocked(backupsApi.initRepo).mockResolvedValue({
      backend: "local",
      initialized: true,
      already_initialized: false,
      restic_version: "0.16.4",
    });
    const { unmount } = renderWithClient(<BackupsPage />);
    const initBtn = await screen.findByRole("button", { name: "Initialize Repository" });
    fireEvent.click(initBtn);
    fireEvent.click(await screen.findByRole("button", { name: "Confirm Initialize" }));
    await waitFor(() => expect(backupsApi.initRepo).toHaveBeenCalledWith({ confirm_init: true }));
    unmount();

    // Initialized repo interactions
    vi.mocked(backupsApi.getStatus).mockResolvedValue(BASE_STATUS);
    vi.mocked(backupsApi.triggerBackup).mockResolvedValue({ group_id: null, backups: [L1_BACKUP] });
    vi.mocked(backupsApi.checkRepo).mockResolvedValue({ accepted: true, operation: "check", request_id: "r1" });
    vi.mocked(backupsApi.pruneBackups).mockResolvedValue({ accepted: true, operation: "prune", request_id: "r2" });

    renderWithClient(<BackupsPage />);
    await screen.findByText("Repo Checked");
    expect(screen.getByText("Restore Verified")).toBeInTheDocument();
    expect(screen.getByText(/python -m hub\.cli backup restore-control-plane --stage-id stage-rst-stage-1/)).toBeInTheDocument();

    // Only ONE Live Restore button (for Layer 2 row; Layer 1 NEVER has Live Restore!)
    expect(screen.getAllByRole("button", { name: "Live Restore" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Stage" })).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Backup Layer 1" }));
    await waitFor(() => expect(backupsApi.triggerBackup).toHaveBeenCalledWith({ layer: "layer1" }));

    fireEvent.click(screen.getByRole("button", { name: "Check Integrity" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start Check" }));
    await waitFor(() => expect(backupsApi.checkRepo).toHaveBeenCalled());

    fireEvent.click(screen.getByRole("button", { name: "Retention / Prune" }));
    const dryRunToggle = await screen.findByLabelText(/Dry run only/i);
    expect(dryRunToggle).toBeChecked();
    fireEvent.click(dryRunToggle);
    const pruneBtn = screen.getByRole("button", { name: "Prune Snapshots" });
    expect(pruneBtn).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/I confirm permanent snapshot pruning/i));
    fireEvent.change(screen.getByLabelText(/Reason \(required\)/i), { target: { value: "cleanup" } });
    expect(pruneBtn).not.toBeDisabled();
    fireEvent.click(pruneBtn);
    await waitFor(() =>
      expect(backupsApi.pruneBackups).toHaveBeenCalledWith(
        expect.objectContaining({ dry_run: false, confirm_prune: true, reason: "cleanup" }),
      ),
    );
  });

  it("enforces typed confirmation for Layer 2 live restore and supports schedule CRUD", async () => {
    vi.mocked(backupsApi.restoreBackup).mockResolvedValue({ ...STAGE_RESTORE, id: "rst-live-1", mode: "live", target_layer: "layer2" });
    vi.mocked(backupsApi.createSchedule).mockResolvedValue(SAMPLE_SCHED);
    vi.mocked(backupsApi.deleteSchedule).mockResolvedValue(undefined);

    renderWithClient(<BackupsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Live Restore" }));
    const execBtn = await screen.findByRole("button", { name: "Execute Live Restore" });
    expect(execBtn).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Confirm backup ID"), { target: { value: L2_BACKUP.id } });
    fireEvent.change(screen.getByLabelText("Confirm app ID"), { target: { value: "akira" } });
    fireEvent.click(screen.getByLabelText(/I confirm overwriting current volume contents/i));
    fireEvent.change(screen.getByLabelText("Restore reason"), { target: { value: "rollback data" } });
    expect(execBtn).not.toBeDisabled();
    fireEvent.click(execBtn);
    await waitFor(() =>
      expect(backupsApi.restoreBackup).toHaveBeenCalledWith(
        L2_BACKUP.id,
        expect.objectContaining({
          mode: "live",
          confirm_backup_id: L2_BACKUP.id,
          confirm_app_id: "akira",
          confirm_overwrite: true,
        }),
      ),
    );

    // Create weekly_utc schedule
    fireEvent.click(screen.getByRole("button", { name: "New Schedule" }));
    fireEvent.change(screen.getByLabelText("Schedule name"), { target: { value: "weekly-hub" } });
    fireEvent.change(screen.getByLabelText("Schedule kind"), { target: { value: "weekly_utc" } });
    fireEvent.change(screen.getByLabelText("Day of week"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Schedule" }));
    await waitFor(() =>
      expect(backupsApi.createSchedule).toHaveBeenCalledWith(
        expect.objectContaining({ name: "weekly-hub", schedule_kind: "weekly_utc", day_of_week: 2 }),
      ),
    );

    // Delete schedule
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const confirmBtns = await screen.findAllByRole("button", { name: "Delete" });
    fireEvent.click(confirmBtns[confirmBtns.length - 1]);
    await waitFor(() => expect(backupsApi.deleteSchedule).toHaveBeenCalledWith("sched-1"));
  });

  it("renders BackupsTab hook drift, approve with exact SHA-256, and revoke", async () => {
    const sha = "a".repeat(64);
    const hooksData: AppBackupHooksResponse = {
      app_id: "akira",
      backup_volumes: [{ volume: "akira_data", mount_path: "/data" }],
      strategy: "hook_plus_volume",
      pre_backup_hook: {
        service: "web",
        executable: "redis-cli",
        args: ["SAVE"],
        timeout_s: 60,
        working_dir: null,
        hook_spec_sha256: sha,
        allowlisted: true,
      },
      hook_validation_error: null,
      active_approval: {
        id: "appr-1",
        app_id: "akira",
        service: "web",
        manifest_version: "1.0",
        hook_spec_sha256: "b".repeat(64),
        hook_spec: {},
        approved_by_user_id: "u1",
        reason: "old",
        approved_at: "2026-12-27T00:00:00Z",
        revoked_at: null,
        revoked_by_user_id: null,
        created_at: "2026-12-27T00:00:00Z",
      },
      drift_detected: true,
    };
    vi.mocked(backupsApi.getAppBackupHooks).mockResolvedValue(hooksData);
    vi.mocked(backupsApi.approveAppBackupHook).mockResolvedValue(hooksData.active_approval!);
    vi.mocked(backupsApi.revokeAppBackupHook).mockResolvedValue(undefined);

    renderWithClient(<BackupsTab app={SAMPLE_APP} />, "/apps/akira");
    await screen.findByText("Drift Detected");
    expect(screen.getByText("allowlisted")).toBeInTheDocument();
    expect(screen.getByText("akira_data")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Backup App Now" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Approve Hook" }));
    fireEvent.change(await screen.findByLabelText("Approval reason"), { target: { value: "re-approved" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Approve" }));
    await waitFor(() =>
      expect(backupsApi.approveAppBackupHook).toHaveBeenCalledWith("akira", {
        expected_sha256: sha,
        reason: "re-approved",
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: "Revoke Approval" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm Revoke" }));
    await waitFor(() => expect(backupsApi.revokeAppBackupHook).toHaveBeenCalledWith("akira", "appr-1"));
  });

  it("BackupsTab resets restore flags on success/cancel and shows mutation errors inside modal", async () => {
    vi.mocked(backupsApi.getAppBackupHooks).mockResolvedValue({
      app_id: "akira",
      backup_volumes: [{ volume: "akira_data", mount_path: "/data" }],
      strategy: "volume_only",
      pre_backup_hook: null,
      hook_validation_error: null,
      active_approval: null,
      drift_detected: false,
    });
    vi.mocked(backupsApi.restoreBackup).mockRejectedValueOnce(new Error("Restore locked"));

    renderWithClient(<BackupsTab app={SAMPLE_APP} />, "/apps/akira");
    const liveBtns = await screen.findAllByRole("button", { name: "Live Restore" });
    fireEvent.click(liveBtns[0]);
    const stopBox = await screen.findByLabelText(/Stop app before restoring/i);
    const skipBox = screen.getByLabelText(/Skip pre-restore safety backup/i);
    fireEvent.click(stopBox);
    fireEvent.click(skipBox);
    expect(stopBox).toBeChecked();
    expect(skipBox).toBeChecked();

    // Cancel resets both flags back to false.
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Live Restore" })[0]);
    expect(await screen.findByLabelText(/Stop app before restoring/i)).not.toBeChecked();
    expect(screen.getByLabelText(/Skip pre-restore safety backup/i)).not.toBeChecked();

    // Error displays inside open modal dialog (not behind backdrop).
    fireEvent.change(screen.getByLabelText(/Type exact Backup ID/i), { target: { value: L1_BACKUP.id } });
    fireEvent.change(screen.getByLabelText(/Type exact App ID/i), { target: { value: "akira" } });
    fireEvent.click(screen.getByLabelText(/Confirm overwriting/i));
    fireEvent.change(screen.getByLabelText(/Reason \(required\)/i), { target: { value: "test err" } });
    fireEvent.click(screen.getByRole("button", { name: "Execute Live Restore" }));
    const dialog = await screen.findByRole("dialog");
    expect(await screen.findByText("Restore locked")).toBeInTheDocument();
    expect(dialog).toContainElement(screen.getByText("Restore locked"));

    // Successful restore also resets both flags back to false for the next open.
    fireEvent.click(screen.getByLabelText(/Stop app before restoring/i));
    fireEvent.click(screen.getByLabelText(/Skip pre-restore safety backup/i));
    vi.mocked(backupsApi.restoreBackup).mockResolvedValueOnce(STAGE_RESTORE);
    fireEvent.click(screen.getByRole("button", { name: "Execute Live Restore" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(screen.getAllByRole("button", { name: "Live Restore" })[0]);
    expect(await screen.findByLabelText(/Stop app before restoring/i)).not.toBeChecked();
    expect(screen.getByLabelText(/Skip pre-restore safety backup/i)).not.toBeChecked();
  });

  it("renders stale, failed, and healthy backup summaries in SystemStatusPage and HostTelemetryBar", async () => {
    const baseSys: SystemStatusResponse = {
      status: "healthy",
      agent_reachable: true,
      collected_at: "2026-12-28T12:00:00Z",
      host: {
        cpu_percent: 12.5,
        cpu_count: 4,
        load_avg: [0.2, 0.3, 0.4],
        uptime_seconds: 3600,
        memory: { total_bytes: 8e9, available_bytes: 6e9, used_bytes: 2e9, swap_total_bytes: 0, swap_used_bytes: 0 },
        disks: [{ mount: "/", total_bytes: 100e9, used_bytes: 20e9, available_bytes: 80e9, used_percent: 20, same_fs_as_root: true }],
      },
      docker: { reachable: true, version: "29.1.3", api_version: "1.48", compose_available: true, compose_version: "2.40.3", cgroup_driver: "systemd", cgroup_version: "2", mem_limit_supported: true, swap_limit_supported: true, pids_limit_supported: true },
      caddy: { reachable: true, status: "running", uptime_seconds: 3600 },
      containers_summary: { total: 1, running: 1, stopped: 0, unhealthy: 0, restarting: 0 },
      memory_budget: { mode: "warn", reserve_mb: 1024, total_mb: 8192, allocatable_mb: 7168, allocated_limits_mb: 256, available_mb: 6912 },
      apps: [],
      warnings: [],
      backups: {
        last_succeeded_at: "2026-12-20T00:00:00Z",
        last_layer1_succeeded_at: "2026-12-20T00:00:00Z",
        last_layer2_succeeded_at: null,
        last_failed_at: null,
        last_verified_at: null,
        total_succeeded: 1,
        failed_24h: 0,
        scheduler_enabled: false,
      },
    };
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue(baseSys);
    const { unmount } = renderWithClient(<HostTelemetryBar />, "/system");
    await screen.findByText("Backups stale");
    unmount();

    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue({
      ...baseSys,
      backups: { ...baseSys.backups!, last_succeeded_at: new Date().toISOString(), failed_24h: 2 },
    });
    const { unmount: unmount2 } = renderWithClient(<HostTelemetryBar />, "/system");
    await screen.findByText(/2 backup fails/i);
    unmount2();

    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue({
      ...baseSys,
      backups: { ...baseSys.backups!, last_succeeded_at: new Date().toISOString(), failed_24h: 0 },
    });
    renderWithClient(<SystemStatusPage />, "/system");
    await screen.findByText("Backups Summary");
    expect(screen.getByText("Manage backups →")).toBeInTheDocument();
  });

  it("renders Offsite S3 status card, init confirm modal, sync action, and backend filter", async () => {
    vi.mocked(backupsApi.getStatus).mockResolvedValue({
      ...BASE_STATUS,
      offsite: {
        enabled: true,
        auto_copy: false,
        credentials_custody_ok: true,
        credentials_custody_error: null,
        repo_initialized: false,
        endpoint_host: "s3.example.invalid",
        sync_running: false,
        check_running: false,
        prune_running: false,
        last_sync_at: null,
        last_sync_ok: null,
        last_copied_count: null,
        last_skipped_count: null,
        last_sync_summary: null,
        last_check_at: null,
        last_check_ok: null,
        last_check_subset: null,
        last_check_errors_found: null,
        last_check_summary: null,
        last_prune_at: null,
        last_prune_dry_run: null,
        last_prune_ok: null,
        last_prune_kept_count: null,
        last_prune_removed_count: null,
        last_prune_summary: null,
      },
    });
    vi.mocked(backupsApi.initOffsiteRepo).mockResolvedValue({
      backend: "s3",
      initialized: true,
      already_initialized: false,
      restic_version: "0.16.4",
    });
    vi.mocked(backupsApi.listBackups).mockResolvedValue({
      items: [L1_BACKUP, { ...L2_BACKUP, id: "bkp-s3-1", repo_backend: "s3" }],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    });
    vi.mocked(backupsApi.listRestores).mockResolvedValue({
      items: [],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    });
    vi.mocked(backupsApi.listSchedules).mockResolvedValue({
      items: [],
      pagination: { limit: 50, next_cursor: null, has_more: false },
    });

    const { unmount } = renderWithClient(<BackupsPage />);
    await screen.findByTestId("offsite-s3-card");
    expect(screen.getByText("s3.example.invalid")).toBeInTheDocument();
    expect(screen.getByText("Custody OK (0600)")).toBeInTheDocument();
    expect(screen.getByText("Uninitialized")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Initialize Offsite S3" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm Initialize" }));
    await waitFor(() =>
      expect(backupsApi.initOffsiteRepo).toHaveBeenCalledWith({ confirm_init: true }),
    );

    fireEvent.change(screen.getByLabelText("Filter by backend"), {
      target: { value: "s3" },
    });
    await waitFor(() =>
      expect(backupsApi.listBackups).toHaveBeenCalledWith(
        expect.objectContaining({ repo_backend: "s3" }),
      ),
    );
    unmount();

    // Initialized S3 enables Sync Now action.
    vi.mocked(backupsApi.getStatus).mockResolvedValue({
      ...BASE_STATUS,
      offsite: {
        enabled: true,
        auto_copy: false,
        credentials_custody_ok: true,
        credentials_custody_error: null,
        repo_initialized: true,
        endpoint_host: "s3.example.invalid",
        sync_running: false,
        check_running: false,
        prune_running: false,
        last_sync_at: "2026-12-28T13:00:00Z",
        last_sync_ok: true,
        last_copied_count: 2,
        last_skipped_count: 1,
        last_sync_summary: "ok",
        last_check_at: null,
        last_check_ok: null,
        last_check_subset: null,
        last_check_errors_found: null,
        last_check_summary: null,
        last_prune_at: null,
        last_prune_dry_run: null,
        last_prune_ok: null,
        last_prune_kept_count: null,
        last_prune_removed_count: null,
        last_prune_summary: null,
      },
    });
    vi.mocked(backupsApi.syncOffsiteBackups).mockResolvedValue({
      accepted: true,
      operation: "offsite_sync",
      request_id: "req-sync",
    });
    renderWithClient(<BackupsPage />);
    await screen.findByText(/copied=2 skipped=1/);
    fireEvent.click(screen.getByRole("button", { name: "Sync Now" }));
    await waitFor(() => expect(backupsApi.syncOffsiteBackups).toHaveBeenCalledWith({}));
  });

  it("BackupsTab backup cursor pagination survives first-page background refetch, preserves next cursor, and stops at null", async () => {
    vi.mocked(backupsApi.getAppBackupHooks).mockResolvedValue({
      app_id: "akira",
      backup_volumes: [{ volume: "akira_data", mount_path: "/data" }],
      strategy: "volume_only",
      pre_backup_hook: null,
      hook_validation_error: null,
      active_approval: null,
      drift_detected: false,
    });

    const mkBackup = (id: string, snap: string, status: BackupResponse["status"] = "succeeded"): BackupResponse => ({
      ...L2_BACKUP,
      id,
      restic_snapshot_id: snap,
      status,
    });

    const b4Running = mkBackup("bkp-4", "444444444444", "running");
    const b4Done = mkBackup("bkp-4", "444444444444", "succeeded");
    const b5 = mkBackup("bkp-5", "555555555555");
    const b3 = mkBackup("bkp-3", "333333333333");
    const b2 = mkBackup("bkp-2", "222222222222");
    const b1 = mkBackup("bkp-1", "111111111111");
    const b0 = mkBackup("bkp-0", "000000000000");

    vi.mocked(backupsApi.listBackups).mockImplementation(async (params) => {
      if (params?.cursor === "b-c1") {
        return {
          items: [b2, b1],
          pagination: { limit: 20, next_cursor: "b-c2", has_more: true },
        };
      }
      if (params?.cursor === "b-c2") {
        return {
          items: [b0],
          pagination: { limit: 20, next_cursor: null, has_more: false },
        };
      }
      return {
        items: [b4Running, b3],
        pagination: { limit: 20, next_cursor: "b-c1", has_more: true },
      };
    });
    vi.mocked(backupsApi.listRestores).mockResolvedValue({
      items: [STAGE_RESTORE],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/apps/akira"]}>
          <Routes>
            <Route path="/apps/:appId" element={<BackupsTab app={SAMPLE_APP} />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const backupsSection = (await screen.findByRole("heading", { name: "Application Backups" })).closest("section")!;
    const restoresSection = screen.getByRole("heading", { name: "Application Restore Jobs" }).closest("section")!;

    await within(backupsSection).findByText("444444444444");
    expect(within(restoresSection).getByText("Showing all 1 loaded record.")).toBeInTheDocument();

    // Load page 2 using initial next_cursor "b-c1".
    fireEvent.click(within(backupsSection).getByRole("button", { name: "Load more (2 loaded)" }));
    await within(backupsSection).findByText("111111111111");
    expect(backupsApi.listBackups).toHaveBeenCalledWith({ app_id: "akira", cursor: "b-c1", limit: 20 });
    expect(within(backupsSection).getByRole("button", { name: "Load more (4 loaded)" })).toBeInTheDocument();

    // Background refetch of page 1 returns a new record (b5), updates b4 status, pushes b3 off page 1,
    // overlaps with b2, AND returns a changed page-1 cursor.
    vi.mocked(backupsApi.listBackups).mockImplementation(async (params) => {
      if (params?.cursor === "b-c2") {
        return {
          items: [b0],
          pagination: { limit: 20, next_cursor: null, has_more: false },
        };
      }
      if (!params?.cursor) {
        return {
          items: [b5, b4Done, b2],
          pagination: { limit: 20, next_cursor: "b-c1-refetched", has_more: true },
        };
      }
      throw new Error(`Unexpected cursor: ${String(params.cursor)}`);
    });

    await qc.invalidateQueries({ queryKey: ["app-backups", "akira"] });
    await within(backupsSection).findByText("555555555555");

    // Every previously loaded backup remains visible exactly once; b4 reflects fresh status.
    for (const snap of ["555555555555", "444444444444", "333333333333", "222222222222", "111111111111"]) {
      expect(within(backupsSection).getAllByText(snap)).toHaveLength(1);
    }
    const b4Row = within(backupsSection).getByText("444444444444").closest("tr")!;
    expect(within(b4Row).getByText("succeeded")).toBeInTheDocument();

    // Restore section stays completely unaffected.
    expect(within(restoresSection).getByText("Showing all 1 loaded record.")).toBeInTheDocument();

    // Next Load More must still use page 2's cursor "b-c2" (NOT "b-c1" or "b-c1-refetched").
    fireEvent.click(within(backupsSection).getByRole("button", { name: "Load more (5 loaded)" }));
    await within(backupsSection).findByText("000000000000");
    expect(backupsApi.listBackups).toHaveBeenCalledWith({ app_id: "akira", cursor: "b-c2", limit: 20 });
    expect(within(backupsSection).queryByRole("button", { name: /Load more/i })).not.toBeInTheDocument();
    expect(within(backupsSection).getByText("Showing all 6 loaded records.")).toBeInTheDocument();

    // Subsequent first-page background refetch with has_more:true must NOT resurrect Load More.
    await qc.invalidateQueries({ queryKey: ["app-backups", "akira"] });
    await waitFor(() =>
      expect(within(backupsSection).getByText("Showing all 6 loaded records.")).toBeInTheDocument(),
    );
    expect(within(backupsSection).queryByRole("button", { name: /Load more/i })).not.toBeInTheDocument();
  });

  it("BackupsTab restore cursor pagination is independent from backups, survives refetch, and stops on null cursor", async () => {
    vi.mocked(backupsApi.getAppBackupHooks).mockResolvedValue({
      app_id: "akira",
      backup_volumes: [{ volume: "akira_data", mount_path: "/data" }],
      strategy: "volume_only",
      pre_backup_hook: null,
      hook_validation_error: null,
      active_approval: null,
      drift_detected: false,
    });

    const mkRestore = (id: string, reason: string): RestoreJobResponse => ({
      ...STAGE_RESTORE,
      id,
      reason,
      app_id: "akira",
    });

    const r5 = mkRestore("rst-5", "restore-five");
    const r4 = mkRestore("rst-4", "restore-four");
    const r3 = mkRestore("rst-3", "restore-three");
    const r2 = mkRestore("rst-2", "restore-two");
    const r1 = mkRestore("rst-1", "restore-one");

    vi.mocked(backupsApi.listBackups).mockImplementation(async (params) => ({
      items: [params?.app_id === "other" ? { ...L2_BACKUP, id: "bkp-other", app_id: "other", restic_snapshot_id: "aaaaaaaaaaaa" } : L2_BACKUP],
      pagination: { limit: 20, next_cursor: null, has_more: false },
    }));
    vi.mocked(backupsApi.listRestores).mockImplementation(async (params) => {
      if (params?.app_id === "other") {
        return {
          items: [mkRestore("rst-other", "other-app-restore")],
          pagination: { limit: 20, next_cursor: null, has_more: false },
        };
      }
      if (params?.cursor === "r-c1") {
        return {
          items: [r2],
          pagination: { limit: 20, next_cursor: "r-c2", has_more: true },
        };
      }
      if (params?.cursor === "r-c2") {
        // Defensive guard: next_cursor is null even if has_more mistakenly stays true.
        return {
          items: [r1],
          pagination: { limit: 20, next_cursor: null, has_more: true },
        };
      }
      return {
        items: [r4, r3],
        pagination: { limit: 20, next_cursor: "r-c1", has_more: true },
      };
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/apps/akira"]}>
          <Routes>
            <Route path="/apps/:appId" element={<BackupsTab app={SAMPLE_APP} />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const backupsSection = (await screen.findByRole("heading", { name: "Application Backups" })).closest("section")!;
    const restoresSection = screen.getByRole("heading", { name: "Application Restore Jobs" }).closest("section")!;

    await within(restoresSection).findByText("restore-four");
    expect(within(backupsSection).getByText("Showing all 1 loaded record.")).toBeInTheDocument();

    // Load restores page 2 using "r-c1".
    fireEvent.click(within(restoresSection).getByRole("button", { name: "Load more (2 loaded)" }));
    await within(restoresSection).findByText("restore-two");
    expect(backupsApi.listRestores).toHaveBeenCalledWith({ app_id: "akira", cursor: "r-c1", limit: 20 });

    // Background refetch of restores page 1 introduces r5, drops r3, overlaps r2, changes page-1 cursor.
    vi.mocked(backupsApi.listRestores).mockImplementation(async (params) => {
      if (params?.app_id === "other") {
        return {
          items: [mkRestore("rst-other", "other-app-restore")],
          pagination: { limit: 20, next_cursor: null, has_more: false },
        };
      }
      if (params?.cursor === "r-c2") {
        return {
          items: [r1],
          pagination: { limit: 20, next_cursor: null, has_more: true },
        };
      }
      if (!params?.cursor) {
        return {
          items: [r5, r4, r2],
          pagination: { limit: 20, next_cursor: "r-c1-new", has_more: true },
        };
      }
      throw new Error(`Unexpected restore cursor: ${String(params.cursor)}`);
    });

    await qc.invalidateQueries({ queryKey: ["app-restores", "akira"] });
    await within(restoresSection).findByText("restore-five");
    for (const reason of ["restore-five", "restore-four", "restore-three", "restore-two"]) {
      expect(within(restoresSection).getAllByText(reason)).toHaveLength(1);
    }

    // Next Load More uses "r-c2" and stops cleanly because next_cursor is null.
    fireEvent.click(within(restoresSection).getByRole("button", { name: "Load more (4 loaded)" }));
    await within(restoresSection).findByText("restore-one");
    expect(backupsApi.listRestores).toHaveBeenCalledWith({ app_id: "akira", cursor: "r-c2", limit: 20 });
    expect(within(restoresSection).queryByRole("button", { name: /Load more/i })).not.toBeInTheDocument();
    expect(within(restoresSection).getByText("Showing all 5 loaded records.")).toBeInTheDocument();
    expect(within(backupsSection).getByText("Showing all 1 loaded record.")).toBeInTheDocument();

    // Another page-1 refetch with has_more:true still keeps pagination stopped.
    await qc.invalidateQueries({ queryKey: ["app-restores", "akira"] });
    await waitFor(() =>
      expect(within(restoresSection).getByText("Showing all 5 loaded records.")).toBeInTheDocument(),
    );
    expect(within(restoresSection).queryByRole("button", { name: /Load more/i })).not.toBeInTheDocument();

    // Switching apps without remounting does not leak akira's extra pages.
    rerender(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/apps/akira"]}>
          <Routes>
            <Route path="/apps/:appId" element={<BackupsTab app={{ ...SAMPLE_APP, app_id: "other", name: "Other" }} />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await within(restoresSection).findByText("other-app-restore");
    expect(within(restoresSection).queryByText("restore-five")).not.toBeInTheDocument();
    expect(within(restoresSection).getByText("Showing all 1 loaded record.")).toBeInTheDocument();
  });
});
