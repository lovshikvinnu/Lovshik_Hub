import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { appsApi, auditApi, backupsApi, observabilityApi } from "../api/endpoints";
import type {
  AppSummary,
  AuditEvent,
  BackupRepoStatusResponse,
  SystemStatusResponse,
} from "../api/types";
import { OverviewPage } from "../pages/OverviewPage";

vi.mock("../api/endpoints", async () => {
  const actual = await vi.importActual<typeof import("../api/endpoints")>("../api/endpoints");
  return {
    ...actual,
    observabilityApi: { ...actual.observabilityApi, getSystemStatus: vi.fn() },
    appsApi: { ...actual.appsApi, list: vi.fn() },
    backupsApi: { ...actual.backupsApi, getStatus: vi.fn() },
    auditApi: { ...actual.auditApi, list: vi.fn() },
  };
});

const SAMPLE_APPS: AppSummary[] = [
  {
    app_id: "healthy-app",
    name: "Healthy App",
    description: null,
    source_type: "git",
    manifest_version: "1.0",
    subdomain: "healthy",
    routing_enabled: true,
    desired_state: "running",
    actual_state: "running_healthy",
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
  },
  {
    app_id: "degraded-app",
    name: "Degraded App",
    description: null,
    source_type: "git",
    manifest_version: "1.0",
    subdomain: null,
    routing_enabled: false,
    desired_state: "running",
    actual_state: "degraded",
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
  },
  {
    app_id: "failed-app",
    name: "Failed App",
    description: null,
    source_type: "oci",
    manifest_version: "1.0",
    subdomain: null,
    routing_enabled: false,
    desired_state: "running",
    actual_state: "failed",
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
  },
];

const SAMPLE_AUDITS: AuditEvent[] = [
  {
    id: "evt-1",
    created_at: "2026-12-29T12:00:00Z",
    request_id: "req-1",
    actor_id: "u-1",
    actor_type: "admin",
    source_ip: "127.0.0.1",
    action: "app.deploy.failed",
    target_type: "app",
    target_id: "failed-app",
    outcome: "failure",
    details: {},
  },
];

const HEALTHY_SYS: SystemStatusResponse = {
  status: "healthy",
  agent_reachable: true,
  collected_at: "2026-12-29T12:00:00Z",
  host: {
    cpu_percent: 18.2,
    cpu_count: 8,
    load_avg: [0.3, 0.2, 0.1],
    uptime_seconds: 86400,
    memory: {
      total_bytes: 16 * 1024 ** 3,
      available_bytes: 11.2 * 1024 ** 3,
      used_bytes: 4.8 * 1024 ** 3,
      swap_total_bytes: 0,
      swap_used_bytes: 0,
    },
    disks: [],
  },
  docker: {
    reachable: true,
    version: "29.1.3",
    api_version: "1.52",
    compose_available: true,
    compose_version: "2.40.3",
    cgroup_driver: "systemd",
    cgroup_version: "2",
    mem_limit_supported: true,
    swap_limit_supported: true,
    pids_limit_supported: true,
  },
  caddy: { reachable: true, status: "running", uptime_seconds: 86400 },
  containers_summary: { total: 4, running: 3, stopped: 1, unhealthy: 0, restarting: 0 },
  memory_budget: {
    mode: "warn",
    reserve_mb: 1024,
    total_mb: 16384,
    allocatable_mb: 15360,
    allocated_limits_mb: 2048,
    available_mb: 13312,
  },
  apps: [],
  warnings: [
    { code: "CONTAINER_MEMORY_HIGH", severity: "warning", target: "degraded-app/web", message: "High mem" },
  ],
};

const BACKUP_STATUS: BackupRepoStatusResponse = {
  agent_reachable: true,
  backend: "local",
  restic_available: true,
  restic_version: "0.16.4",
  password_custody_ok: true,
  password_custody_error: null,
  repo_initialized: true,
  repo_busy: false,
  free_bytes_ok: true,
  free_bytes: 20 * 1024 ** 3,
  scheduler_enabled: true,
  check_running: false,
  prune_running: false,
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
  last_succeeded_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
  last_layer1_succeeded_at: null,
  last_layer2_succeeded_at: null,
  last_failed_at: null,
  last_verified_at: null,
  total_succeeded: 5,
  failed_24h: 0,
};

