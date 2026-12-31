import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { createQueryClient } from "../App";
import { HostTelemetryBar } from "../components/HostTelemetryBar";
import { SystemStatusPage } from "../pages/SystemStatusPage";
import { RuntimeTab } from "../pages/app-detail/RuntimeTab";
import { LogsTab } from "../pages/app-detail/LogsTab";
import type { AppDetail, SystemStatusResponse } from "../api/types";

const SAMPLE_APP: AppDetail = {
  app_id: "akira",
  name: "Akira",
  description: "Test app",
  source_type: "git",
  source_url: "https://github.com/example/akira.git",
  source_ref: "main",
  manifest_version: "1.0",
  subdomain: "akira",
  routing_enabled: false,
  desired_state: "running",
  actual_state: "running_healthy",
  created_at: "2026-12-28T00:00:00Z",
  updated_at: "2026-12-28T00:00:00Z",
};

const HEALTHY_STATUS: SystemStatusResponse = {
  status: "healthy",
  agent_reachable: true,
  collected_at: "2026-12-28T10:00:00Z",
  host: {
    cpu_percent: 23.4,
    cpu_count: 8,
    load_avg: [0.5, 0.4, 0.3],
    uptime_seconds: 3700,
    memory: {
      total_bytes: 8 * 1024 * 1024 * 1024,
      available_bytes: 5 * 1024 * 1024 * 1024,
      used_bytes: 3 * 1024 * 1024 * 1024,
      swap_total_bytes: 0,
      swap_used_bytes: 0,
    },
    disks: [
      {
        mount: "/",
        total_bytes: 100 * 1024 * 1024 * 1024,
        used_bytes: 35 * 1024 * 1024 * 1024,
        available_bytes: 65 * 1024 * 1024 * 1024,
        used_percent: 35.0,
        same_fs_as_root: false,
      },
      {
        mount: "data",
        total_bytes: 100 * 1024 * 1024 * 1024,
        used_bytes: 35 * 1024 * 1024 * 1024,
        available_bytes: 65 * 1024 * 1024 * 1024,
        used_percent: 35.0,
        same_fs_as_root: true,
      },
    ],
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
  caddy: {
    reachable: true,
    status: "running",
    uptime_seconds: 1200,
  },
  containers_summary: {
    total: 2,
    running: 2,
    stopped: 0,
    unhealthy: 0,
    restarting: 0,
  },
  memory_budget: {
    mode: "warn",
    reserve_mb: 1536,
    total_mb: 8192,
    allocatable_mb: 6656,
    allocated_limits_mb: 1024,
    available_mb: 5120,
  },
  apps: [],
  warnings: [
    {
      code: "CONTAINER_MEMORY_HIGH",
      severity: "warning",
      target: "akira/web",
      message: "Memory at 87%",
    },
  ],
};

const OFFLINE_STATUS: SystemStatusResponse = {
  ...HEALTHY_STATUS,
  status: "degraded",
  agent_reachable: false,
  host: null,
  docker: { ...HEALTHY_STATUS.docker, reachable: false },
  caddy: { reachable: false, status: null, uptime_seconds: null },
  warnings: [
    {
      code: "AGENT_UNAVAILABLE",
      severity: "critical",
      target: "agent",
      message: "Execution agent is currently unreachable.",
    },
  ],
};

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function problemResponse(status: number, code: string, detail: string): Response {
  return new Response(
    JSON.stringify({
      type: `urn:lovshik-hub:problem:${code.toLowerCase()}`,
      title: code,
      status,
      detail,
      instance: "/api/v1/test",
      code,
    }),
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  withCredentials: boolean;
  closed = false;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners: Record<string, Array<(ev: MessageEvent) => void>> = {};

  constructor(url: string, init?: { withCredentials?: boolean }) {
    this.url = url;
    this.withCredentials = Boolean(init?.withCredentials);
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, cb: (ev: MessageEvent) => void) {
    this.listeners[type] = this.listeners[type] ?? [];
    this.listeners[type].push(cb);
  }

  emit(type: string, data: unknown, lastEventId = "") {
    const ev = new MessageEvent(type, {
      data: typeof data === "string" ? data : JSON.stringify(data),
      lastEventId,
    });
    for (const cb of this.listeners[type] ?? []) {
      cb(ev);
    }
  }

  close() {
    this.closed = true;
  }
}

function renderWithProviders(node: React.ReactElement) {
  const qc = createQueryClient();
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("M4 Observability UI", () => {
  let fetchSpy: MockInstance;
  let origEventSource: unknown;

  beforeEach(() => {
    FakeEventSource.instances = [];
    origEventSource = (globalThis as { EventSource?: unknown }).EventSource;
    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    fetchSpy = vi.spyOn(globalThis, "fetch");
  });

  afterEach(() => {
    fetchSpy.mockRestore();
    (globalThis as { EventSource?: unknown }).EventSource = origEventSource;
    vi.restoreAllMocks();
  });

  it("HostTelemetryBar renders healthy metrics and offline degraded state", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(HEALTHY_STATUS));
    const { unmount } = renderWithProviders(<HostTelemetryBar />);
    expect(await screen.findByText("23.4%")).toBeInTheDocument();
    expect(screen.getByText(/5.0 \/ 8.0 GiB/)).toBeInTheDocument();
    expect(screen.getByText("35.0%")).toBeInTheDocument();
    expect(screen.getByText("1 warning")).toBeInTheDocument();
    unmount();

    fetchSpy.mockResolvedValueOnce(jsonResponse(OFFLINE_STATUS));
    renderWithProviders(<HostTelemetryBar />);
    expect(await screen.findByText("Agent Offline (Degraded)")).toBeInTheDocument();
  });

  it("HostTelemetryBar reserves a consistent height slot (h-14 mobile, sm:h-10 desktop) across all states", async () => {
    let resolveFetch!: (res: Response) => void;
    fetchSpy.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const { unmount } = renderWithProviders(<HostTelemetryBar />);
    const loadingBar = screen.getByTestId("telemetry-bar");
    expect(loadingBar).toHaveAttribute("data-state", "loading");
    expect(loadingBar).toHaveClass("h-14", "sm:h-10");
    expect(screen.getByRole("status", { name: "Loading host telemetry" })).toBeInTheDocument();

    act(() => {
      resolveFetch(jsonResponse(HEALTHY_STATUS));
    });
    expect(await screen.findByText("23.4%")).toBeInTheDocument();
    const readyBar = screen.getByTestId("telemetry-bar");
    expect(readyBar).toHaveAttribute("data-state", "ready");
    expect(readyBar).toHaveClass("h-14", "sm:h-10");
    unmount();

    // Unavailable (error with no cached snapshot) keeps identical slot height and shows no fake metrics.
    fetchSpy.mockResolvedValueOnce(problemResponse(500, "INTERNAL_ERROR", "Backend error."));
    const { unmount: unmountErr } = renderWithProviders(<HostTelemetryBar />);
    const unavailableBar = await screen.findByText("Telemetry unavailable");
    expect(unavailableBar.closest("[data-testid='telemetry-bar']")).toHaveAttribute(
      "data-state",
      "unavailable",
    );
    expect(unavailableBar.closest("[data-testid='telemetry-bar']")).toHaveClass("h-14", "sm:h-10");
    expect(screen.queryByText("23.4%")).not.toBeInTheDocument();
    unmountErr();

    // Degraded state reserves the exact same slot height.
    fetchSpy.mockResolvedValueOnce(jsonResponse(OFFLINE_STATUS));
    renderWithProviders(<HostTelemetryBar />);
    expect(await screen.findByText("Agent Offline (Degraded)")).toBeInTheDocument();
    expect(screen.getByTestId("telemetry-bar")).toHaveAttribute("data-state", "degraded");
    expect(screen.getByTestId("telemetry-bar")).toHaveClass("h-14", "sm:h-10");
  });

  it("SystemStatusPage renders cgroup v2 badges, shared disk label, budget, and degraded banner", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(HEALTHY_STATUS));
    const { unmount } = renderWithProviders(<SystemStatusPage />);
    expect(await screen.findByText("29.1.3 / 1.52")).toBeInTheDocument();
    expect(screen.getByText("shared with /")).toBeInTheDocument();
    expect(screen.getByText("mem_limit")).toBeInTheDocument();
    expect(screen.getByText("swap_limit")).toBeInTheDocument();
    expect(screen.getByText("pids_limit")).toBeInTheDocument();
    expect(screen.getByText("CONTAINER_MEMORY_HIGH")).toBeInTheDocument();
    unmount();

    fetchSpy.mockResolvedValueOnce(jsonResponse(OFFLINE_STATUS));
    renderWithProviders(<SystemStatusPage />);
    expect(await screen.findByText("Execution agent unreachable (degraded)")).toBeInTheDocument();
    expect(screen.getByText("AGENT_UNAVAILABLE")).toBeInTheDocument();
  });

  it("RuntimeTab renders CPU/RAM bars, OOM Killed & Restart Loop badges, and graceful 503", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/runtime")) {
        return jsonResponse({
          app_id: "akira",
          desired_state: "running",
          actual_state: "degraded",
          deployment_id: "dep-1",
          source_rev: "abcdef1234567890",
          containers: [
            {
              id: "c1",
              name: "akira-web-1",
              service: "web",
              state: "running",
              health_status: "healthy",
              restart_count: 5,
              image_ref: "alpine:3.20",
              image_digests: [],
              is_entrypoint: true,
              networks: ["akira_internal"],
              named_volumes: [],
              started_at: "2026-12-28T09:59:00Z",
              exit_code: 0,
            },
            {
              id: "c2",
              name: "akira-worker-1",
              service: "worker",
              state: "running",
              health_status: "healthy",
              restart_count: 0,
              image_ref: "alpine:3.20",
              image_digests: [],
              is_entrypoint: false,
              networks: ["akira_internal"],
              named_volumes: [],
              started_at: "2026-12-28T09:50:00Z",
              exit_code: 0,
            },
          ],
        });
      }
      if (url.endsWith("/metrics")) {
        return jsonResponse({
          app_id: "akira",
          collected_at: "2026-12-28T10:00:00Z",
          containers: [
            {
              id: "c1",
              name: "akira-web-1",
              service: "web",
              state: "running",
              health_status: "healthy",
              restart_count: 5,
              oom_killed: true,
              exit_code: 0,
              started_at: "2026-12-28T09:59:00Z",
              uptime_seconds: 60,
              cpu_percent: 42.1,
              cpu_limit_cores: 1.0,
              mem_usage_bytes: 96 * 1024 * 1024,
              mem_limit_bytes: 100 * 1024 * 1024,
              mem_percent: 96.0,
              pids_current: 10,
              pids_limit: 256,
              net_rx_bytes: 2048,
              net_tx_bytes: 4096,
            },
            {
              id: "c2",
              name: "akira-worker-1",
              service: "worker",
              state: "running",
              health_status: "healthy",
              restart_count: 0,
              oom_killed: false,
              exit_code: 0,
              started_at: "2026-12-28T09:50:00Z",
              uptime_seconds: 600,
              cpu_percent: 5.0,
              cpu_limit_cores: 1.0,
              mem_usage_bytes: 87 * 1024 * 1024,
              mem_limit_bytes: 100 * 1024 * 1024,
              mem_percent: 87.0,
              pids_current: 4,
              pids_limit: 256,
              net_rx_bytes: 100,
              net_tx_bytes: 200,
            },
          ],
          warnings: [
            {
              code: "RESTART_LOOP",
              severity: "critical",
              target: "akira/web",
              message: "Container restarting rapidly.",
            },
          ],
        });
      }
      return jsonResponse({});
    });

    const { unmount } = renderWithProviders(<RuntimeTab app={SAMPLE_APP} />);
    expect(await screen.findByText("OOM Killed")).toBeInTheDocument();
    expect(screen.getByText("Restart Loop")).toBeInTheDocument();
    expect(screen.getByTestId("mem-bar-web")).toHaveAttribute("data-tone", "critical");
    expect(screen.getByTestId("mem-bar-worker")).toHaveAttribute("data-tone", "warning");
    unmount();

    // Metrics 503 stays graceful while runtime snapshot remains visible.
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/runtime")) {
        return jsonResponse({
          app_id: "akira",
          desired_state: "running",
          actual_state: "running_healthy",
          deployment_id: "dep-1",
          source_rev: "abcdef",
          containers: [],
        });
      }
      return problemResponse(503, "AGENT_UNAVAILABLE", "Docker down");
    });
    renderWithProviders(<RuntimeTab app={SAMPLE_APP} />);
    expect(await screen.findByText(/503 AGENT_UNAVAILABLE/)).toBeInTheDocument();
    expect(screen.getByText("No running containers")).toBeInTheDocument();
  });

  it("LogsTab handles historical filtering, download, and full live EventSource lifecycle", async () => {
    const user = userEvent.setup();
    const createUrlSpy = vi.fn().mockReturnValue("blob:test-log");
    const revokeUrlSpy = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { configurable: true, writable: true, value: createUrlSpy });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, writable: true, value: revokeUrlSpy });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    fetchSpy.mockResolvedValue(
      jsonResponse({
        app_id: "akira",
        service: null,
        services: ["web", "worker"],
        since: null,
        tail: 200,
        truncated: false,
        last_event_id: "2026-12-28T10:00:00.000000001Z|abcdef123456|1",
        entries: [
          {
            id: "2026-12-28T10:00:00.000000001Z|abcdef123456|1",
            timestamp: "2026-12-28T10:00:00.000000001Z",
            service: "web",
            container_id: "abcdef123456",
            stream: "stdout",
            message: "server ready [REDACTED]",
            truncated: false,
          },
          {
            id: "2026-12-28T10:00:01.000000001Z|abcdef123456|2",
            timestamp: "2026-12-28T10:00:01.000000001Z",
            service: "worker",
            container_id: "abcdef123456",
            stream: "stderr",
            message: "job failed",
            truncated: false,
          },
        ],
      }),
    );

    renderWithProviders(<LogsTab app={SAMPLE_APP} />);
    expect(await screen.findByText("server ready [REDACTED]")).toBeInTheDocument();
    expect(screen.getByText("job failed")).toBeInTheDocument();

    // Text filter works client-side.
    await user.type(screen.getByLabelText("Filter log text"), "ready");
    expect(screen.getByText("server ready [REDACTED]")).toBeInTheDocument();
    expect(screen.queryByText("job failed")).not.toBeInTheDocument();
    await user.clear(screen.getByLabelText("Filter log text"));

    // Download creates Blob and revokes URL immediately.
    await user.click(screen.getByRole("button", { name: /Download/i }));
    expect(createUrlSpy).toHaveBeenCalledTimes(1);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeUrlSpy).toHaveBeenCalledWith("blob:test-log");

    // Switch to Live mode -> opens native EventSource withCredentials=true.
    await user.click(screen.getByRole("button", { name: "Live" }));
    expect(FakeEventSource.instances).toHaveLength(1);
    const es1 = FakeEventSource.instances[0];
    expect(es1.withCredentials).toBe(true);
    expect(es1.url).toContain("/api/v1/apps/akira/logs/stream");

    act(() => {
      es1.onopen?.();
      es1.emit(
        "log",
        {
          timestamp: "2026-12-28T10:05:00.000000001Z",
          service: "web",
          container_id: "abcdef123456",
          stream: "stdout",
          message: "live-tick-1",
          truncated: false,
        },
        "2026-12-28T10:05:00.000000001Z|abcdef123456|1",
      );
      es1.emit("heartbeat", { ts: "2026-12-28T10:05:15Z" });
      es1.emit("error", { code: "STREAM_BUFFER_OVERFLOW", message: "dropped 3 lines" });
    });

    expect(await screen.findByText("live-tick-1")).toBeInTheDocument();
    expect(screen.getByText(/STREAM_BUFFER_OVERFLOW/)).toBeInTheDocument();
    expect(screen.getByText(/Last heartbeat:/)).toBeInTheDocument();

    // Pause closes EventSource; Resume reconnects with since & tail=0.
    await user.click(screen.getByRole("button", { name: /Pause/i }));
    expect(es1.closed).toBe(true);
    expect(screen.getByTestId("live-status")).toHaveTextContent("Paused");

    await user.click(screen.getByRole("button", { name: /Resume/i }));
    expect(FakeEventSource.instances).toHaveLength(2);
    const es2 = FakeEventSource.instances[1];
    expect(es2.url).toContain("since=2026-12-28T10%3A05%3A00.000000001Z");
    expect(es2.url).toContain("tail=0");

    // End event closes EventSource immediately without reconnect loop.
    act(() => {
      es2.emit("end", { reason: "container_stopped" });
    });
    expect(es2.closed).toBe(true);
    expect(screen.getByTestId("live-status")).toHaveTextContent("Ended (container_stopped)");

    // Clear removes buffered live lines.
    await user.click(screen.getByRole("button", { name: /Clear/i }));
    expect(screen.queryByText("live-tick-1")).not.toBeInTheDocument();

    // Early onerror probing 503 stops auto-retry and renders manual Retry button.
    fetchSpy.mockResolvedValueOnce(problemResponse(503, "AGENT_UNAVAILABLE", "Stream pool full"));
    await user.click(screen.getByRole("button", { name: "Live" }));
    // Trigger retry by changing stream filter (re-opens es3).
    await user.selectOptions(screen.getByLabelText("Stream filter"), "stderr");
    const es3 = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    act(() => {
      es3.onerror?.();
    });
    await waitFor(() => {
      expect(screen.getByTestId("live-status")).toHaveTextContent("AGENT_UNAVAILABLE");
    });
    expect(es3.closed).toBe(true);
    expect(screen.getByRole("button", { name: /Retry/i })).toBeInTheDocument();
  });

  it("LogsTab caps live ring buffer at 5,000 entries", async () => {
    const user = userEvent.setup();
    fetchSpy.mockResolvedValue(
      jsonResponse({
        app_id: "akira",
        service: null,
        services: ["web"],
        since: null,
        tail: 200,
        truncated: false,
        last_event_id: null,
        entries: [],
      }),
    );

    renderWithProviders(<LogsTab app={SAMPLE_APP} />);
    await user.click(screen.getByRole("button", { name: "Live" }));
    const es = FakeEventSource.instances[0];
    act(() => {
      for (let i = 0; i < 5020; i += 1) {
        es.emit(
          "log",
          {
            timestamp: "2026-12-28T10:00:00.000000000Z",
            service: "web",
            container_id: "abcdef123456",
            stream: "stdout",
            message: `msg-${i}`,
            truncated: false,
          },
          `id-${i}`,
        );
      }
    });
    expect(await screen.findByText("Showing newest 5,000 lines")).toBeInTheDocument();
    expect(screen.queryByText("msg-0")).not.toBeInTheDocument();
    expect(screen.getByText("msg-5019")).toBeInTheDocument();
  });

  it("SystemStatusPage renders loading skeleton, Docker-unreachable banner, and partial host state", async () => {
    let resolveFetch!: (res: Response) => void;
    fetchSpy.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const { unmount } = renderWithProviders(<SystemStatusPage />);
    expect(screen.getByRole("status", { name: "Collecting telemetry" })).toBeInTheDocument();

    act(() => {
      resolveFetch(
        jsonResponse({
          ...HEALTHY_STATUS,
          status: "degraded",
          agent_reachable: true,
          host: null,
          docker: { ...HEALTHY_STATUS.docker, reachable: false },
        }),
      );
    });
    expect(await screen.findByText("Docker daemon unreachable")).toBeInTheDocument();
    expect(screen.getByText("Disk telemetry unavailable.")).toBeInTheDocument();
    expect(screen.getAllByText("Unavailable").length).toBeGreaterThanOrEqual(2);
    unmount();
  });
});
