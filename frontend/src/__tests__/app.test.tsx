import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { AppRoutes, createQueryClient } from "../App";
import { AuthProvider } from "../auth/AuthContext";
import { THEME_STORAGE_KEY, ThemeProvider } from "../theme/ThemeContext";
import { apiFetch, HubProblemError } from "../api/client";

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function problemResponse(
  status: number,
  code: string,
  detail: string,
  errors?: Array<{ field: string; issue: string }>,
): Response {
  return new Response(
    JSON.stringify({
      type: `urn:lovshik-hub:problem:${code.toLowerCase()}`,
      title: code,
      status,
      detail,
      instance: "/api/v1/test",
      code,
      errors: errors ?? null,
    }),
    {
      status,
      headers: { "Content-Type": "application/problem+json" },
    },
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
  csrf_token: "csrf-from-me-1",
};

function renderApp(initialEntries: string[]) {
  const qc = createQueryClient();
  return render(
    <ThemeProvider>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={initialEntries}>
          <AuthProvider>
            <AppRoutes />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

describe("Lovshik Hub frontend M3-T3", () => {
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

  it("redirects unauthenticated users to /login and handles login without web storage", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me" && (!init?.method || init.method === "GET")) {
        if (fetchSpy.mock.calls.length === 1) {
          return problemResponse(401, "AUTH_REQUIRED", "Authentication required.");
        }
        return jsonResponse(ME_PAYLOAD);
      }
      if (url === "/api/v1/auth/login" && init?.method === "POST") {
        return jsonResponse({
          user: ME_PAYLOAD.user,
          csrf_token: "csrf-login",
          expires_at: ME_PAYLOAD.session.expires_at,
        });
      }
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/apps"]);

    expect(await screen.findByText("Administrator sign-in")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Username"), "admin");
    await user.type(screen.getByLabelText("Password"), "secret-pass");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("No applications registered")).toBeInTheDocument();
    expect(lsSetSpy).not.toHaveBeenCalled();
    expect(ssSetSpy).not.toHaveBeenCalled();
  });

  it("recovers CSRF token from /auth/me, sends it on mutations, and refreshes without replay on 403", async () => {
    let postAttempts = 0;
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") {
        return jsonResponse({
          ...ME_PAYLOAD,
          csrf_token: postAttempts > 0 ? "csrf-refreshed-2" : "csrf-from-me-1",
        });
      }
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      if (url === "/api/v1/routes/sync" && init?.method === "POST") {
        postAttempts += 1;
        const headers = new Headers(init.headers);
        expect(headers.get("X-CSRF-Token")).toBe("csrf-from-me-1");
        return problemResponse(403, "CSRF_VALIDATION_FAILED", "CSRF mismatch.");
      }
      return jsonResponse({});
    });

    renderApp(["/apps"]);
    expect(await screen.findByText("No applications registered")).toBeInTheDocument();

    await act(async () => {
      await expect(apiFetch("/api/v1/routes/sync", { method: "POST" })).rejects.toMatchObject({
        name: "HubProblemError",
        status: 403,
        code: "CSRF_VALIDATION_FAILED",
        detail: "Your security token was refreshed. Please retry your action.",
      });
    });
    // Must NEVER silently replay the mutated POST request.
    expect(postAttempts).toBe(1);
    expect(lsSetSpy).not.toHaveBeenCalled();
  });

  it("renders RegisterAppDrawer validation errors cleanly", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [
            {
              app_id: "akira",
              name: "Akira",
              description: "Primary app",
              source_type: "git",
              manifest_version: "1.0",
              subdomain: "akira",
              routing_enabled: true,
              desired_state: "running",
              actual_state: "running_healthy",
              created_at: "2026-12-28T00:00:00Z",
              updated_at: "2026-12-28T00:00:00Z",
            },
          ],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      if (url === "/api/v1/apps" && init?.method === "POST") {
        const headers = new Headers(init.headers);
        expect(headers.get("X-CSRF-Token")).toBe("csrf-from-me-1");
        return problemResponse(422, "MANIFEST_VALIDATION_FAILED", "Manifest rejected.", [
          { field: "manifest_yaml", issue: "Missing entrypoint_service." },
        ]);
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/apps"]);
    expect(await screen.findByText("Akira")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Register App" }));
    await user.type(screen.getByLabelText("hub-app.yaml"), "bad: yaml");
    await user.type(screen.getByLabelText("compose.yaml"), "services: {{}}");
    await user.click(screen.getByRole("button", { name: "Register app" }));

    expect(await screen.findByText("Manifest rejected.")).toBeInTheDocument();
    expect(screen.getByText(/Missing entrypoint_service/)).toBeInTheDocument();
  });

  it("renders RoutesPage reconcile action and AuditLogsPage filter + expandable details", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/routes?")) {
        return jsonResponse({
          items: [
            {
              id: "r-1",
              app_row_id: "ar-1",
              app_id: "akira",
              subdomain: "akira",
              hostname: "akira.localhost",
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
            },
          ],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      if (url === "/api/v1/routes/sync" && init?.method === "POST") {
        return jsonResponse({ synced_count: 1, error_count: 0, results: [] });
      }
      if (url.startsWith("/api/v1/audit-logs?")) {
        return jsonResponse({
          items: [
            {
              id: "evt-1",
              created_at: "2026-12-28T02:00:00Z",
              request_id: "req-1",
              actor_id: "u-1",
              actor_type: "admin",
              source_ip: "127.0.0.1",
              action: "app.deploy.succeeded",
              target_type: "app",
              target_id: "akira",
              outcome: "success",
              details: { deployment_id: "dep-99" },
            },
          ],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    const { unmount } = renderApp(["/routes"]);
    expect(await screen.findByText("akira.localhost")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reconcile Routes" }));
    expect(await screen.findByText(/1 synced, 0 errors/)).toBeInTheDocument();
    unmount();

    renderApp(["/audit-logs"]);
    expect(await screen.findByText("app.deploy.succeeded")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Expand details" }));
    expect(await screen.findByText(/"deployment_id": "dep-99"/)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Filter action"), "app.deploy.succeeded");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => {
      expect(
        fetchSpy.mock.calls.some((call) =>
          String(call[0]).includes("action=app.deploy.succeeded"),
        ),
      ).toBe(true);
    });
  });

  it("redirects to /login when an authenticated API call returns 401", async () => {
    let authed = true;
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") {
        return authed
          ? jsonResponse(ME_PAYLOAD)
          : problemResponse(401, "AUTH_REQUIRED", "Session expired.");
      }
      if (url.startsWith("/api/v1/apps?")) {
        authed = false;
        return problemResponse(401, "AUTH_REQUIRED", "Session expired.");
      }
      return jsonResponse({});
    });

    renderApp(["/apps"]);
    expect(await screen.findByText("Administrator sign-in")).toBeInTheDocument();
  });

  it("parses RFC 9457 error envelope into HubProblemError", async () => {
    fetchSpy.mockResolvedValueOnce(
      problemResponse(409, "DUPLICATE_APP_ID", "Slug already registered."),
    );
    await expect(apiFetch("/api/v1/apps")).rejects.toBeInstanceOf(HubProblemError);
  });

  it("opens AppShell mobile navigation drawer, traps Tab focus, closes on Escape, and restores focus", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/apps"]);
    expect(await screen.findByText("No applications registered")).toBeInTheDocument();

    const opener = screen.getByRole("button", { name: "Open navigation" });
    expect(opener).toHaveAttribute("aria-expanded", "false");
    await user.click(opener);
    expect(opener).toHaveAttribute("aria-expanded", "true");

    const drawer = await screen.findByRole("dialog", { name: "Navigation menu" });
    expect(drawer).toBeInTheDocument();
    const closeBtn = screen.getByRole("button", { name: "Close navigation" });
    expect(closeBtn).toHaveFocus();

    // Reverse Shift+Tab from the first focusable item wraps inside the drawer (never escapes).
    await user.tab({ shift: true });
    expect(drawer.contains(document.activeElement)).toBe(true);
    expect(closeBtn).not.toHaveFocus();

    // Forward Tab from the last focusable item wraps back to Close navigation.
    await user.tab();
    expect(closeBtn).toHaveFocus();

    // ThemeToggle is accessible inside the drawer sidebar footer as well.
    expect(drawer.querySelector('[role="radiogroup"][aria-label="Color theme"]')).toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "Navigation menu" })).not.toBeInTheDocument();
    });
    expect(opener).toHaveAttribute("aria-expanded", "false");
    expect(opener).toHaveFocus();
  });

  it("collapses and expands AppShell desktop sidebar in memory without writing extra localStorage keys", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/apps"]);
    expect(await screen.findByText("No applications registered")).toBeInTheDocument();

    const sidebar = screen.getByTestId("desktop-sidebar");
    expect(sidebar).toHaveAttribute("data-collapsed", "false");

    const collapseBtn = screen.getByRole("button", { name: "Collapse sidebar" });
    await user.click(collapseBtn);

    expect(sidebar).toHaveAttribute("data-collapsed", "true");
    const expandBtn = screen.getByRole("button", { name: "Expand sidebar" });
    expect(expandBtn).toHaveAttribute("aria-expanded", "false");
    // Navigation remains accessible by approved D4 labels and keeps original route URLs.
    expect(screen.getByRole("link", { name: "Apps" })).toHaveAttribute("href", "/apps");
    expect(screen.getByRole("link", { name: "Networking" })).toHaveAttribute("href", "/routes");
    expect(screen.getByRole("link", { name: "Audit Trail" })).toHaveAttribute("href", "/audit-logs");
    expect(screen.getByRole("link", { name: "System" })).toHaveAttribute("href", "/system");

    // Collapsed theme cycle button strictly uses hub_theme.
    const cycleBtn = screen.getByRole("button", { name: /Cycle theme/i });
    await user.click(cycleBtn);
    for (const [key] of lsSetSpy.mock.calls) {
      expect(key).toBe(THEME_STORAGE_KEY);
    }
    expect(ssSetSpy).not.toHaveBeenCalled();

    await user.click(expandBtn);
    expect(sidebar).toHaveAttribute("data-collapsed", "false");
    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("supports theme switching on LoginPage using only hub_theme in localStorage", async () => {
    window.localStorage.clear();
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") {
        return problemResponse(401, "AUTH_REQUIRED", "Authentication required.");
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/login"]);
    expect(await screen.findByText("Administrator sign-in")).toBeInTheDocument();

    const lightBtn = screen.getByRole("radio", { name: "Light" });
    const darkBtn = screen.getByRole("radio", { name: "Dark" });
    const systemBtn = screen.getByRole("radio", { name: "System" });

    await user.click(lightBtn);
    expect(lightBtn).toHaveAttribute("aria-checked", "true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");

    await user.click(darkBtn);
    expect(darkBtn).toHaveAttribute("aria-checked", "true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");

    await user.click(systemBtn);
    expect(systemBtn).toHaveAttribute("aria-checked", "true");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");

    for (const [key] of lsSetSpy.mock.calls) {
      expect(key).toBe(THEME_STORAGE_KEY);
    }
    expect(ssSetSpy).not.toHaveBeenCalled();
  });

  it("AppsOverviewPage shows honest pagination hint, filters, and fetch error state", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/apps?")) {
        return jsonResponse({
          items: [
            {
              app_id: "alpha",
              name: "Alpha",
              description: null,
              source_type: "git",
              manifest_version: "1.0",
              subdomain: "alpha",
              routing_enabled: true,
              desired_state: "running",
              actual_state: "running_healthy",
              created_at: "2026-12-28T00:00:00Z",
              updated_at: "2026-12-28T00:00:00Z",
            },
            {
              app_id: "beta",
              name: "Beta",
              description: null,
              source_type: "oci",
              manifest_version: "1.0",
              subdomain: null,
              routing_enabled: false,
              desired_state: "stopped",
              actual_state: "stopped",
              created_at: "2026-12-28T00:00:00Z",
              updated_at: "2026-12-28T00:00:00Z",
            },
          ],
          pagination: { limit: 50, next_cursor: "cur-2", has_more: true },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/apps"]);
    expect(await screen.findByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText(/Counts reflect loaded pages only/i)).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter by actual state"), "stopped");
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
    expect(screen.getByText("Beta")).toBeInTheDocument();
  });

  it("RoutesPage supports client-side filtering and expandable full error details", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/routes?")) {
        return jsonResponse({
          items: [
            {
              id: "r-ok",
              app_row_id: "ar-1",
              app_id: "alpha",
              subdomain: "alpha",
              hostname: "alpha.example.invalid",
              upstream_service: "web",
              upstream_host: "hub-alpha",
              internal_port: 8000,
              enabled: true,
              tls_mode: "acme",
              sync_status: "synced",
              snippet_sha256: null,
              last_synced_at: "2026-12-28T01:00:00Z",
              last_error: null,
              created_at: "2026-12-28T00:00:00Z",
              updated_at: "2026-12-28T01:00:00Z",
            },
            {
              id: "r-err",
              app_row_id: "ar-2",
              app_id: "beta",
              subdomain: "beta",
              hostname: "beta.example.invalid",
              upstream_service: "web",
              upstream_host: "hub-beta",
              internal_port: 3000,
              enabled: false,
              tls_mode: "internal",
              sync_status: "error",
              snippet_sha256: null,
              last_synced_at: "2026-12-28T01:00:00Z",
              last_error: "Caddy validation failed: duplicate host directive",
              created_at: "2026-12-28T00:00:00Z",
              updated_at: "2026-12-28T01:00:00Z",
            },
          ],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/routes"]);
    expect(await screen.findByText("alpha.example.invalid")).toBeInTheDocument();
    expect(screen.getByText("beta.example.invalid")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter by enabled state"), "disabled");
    expect(screen.queryByText("alpha.example.invalid")).not.toBeInTheDocument();
    const errBtn = screen.getByRole("button", { name: "View error for beta.example.invalid" });
    expect(errBtn).toHaveAttribute("aria-expanded", "false");
    await user.click(errBtn);
    expect(
      screen.getByRole("button", { name: "Hide error for beta.example.invalid" }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Full Sync Error — beta\.example\.invalid/)).toBeInTheDocument();
  });

  it("AuditLogsPage expand button exposes aria-expanded and toggles via keyboard", async () => {
    fetchSpy.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/me") return jsonResponse(ME_PAYLOAD);
      if (url.startsWith("/api/v1/audit-logs?")) {
        return jsonResponse({
          items: [
            {
              id: "evt-kb-1",
              created_at: "2026-12-28T02:00:00Z",
              request_id: "req-kb-1",
              actor_id: "u-1",
              actor_type: "admin",
              source_ip: "127.0.0.1",
              action: "route.sync",
              target_type: "route",
              target_id: "akira",
              outcome: "success",
              details: { synced: 1 },
            },
          ],
          pagination: { limit: 50, next_cursor: null, has_more: false },
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    renderApp(["/audit-logs"]);
    const toggleBtn = await screen.findByRole("button", { name: "Expand details" });
    expect(toggleBtn).toHaveAttribute("aria-expanded", "false");
    toggleBtn.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Collapse details" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("Event ID: evt-kb-1")).toBeInTheDocument();
    expect(screen.getByText("Request ID: req-kb-1")).toBeInTheDocument();
  });
});