function renderOverview() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/apps" element={<div>Apps page</div>} />
          <Route path="/system" element={<div>System page</div>} />
          <Route path="/backups" element={<div>Backups page</div>} />
          <Route path="/audit-logs" element={<div>Audit page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("P3 OverviewPage (D2)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue(HEALTHY_SYS);
    vi.mocked(appsApi.list).mockResolvedValue({
      items: SAMPLE_APPS,
      pagination: { limit: 50, next_cursor: null, has_more: false },
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValue(BACKUP_STATUS);
    vi.mocked(auditApi.list).mockResolvedValue({
      items: SAMPLE_AUDITS,
      pagination: { limit: 8, next_cursor: null, has_more: false },
    });
  });

  it("renders four metric cells, warning strip, prioritized attention apps, and audit events", async () => {
    renderOverview();
    expect(await screen.findByText("18.2%")).toBeInTheDocument();
    expect(screen.getByText("11.2 / 16.0")).toBeInTheDocument();
    expect(screen.getByText("3 / 4")).toBeInTheDocument();
    expect(screen.getByText("2h ago")).toBeInTheDocument();
    expect(screen.getByText("1 active warning")).toBeInTheDocument();
    expect(screen.getByText("app.deploy.failed")).toBeInTheDocument();

    // Failed app appears before degraded app in the attention list.
    const failedEl = screen.getByText("Failed App");
    const degradedEl = screen.getByText("Degraded App");
    expect(failedEl.compareDocumentPosition(degradedEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText("Healthy App")).not.toBeInTheDocument();
  });

  it("keeps SQLite app counts and audit events visible when agent is offline without fabricating metrics", async () => {
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue({
      ...HEALTHY_SYS,
      status: "degraded",
      agent_reachable: false,
      host: null,
      warnings: [],
    });

    renderOverview();
    expect(await screen.findByText("Execution agent offline (degraded)")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(3);
    expect(screen.getByText("Failed App")).toBeInTheDocument();
    expect(screen.getByText("Degraded App")).toBeInTheDocument();
    expect(screen.getByText("app.deploy.failed")).toBeInTheDocument();
    expect(screen.queryByText("18.2%")).not.toBeInTheDocument();
  });

  it("handles independent data-source failures cleanly", async () => {
    vi.mocked(observabilityApi.getSystemStatus).mockRejectedValue(new Error("Telemetry down"));
    vi.mocked(auditApi.list).mockRejectedValue(new Error("Audit down"));

    renderOverview();
    await waitFor(() => {
      expect(screen.getByText("Failed App")).toBeInTheDocument();
    });
    expect(screen.getByText("2h ago")).toBeInTheDocument();
    expect(screen.getAllByText("telemetry unavailable").length).toBeGreaterThanOrEqual(5);
    expect(screen.getByText("Audit down")).toBeInTheDocument();
  });

  it("never reports misleading healthy backup state on invalid timestamp, fallback, or uninitialized repo", async () => {
    // 1. Invalid timestamp renders warning-toned Unknown.
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce({
      ...BACKUP_STATUS,
      last_succeeded_at: "not-a-date",
    });
    const { unmount } = renderOverview();
    expect(await screen.findByText("invalid timestamp")).toBeInTheDocument();
    const unknownEls = screen.getAllByText("Unknown");
    expect(unknownEls.length).toBeGreaterThanOrEqual(2);
    for (const el of unknownEls) {
      expect(el).toHaveClass("text-[var(--status-warning-text)]");
    }
    unmount();

    // 2. Backups API failure falling back to system.backups explicitly notes fallback provenance.
    vi.mocked(backupsApi.getStatus).mockRejectedValueOnce(new Error("backups API down"));
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      backups: {
        last_succeeded_at: new Date(Date.now() - 3600 * 1000).toISOString(),
        last_layer1_succeeded_at: null,
        last_layer2_succeeded_at: null,
        last_failed_at: null,
        last_verified_at: null,
        total_succeeded: 2,
        failed_24h: 0,
        scheduler_enabled: true,
      },
    });
    const { unmount: unmount2 } = renderOverview();
    expect(await screen.findByText("backups API failed · via system status")).toBeInTheDocument();
    unmount2();

    // 3. Uninitialized repo is critical -> Degraded (never Operational or soft Attention).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce({
      ...BACKUP_STATUS,
      repo_initialized: false,
    });
    const { unmount: unmount3 } = renderOverview();
    expect((await screen.findAllByText("Uninitialized")).length).toBeGreaterThanOrEqual(1);
    expect((await screen.findAllByText("Degraded")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("within 48h window")).not.toBeInTheDocument();
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    expect(screen.queryByText("Attention")).not.toBeInTheDocument();
    unmount3();

    // 4. Slow backups API with system-status lacking backups stays in loading/Unknown state (no flash).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      backups: null,
    });
    vi.mocked(backupsApi.getStatus).mockImplementationOnce(() => new Promise(() => {}));
    renderOverview();
    expect(await screen.findByText("checking status")).toBeInTheDocument();
    expect(screen.queryByText("no snapshot data")).not.toBeInTheDocument();
  });

  it("never reports Operational across loading, cached, missing restic, offline backup agent, or invalid timestamp", async () => {
    // 1. system.backups present while backups/status is still loading -> Unknown (never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
      backups: {
        last_succeeded_at: new Date(Date.now() - 3600 * 1000).toISOString(),
        last_layer1_succeeded_at: null,
        last_layer2_succeeded_at: null,
        last_failed_at: null,
        last_verified_at: null,
        total_succeeded: 2,
        failed_24h: 0,
        scheduler_enabled: true,
      },
    });
    vi.mocked(backupsApi.getStatus).mockImplementationOnce(() => new Promise(() => {}));
    const { unmount } = renderOverview();
    expect((await screen.findAllByText("Unknown")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    expect(screen.queryByText("within 48h window")).not.toBeInTheDocument();
    unmount();

    // 2. restic binary missing -> Degraded.
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce({
      ...BACKUP_STATUS,
      restic_available: false,
    });
    const { unmount: unmount2 } = renderOverview();
    expect((await screen.findAllByText("Degraded")).length).toBeGreaterThanOrEqual(1);
    expect(await screen.findByText("Restic Missing")).toBeInTheDocument();
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    unmount2();

    // 3. backups/status reports agent_reachable: false while system-status is online -> Unknown.
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce({
      ...BACKUP_STATUS,
      agent_reachable: false,
    });
    const { unmount: unmount3 } = renderOverview();
    expect((await screen.findAllByText("Unknown")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    unmount3();

    // 4. Invalid backup timestamp -> Unknown (not Attention, never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce({
      ...BACKUP_STATUS,
      last_succeeded_at: "not-a-date",
    });
    const { unmount: unmount4 } = renderOverview();
    expect((await screen.findAllByText("Unknown")).length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText("Attention")).not.toBeInTheDocument();
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    unmount4();

    // 5. Cached backup status after failed refetch -> Attention (never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValue({
      ...HEALTHY_SYS,
      warnings: [],
    });
    vi.mocked(backupsApi.getStatus).mockResolvedValueOnce(BACKUP_STATUS);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route path="/" element={<OverviewPage />} />
            <Route path="/system" element={<div>System page</div>} />
            <Route path="/backups" element={<div>Backups page</div>} />
            <Route path="/apps" element={<div>Apps page</div>} />
            <Route path="/audit-logs" element={<div>Audit page</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect((await screen.findAllByText("Operational")).length).toBeGreaterThanOrEqual(1);

    vi.mocked(backupsApi.getStatus).mockRejectedValueOnce(new Error("backups poll failed"));
    await qc.invalidateQueries({ queryKey: ["backups-status"] });
    expect((await screen.findAllByText("Attention")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
  });

  it("renders compact empty Applications state with exact copy when no apps exist", async () => {
    vi.mocked(appsApi.list).mockResolvedValueOnce({
      items: [],
      pagination: { limit: 50, next_cursor: null, has_more: false },
    });
    renderOverview();
    expect(await screen.findByText("No applications registered yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Register an app/i })).toHaveAttribute("href", "/apps");
  });

  it("never reports Operational when a critical component is offline, degraded, or unknown", async () => {
    // 1. All critical components healthy and zero warnings -> Operational.
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
    });
    const { unmount } = renderOverview();
    expect((await screen.findAllByText("Operational")).length).toBeGreaterThanOrEqual(1);
    unmount();

    // 2. Docker unreachable -> Degraded (never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
      docker: { ...HEALTHY_SYS.docker, reachable: false },
    });
    const { unmount: unmount2 } = renderOverview();
    expect((await screen.findAllByText("Degraded")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    unmount2();

    // 3. Telemetry unavailable -> Unknown (never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockRejectedValueOnce(new Error("down"));
    const { unmount: unmount3 } = renderOverview();
    expect((await screen.findAllByText("Unknown")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
    unmount3();

    // 4. Agent offline -> Agent Offline (never Operational).
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      status: "degraded",
      agent_reachable: false,
      host: null,
      warnings: [],
    });
    renderOverview();
    expect((await screen.findAllByText("Agent Offline")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
  });

  it("expands CPU and Memory history disclosures independently with honest snapshot notice", async () => {
    renderOverview();
    await screen.findByText("18.2%");

    const cpuToggle = screen.getByRole("button", { name: "CPU history & breakdown" });
    const ramToggle = screen.getByRole("button", { name: "Memory history & breakdown" });
    expect(cpuToggle).toHaveAttribute("aria-expanded", "false");
    expect(ramToggle).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(cpuToggle);
    expect(cpuToggle).toHaveAttribute("aria-expanded", "true");
    expect(ramToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText(/No retained historical CPU time-series is available/i)).toBeInTheDocument();
    expect(screen.queryByText(/No retained historical memory time-series is available/i)).not.toBeInTheDocument();

    fireEvent.click(ramToggle);
    expect(ramToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/No retained historical memory time-series is available/i)).toBeInTheDocument();

    fireEvent.click(cpuToggle);
    expect(cpuToggle).toHaveAttribute("aria-expanded", "false");
    expect(ramToggle).toHaveAttribute("aria-expanded", "true");
  });

  it("opens InfrastructureInspector without new fetches, traps Tab, closes on Escape, and restores focus", async () => {
    const user = userEvent.setup();
    renderOverview();
    const healthSection = await screen.findByRole("region", { name: "Infrastructure health" });
    await screen.findByText("18.2%");

    const sysCallsBefore = vi.mocked(observabilityApi.getSystemStatus).mock.calls.length;
    const backupCallsBefore = vi.mocked(backupsApi.getStatus).mock.calls.length;
    const appsCallsBefore = vi.mocked(appsApi.list).mock.calls.length;
    const auditCallsBefore = vi.mocked(auditApi.list).mock.calls.length;

    const dockerBtn = within(healthSection).getByRole("button", { name: /Docker Engine/i });
    dockerBtn.focus();
    await user.click(dockerBtn);

    const inspector = await screen.findByTestId("infrastructure-inspector");
    expect(inspector).toBeInTheDocument();
    expect(within(inspector).getByText("29.1.3")).toBeInTheDocument();
    const closeIconBtn = within(inspector).getByRole("button", { name: "Close inspector" });
    expect(closeIconBtn).toHaveFocus();

    // Reverse Shift+Tab wraps inside the inspector.
    await user.tab({ shift: true });
    expect(inspector.contains(document.activeElement)).toBe(true);
    expect(closeIconBtn).not.toHaveFocus();

    // Forward Tab wraps back to Close inspector.
    await user.tab();
    expect(closeIconBtn).toHaveFocus();

    // Zero new backend fetches triggered when opening inspector.
    expect(vi.mocked(observabilityApi.getSystemStatus).mock.calls.length).toBe(sysCallsBefore);
    expect(vi.mocked(backupsApi.getStatus).mock.calls.length).toBe(backupCallsBefore);
    expect(vi.mocked(appsApi.list).mock.calls.length).toBe(appsCallsBefore);
    expect(vi.mocked(auditApi.list).mock.calls.length).toBe(auditCallsBefore);

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByTestId("infrastructure-inspector")).not.toBeInTheDocument();
    });
    expect(dockerBtn).toHaveFocus();
  });

  it("shows cached provenance when a prior snapshot exists and a subsequent refetch fails", async () => {
    vi.mocked(observabilityApi.getSystemStatus).mockResolvedValueOnce({
      ...HEALTHY_SYS,
      warnings: [],
      collected_at: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route path="/" element={<OverviewPage />} />
            <Route path="/system" element={<div>System page</div>} />
            <Route path="/backups" element={<div>Backups page</div>} />
            <Route path="/apps" element={<div>Apps page</div>} />
            <Route path="/audit-logs" element={<div>Audit page</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText("18.2%")).toBeInTheDocument();

    vi.mocked(observabilityApi.getSystemStatus).mockRejectedValueOnce(new Error("poll failed"));
    await qc.invalidateQueries({ queryKey: ["system-status"] });

    expect(await screen.findByText(/cached · 5m ago/i)).toBeInTheDocument();
    expect(screen.getByText("poll failed")).toBeInTheDocument();
    // Cached reading stays visible and overall status downgrades from Operational to Attention.
    expect(screen.getByText("18.2%")).toBeInTheDocument();
    expect((await screen.findAllByText("Attention")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Operational")).not.toBeInTheDocument();
  });
});
