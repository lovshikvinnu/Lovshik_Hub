import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { AppRoutes, createQueryClient } from "../App";
import { AuthProvider } from "../auth/AuthContext";
import { ThemeProvider } from "../theme/ThemeContext";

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

const ME_PAYLOAD = {
  user: {
    id: "u-1",
    username: "admin",
    role: "admin",
    is_active: true,
    created_at: "2026-12-28T00:00:00Z",
    updated_at: "2026-12-28T00:00:00Z",
  },
  session: {
    id: "s-1",
    created_at: "2026-12-28T00:00:00Z",
    last_seen_at: "2026-12-28T00:00:00Z",
    expires_at: "2026-12-28T12:00:00Z",
  },
  csrf_token: "csrf-t4-token",
};

const APP_DETAIL = {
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
  updated_at: "2026-12-28T01:00:00Z",
};

function renderAppDetail(initialUrl: string) {
  const qc = createQueryClient();
  return render(
    <ThemeProvider>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[initialUrl]}>
          <AuthProvider>
            <AppRoutes />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

describe("AppDetailShellPage 7 Operational Tabs (M3-T4)", () => {
  let fetchSpy: MockInstance<typeof fetch>;
  let lsSetSpy: MockInstance<typeof Storage.prototype.setItem>;
  let ssSetSpy: MockInstance<typeof window.sessionStorage.setItem>;

  beforeEach(() => {
    fetchSpy = vi.spyOn(window, "fetch");
    lsSetSpy = vi.spyOn(Storage.prototype, "setItem");
    ssSetSpy = vi.spyOn(window.sessionStorage, "setItem");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("Overview tab deploys with 202 polling, guards Purge, and notes Unregister preserves volumes & secrets", async () => {
    let pollCalls = 0;
    let purgeBody: unknown = null;

    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira" && (!init?.method || init.method === "GET")) {
        return jsonResponse(APP_DETAIL);
      }
      if (url === "/api/v1/apps/akira/runtime") {
        return jsonResponse({
          app_id: "akira",
          desired_state: "running",
          actual_state: "running_healthy",
          deployment_id: null,
          source_rev: null,
          containers: [],
        });
      }
      if (url === "/api/v1/apps/akira/metrics") {
        return jsonResponse({ app_id: "akira", collected_at: "2026-12-28T01:00:00Z", containers: [], warnings: [] });
      }
      if (url === "/api/v1/apps/akira/deploy" && init?.method === "POST") {
        return jsonResponse(
          { app_id: "akira", operation: "deploy", status: "queued", request_id: "r1", deployment_id: "dep-poll-1" },
          202,
        );
      }
      if (url === "/api/v1/deployments/dep-poll-1") {
        pollCalls += 1;
        return jsonResponse({
          id: "dep-poll-1",
          app_id: "akira",
          app_row_id: "row-1",
          action: "deploy",
          status: pollCalls >= 1 ? "succeeded" : "running",
          trigger_actor_id: "u-1",
          source_type: "git",
          source_url: APP_DETAIL.source_url,
          source_ref: "main",
          source_revision: "a".repeat(40),
          manifest_version: "1.0",
          manifest_sha256: "b".repeat(64),
          compose_sha256: "c".repeat(64),
          override_sha256: null,
          effective_config: {},
          override_yaml: null,
          image_tags: {},
          rollback_of_deployment_id: null,
          failure_phase: null,
          error_code: null,
          error_summary: null,
          log_tail: "ok",
          created_at: "2026-12-28T01:00:00Z",
          started_at: "2026-12-28T01:00:01Z",
          finished_at: "2026-12-28T01:00:02Z",
        });
      }
      if (url === "/api/v1/apps/akira/purge" && init?.method === "POST") {
        purgeBody = JSON.parse(String(init.body));
        return jsonResponse(
          { app_id: "akira", operation: "purge", status: "queued", request_id: "r-purge" },
          202,
        );
      }
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({ items: [], pagination: { limit: 50, next_cursor: null, has_more: false } });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira");
    expect(await screen.findByText("Lifecycle Controls")).toBeInTheDocument();

    // Deploy starts polling and shows completion banner
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(await screen.findByText(/deploy succeeded/i)).toBeInTheDocument();

    // Unregister modal mentions preserving volumes AND secrets
    await user.click(screen.getByRole("button", { name: "Unregister" }));
    const unregDialog = await screen.findByRole("dialog", { name: /Unregister akira/i });
    expect(within(unregDialog).getByText(/Docker volumes AND encrypted SOPS secrets are preserved/i)).toBeInTheDocument();
    await user.click(within(unregDialog).getByRole("button", { name: "Cancel" }));

    // Purge modal stays disabled until confirm_app_id + checkbox + reason
    await user.click(screen.getByRole("button", { name: "Purge" }));
    const submitBtn = screen.getByRole("button", { name: "Permanently purge" });
    expect(submitBtn).toBeDisabled();
    await user.type(screen.getByLabelText(/Type akira to confirm/i), "akira");
    expect(submitBtn).toBeDisabled();
    await user.click(screen.getByLabelText(/permanently destroy all labeled Docker volumes/i));
    await user.click(screen.getByLabelText(/Permanently delete encrypted SOPS secrets file/i));
    await user.type(screen.getByLabelText(/Reason \(required\)/i), "Teardown test");
    expect(submitBtn).toBeEnabled();
    await user.click(submitBtn);

    await waitFor(() => {
      expect(purgeBody).toMatchObject({
        confirm_app_id: "akira",
        confirm_destroy_volumes: true,
        remove_secrets: true,
        reason: "Teardown test",
      });
    });
  });

  it("Deployments tab opens drawer with log_tail and triggers explicit Rollback", async () => {
    let rollbackBody: unknown = null;
    const dep = {
      id: "dep-12345678",
      app_id: "akira",
      app_row_id: "row-1",
      action: "deploy",
      status: "succeeded",
      trigger_actor_id: "u-1",
      source_type: "git",
      source_url: APP_DETAIL.source_url,
      source_ref: "main",
      source_revision: "deadbeef".repeat(5),
      manifest_version: "1.0",
      manifest_sha256: "1".repeat(64),
      compose_sha256: "2".repeat(64),
      override_sha256: "3".repeat(64),
      effective_config: { config_override_version: 2, clamped_fields: [] },
      override_yaml: "services: {}",
      image_tags: { web: "lovshik-hub/akira/web:abc" },
      rollback_of_deployment_id: null,
      failure_phase: null,
      error_code: null,
      error_summary: null,
      log_tail: "started cleanly line-42",
      created_at: "2026-12-28T01:00:00Z",
      started_at: "2026-12-28T01:00:01Z",
      finished_at: "2026-12-28T01:00:05Z",
    };

    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url.startsWith("/api/v1/apps/akira/deployments?")) {
        return jsonResponse({ items: [dep], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      if (url === "/api/v1/deployments/dep-12345678") return jsonResponse(dep);
      if (url === "/api/v1/apps/akira/rollback" && init?.method === "POST") {
        rollbackBody = JSON.parse(String(init.body));
        return jsonResponse({ app_id: "akira", operation: "rollback", status: "queued", request_id: "r2", deployment_id: "dep-rb" }, 202);
      }
      if (url === "/api/v1/deployments/dep-rb") return jsonResponse({ ...dep, id: "dep-rb", action: "rollback", status: "succeeded" });
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=deployments");
    expect(await screen.findByText("deadbeefdead")).toBeInTheDocument();

    await user.click(screen.getByText("deadbeefdead"));
    expect(await screen.findByText("started cleanly line-42")).toBeInTheDocument();
    expect(screen.getByText("v2")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Rollback to this deployment" }));
    await user.click(screen.getByRole("button", { name: "Confirm rollback" }));
    await waitFor(() => {
      expect(rollbackBody).toEqual({ target_deployment_id: "dep-12345678" });
    });
  });

  it("Runtime tab renders containers and gracefully handles 503 AGENT_UNAVAILABLE", async () => {
    let down = false;
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url === "/api/v1/apps/akira/runtime") {
        if (down) return problemResponse(503, "AGENT_UNAVAILABLE", "Agent stopped.");
        return jsonResponse({
          app_id: "akira",
          desired_state: "running",
          actual_state: "running_healthy",
          deployment_id: "dep-1",
          source_rev: "a".repeat(40),
          containers: [
            {
              id: "abc123def456",
              name: "hub-akira-web-1",
              service: "web",
              state: "running",
              health_status: "healthy",
              restart_count: 1,
              image_ref: "lovshik-hub/akira/web:abc",
              image_digests: ["sha256:deadbeef"],
              is_entrypoint: true,
              networks: ["akira_internal", "hub_ingress"],
              named_volumes: ["akira_data"],
              started_at: "2026-12-28T01:00:00Z",
              exit_code: 0,
            },
          ],
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=runtime");
    expect(await screen.findByText("hub-akira-web-1")).toBeInTheDocument();
    expect(screen.getByText("hub_ingress")).toBeInTheDocument();

    down = true;
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Execution agent unavailable")).toBeInTheDocument();
  });

  it("Routes and Ports tabs submit updates and revocations", async () => {
    let routePut: unknown = null;
    let portPut: unknown = null;
    let portDeleted = false;

    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url.startsWith("/api/v1/routes?")) {
        return jsonResponse({ items: [], pagination: { limit: 200, next_cursor: null, has_more: false } });
      }
      if (url === "/api/v1/apps/akira/route" && init?.method === "PUT") {
        routePut = JSON.parse(String(init.body));
        return jsonResponse({
          id: "r1",
          app_row_id: "ar1",
          app_id: "akira",
          subdomain: "akira-web",
          hostname: "akira-web.localhost",
          upstream_service: "web",
          upstream_host: "hub-akira",
          internal_port: 8000,
          enabled: true,
          tls_mode: "internal",
          sync_status: "synced",
          snippet_sha256: null,
          last_synced_at: "2026-12-28T01:00:00Z",
          last_error: null,
          created_at: "2026-12-28T00:00:00Z",
          updated_at: "2026-12-28T01:00:00Z",
        });
      }
      if (url === "/api/v1/apps/akira/ports") {
        return jsonResponse([
          {
            port_name: "metrics",
            service: "web",
            container_port: 9090,
            protocol: "tcp",
            host_expose_requested: true,
            approval: portPut && !portDeleted
              ? {
                  id: "p1",
                  port_name: "metrics",
                  service: "web",
                  container_port: 9090,
                  protocol: "tcp",
                  host_port: 19090,
                  host_bind_ip: "127.0.0.1",
                  bind_scope: "loopback",
                  reason: "Debug metrics",
                  approved_by_user_id: "u-1",
                  created_at: "2026-12-28T00:00:00Z",
                  updated_at: "2026-12-28T00:00:00Z",
                }
              : null,
          },
        ]);
      }
      if (url === "/api/v1/apps/akira/ports/metrics/approval" && init?.method === "PUT") {
        portPut = JSON.parse(String(init.body));
        return jsonResponse({ id: "p1", ...(portPut as object), port_name: "metrics", service: "web", container_port: 9090, protocol: "tcp", approved_by_user_id: "u-1", created_at: "2026-12-28T00:00:00Z", updated_at: "2026-12-28T00:00:00Z" });
      }
      if (url === "/api/v1/apps/akira/ports/metrics/approval" && init?.method === "DELETE") {
        portDeleted = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=routes");
    await user.click(await screen.findByLabelText(/Enable Caddy ingress routing/i));
    const subInput = screen.getByLabelText(/Subdomain label/i);
    await user.clear(subInput);
    await user.type(subInput, "akira-web");
    await user.click(screen.getByRole("button", { name: "Save route" }));
    expect(await screen.findByText(/akira-web\.localhost/)).toBeInTheDocument();
    expect(routePut).toEqual({ enabled: true, subdomain: "akira-web" });

    // Switch to Ports tab
    await user.click(screen.getByRole("tab", { name: "Ports" }));
    expect(await screen.findByText("metrics")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Approve" }));
    const hostPortInput = screen.getByLabelText(/Host port/i);
    await user.clear(hostPortInput);
    await user.type(hostPortInput, "19090");
    await user.type(screen.getByLabelText(/Reason \(required\)/i), "Debug metrics");
    await user.click(screen.getByRole("button", { name: "Save approval" }));
    expect(await screen.findByText("127.0.0.1:19090")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Revoke" }));
    await user.click(screen.getByRole("button", { name: "Confirm revoke" }));
    await waitFor(() => expect(portDeleted).toBe(true));
  });

  it("Overrides tab shows diff, clamped/pending banners, handles 409, resets, and loads history", async () => {
    let putBody: unknown = null;
    let return409 = true;
    let resetCalled = false;

    const overridesView = {
      app_id: "akira",
      active_version: 1,
      active_override: {
        id: "ov-1",
        app_row_id: "ar-1",
        app_id: "akira",
        version: 1,
        overrides: { resources: { memory_mb: 2048 } },
        overrides_sha256: "f".repeat(64),
        changed_fields: ["resources.memory_mb"],
        reason: "Initial bump",
        created_by_user_id: "u-1",
        created_at: "2026-12-28T01:00:00Z",
        superseded_at: null,
      },
      pending_redeploy: true,
      clamped_fields: ["resources.memory_mb"],
      tier1_limits: {
        max_memory_mb: 1024,
        max_cpus: 2.0,
        deploy_health_timeout_max_s: 120,
        log_max_size_bytes: 52428800,
        log_max_file_max: 10,
      },
      effective: { memory_mb: 1024 },
      diff: [
        {
          field: "resources.memory_mb",
          manifest_value: 256,
          override_value: 2048,
          effective_value: 1024,
          source: "override",
          clamped: true,
        },
      ],
    };

    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url === "/api/v1/apps/akira/overrides" && (!init?.method || init.method === "GET")) {
        return jsonResponse(overridesView);
      }
      if (url === "/api/v1/apps/akira/overrides" && init?.method === "PUT") {
        putBody = JSON.parse(String(init.body));
        if (return409) {
          return409 = false;
          return problemResponse(409, "STATE_OR_LOCK_CONFLICT", "Override version conflict.");
        }
        return jsonResponse({ ...overridesView, active_version: 2 });
      }
      if (url.startsWith("/api/v1/apps/akira/overrides") && init?.method === "DELETE") {
        resetCalled = true;
        return new Response(null, { status: 204 });
      }
      if (url.startsWith("/api/v1/apps/akira/overrides/history?")) {
        return jsonResponse({
          items: [overridesView.active_override],
          pagination: { limit: 20, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=overrides");
    expect(await screen.findByText(/Saved overrides differ/i)).toBeInTheDocument();
    expect(screen.getByText(/clamped downward/i)).toBeInTheDocument();

    const memInput = screen.getByLabelText(/resources\.memory_mb/i);
    await user.clear(memInput);
    await user.type(memInput, "512");
    await user.type(screen.getByLabelText(/Reason \(required\)/i), "Lower mem");
    await user.click(screen.getByRole("button", { name: /Save Overrides/i }));

    expect(await screen.findByText(/Override version conflict/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reload latest" })).toBeInTheDocument();
    expect(putBody).toMatchObject({
      expected_version: 1,
      overrides: { resources: { memory_mb: 512 } },
      reason: "Lower mem",
    });

    const historyBtn = screen.getByRole("button", { name: /Version History/i });
    expect(historyBtn).toHaveAttribute("aria-expanded", "false");
    await user.click(historyBtn);
    expect(historyBtn).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("Initial bump")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Reset Overrides" }));
    await user.click(screen.getByRole("button", { name: "Confirm reset" }));
    await waitFor(() => expect(resetCalled).toBe(true));
  });

  it("Secrets tab is strictly write-only, clears password inputs, warns on missing_required, and avoids web storage", async () => {
    let upserted: unknown = null;
    let deletedKey = false;

    const initialView = {
      app_id: "akira",
      sops_configured: true,
      sops_available: true,
      age_key_ready: true,
      file_exists: false,
      required_secrets: ["DB_PASSWORD"],
      configured_keys: ["OPTIONAL_KEY"],
      missing_required: ["DB_PASSWORD"],
      extra_keys: ["OPTIONAL_KEY"],
      last_modified_at: null,
      pending_redeploy: false,
      secrets: [{ key: "OPTIONAL_KEY", is_required: false }],
    };

    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url === "/api/v1/apps/akira/secrets" && (!init?.method || init.method === "GET")) {
        return jsonResponse(initialView);
      }
      if (url === "/api/v1/apps/akira/secrets" && init?.method === "PUT") {
        upserted = JSON.parse(String(init.body));
        return jsonResponse({
          ...initialView,
          file_exists: true,
          configured_keys: ["DB_PASSWORD", "OPTIONAL_KEY"],
          missing_required: [],
          secrets: [
            { key: "DB_PASSWORD", is_required: true },
            { key: "OPTIONAL_KEY", is_required: false },
          ],
        });
      }
      if (url.startsWith("/api/v1/apps/akira/secrets/OPTIONAL_KEY") && init?.method === "DELETE") {
        deletedKey = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=secrets");
    // Missing required warning appears even when pending_redeploy is false
    expect(await screen.findByText(/Missing required secret\(s\)/i)).toBeInTheDocument();
    expect(screen.queryByText(/••••/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Add missing required keys" }));
    const valInput = screen.getByLabelText("Secret value 1") as HTMLInputElement;
    expect(valInput.type).toBe("password");
    await user.type(valInput, "ultra-secret-pw!");
    await user.type(screen.getByLabelText(/Reason \(required\)/i), "Seed DB password");
    await user.click(screen.getByRole("button", { name: "Save secrets" }));

    await waitFor(() => {
      expect(upserted).toEqual({
        secrets: { DB_PASSWORD: "ultra-secret-pw!" },
        reason: "Seed DB password",
      });
    });
    // Value cleared immediately after submit
    expect((screen.getByLabelText("Secret value 1") as HTMLInputElement).value).toBe("");

    await user.click(screen.getByRole("button", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(deletedKey).toBe(true));

    expect(lsSetSpy).not.toHaveBeenCalled();
    expect(ssSetSpy).not.toHaveBeenCalled();
  });

  it("renders 6 top-level workspace sections with aria-controls/tabpanel and Arrow/Home/End keyboard navigation", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url.startsWith("/api/v1/apps/akira/deployments?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      if (url === "/api/v1/apps/akira/runtime") {
        return jsonResponse({
          app_id: "akira",
          desired_state: "running",
          actual_state: "running_healthy",
          deployment_id: null,
          source_rev: null,
          containers: [],
        });
      }
      if (url === "/api/v1/apps/akira/metrics") {
        return jsonResponse({ app_id: "akira", collected_at: "2026-12-28T01:00:00Z", containers: [], warnings: [] });
      }
      if (url === "/api/v1/apps/akira/backup-hooks") {
        return jsonResponse({
          app_id: "akira",
          strategy: "none",
          backup_volumes: [],
          pre_backup_hook: null,
          active_approval: null,
          drift_detected: false,
          hook_validation_error: null,
        });
      }
      if (url.startsWith("/api/v1/backups?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      if (url.startsWith("/api/v1/backups/restores?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderAppDetail("/apps/akira");

    const tablist = await screen.findByRole("tablist", { name: "Application sections" });
    const tabs = within(tablist).getAllByRole("tab");
    expect(tabs).toHaveLength(6);
    expect(tabs.map((t) => t.textContent)).toEqual([
      "Overview",
      "Deployments",
      "Configuration",
      "Networking",
      "Logs",
      "Backups",
    ]);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(tabs[0]).toHaveAttribute("aria-controls", "workspace-panel-overview");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", "workspace-panel-overview");

    // Runtime is composed directly inside Overview (single mount, no separate Runtime tab).
    expect(await screen.findByText("Live Runtime Snapshot")).toBeInTheDocument();

    tabs[0].focus();
    await user.keyboard("{ArrowRight}");
    expect(tabs[1]).toHaveAttribute("aria-selected", "true");
    expect(tabs[1]).toHaveFocus();
    expect(await screen.findByText("No deployments yet")).toBeInTheDocument();

    await user.keyboard("{End}");
    expect(tabs[5]).toHaveAttribute("aria-selected", "true");
    expect(tabs[5]).toHaveTextContent("Backups");
    expect(tabs[5]).toHaveFocus();

    await user.keyboard("{Home}");
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(tabs[0]).toHaveFocus();

    await user.keyboard("{ArrowLeft}");
    expect(tabs[5]).toHaveAttribute("aria-selected", "true");
    expect(tabs[5]).toHaveFocus();
  });

  it("preserves all 9 legacy ?tab= deep-link identifiers and sub-tab keyboard switching", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url === "/api/v1/apps/akira") return jsonResponse(APP_DETAIL);
      if (url === "/api/v1/apps/akira/runtime") {
        return jsonResponse({ app_id: "akira", desired_state: "running", actual_state: "running_healthy", deployment_id: null, source_rev: null, containers: [] });
      }
      if (url === "/api/v1/apps/akira/metrics") {
        return jsonResponse({ app_id: "akira", collected_at: "2026-12-28T01:00:00Z", containers: [], warnings: [] });
      }
      if (url.startsWith("/api/v1/apps/akira/deployments?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      if (url === "/api/v1/apps/akira/overrides") {
        return jsonResponse({
          app_id: "akira", active_version: null, active_override: null, pending_redeploy: false, clamped_fields: [],
          tier1_limits: { max_memory_mb: 1024, max_cpus: 2, deploy_health_timeout_max_s: 120, log_max_size_bytes: 52428800, log_max_file_max: 10 },
          effective: {}, diff: [],
        });
      }
      if (url === "/api/v1/apps/akira/secrets") {
        return jsonResponse({
          app_id: "akira", sops_configured: true, sops_available: true, age_key_ready: true, file_exists: false,
          required_secrets: [], configured_keys: [], missing_required: [], extra_keys: [], last_modified_at: null, pending_redeploy: false, secrets: [],
        });
      }
      if (url.startsWith("/api/v1/routes?")) {
        return jsonResponse({ items: [], pagination: { limit: 200, next_cursor: null, has_more: false } });
      }
      if (url === "/api/v1/apps/akira/ports") return jsonResponse([]);
      if (url.startsWith("/api/v1/apps/akira/logs")) {
        return jsonResponse({ app_id: "akira", service: null, services: [], since: null, tail: 200, truncated: false, last_event_id: null, entries: [] });
      }
      if (url === "/api/v1/apps/akira/backup-hooks") {
        return jsonResponse({ app_id: "akira", strategy: "none", backup_volumes: [], pre_backup_hook: null, active_approval: null, drift_detected: false, hook_validation_error: null });
      }
      if (url.startsWith("/api/v1/backups?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      if (url.startsWith("/api/v1/backups/restores?")) {
        return jsonResponse({ items: [], pagination: { limit: 20, next_cursor: null, has_more: false } });
      }
      return jsonResponse({});
    });

    const cases: Array<[string, string, string]> = [
      ["overview", "Overview", "Lifecycle Controls"],
      ["runtime", "Overview", "Live Runtime Snapshot"],
      ["deployments", "Deployments", "No deployments yet"],
      ["overrides", "Configuration", "3-Tier Effective Diff"],
      ["secrets", "Configuration", "Secret Key Status (Write-Only)"],
      ["routes", "Networking", "Update Ingress Route"],
      ["ports", "Networking", "No ports declared"],
      ["logs", "Logs", "Historical"],
      ["backups", "Backups", "Backup Volumes"],
    ];

    for (const [tabParam, sectionLabel, expectedText] of cases) {
      const { unmount } = renderAppDetail(`/apps/akira?tab=${tabParam}`);
      const mainTablist = await screen.findByRole("tablist", { name: "Application sections" });
      expect(within(mainTablist).getByRole("tab", { name: sectionLabel })).toHaveAttribute("aria-selected", "true");
      expect(await screen.findByText(expectedText)).toBeInTheDocument();
      if (tabParam === "runtime") {
        expect(document.getElementById("runtime")).toHaveFocus();
      }
      unmount();
    }

    // Sub-tab keyboard switching inside Configuration (Overrides -> Secrets)
    const user = userEvent.setup();
    renderAppDetail("/apps/akira?tab=overrides");
    const cfgTabs = await screen.findByRole("tablist", { name: "Configuration sections" });
    const ovrTab = within(cfgTabs).getByRole("tab", { name: "Overrides" });
    const secTab = within(cfgTabs).getByRole("tab", { name: "Secrets" });
    ovrTab.focus();
    await user.keyboard("{ArrowRight}");
    expect(secTab).toHaveAttribute("aria-selected", "true");
    expect(secTab).toHaveFocus();
    expect(await screen.findByText("Secret Key Status (Write-Only)")).toBeInTheDocument();
  });
});
