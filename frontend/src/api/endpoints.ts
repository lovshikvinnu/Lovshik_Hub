import { apiFetch } from "./client";
import type {
  AppDetail,
  AppSummary,
  AuditEvent,
  AuthMeResponse,
  CursorPage,
  LoginResponse,
  RouteItem,
  RoutesSyncResponse,
} from "./types";

export const authApi = {
  me: () =>
    apiFetch<AuthMeResponse>("/api/v1/auth/me", {
      skipUnauthorizedHandler: true,
      skipCsrfRefresh: true,
    }),
  login: (username: string, password: string) =>
    apiFetch<LoginResponse>("/api/v1/auth/login", {
      method: "POST",
      body: { username, password },
      skipUnauthorizedHandler: true,
      skipCsrfRefresh: true,
    }),
  logout: () =>
    apiFetch<{ status: string }>("/api/v1/auth/logout", {
      method: "POST",
    }),
};

export const appsApi = {
  list: (params: { limit?: number; cursor?: string | null } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 50));
    if (params.cursor) qs.set("cursor", params.cursor);
    return apiFetch<CursorPage<AppSummary>>(`/api/v1/apps?${qs.toString()}`);
  },
  get: (appId: string) =>
    apiFetch<AppDetail>(`/api/v1/apps/${encodeURIComponent(appId)}`),
  register: (payload: { manifest_yaml: string; compose_yaml: string }) =>
    apiFetch<AppDetail>("/api/v1/apps", {
      method: "POST",
      body: payload,
    }),
};

export const routesApi = {
  list: (params: { limit?: number; cursor?: string | null } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 50));
    if (params.cursor) qs.set("cursor", params.cursor);
    return apiFetch<CursorPage<RouteItem>>(`/api/v1/routes?${qs.toString()}`);
  },
  syncAll: () =>
    apiFetch<RoutesSyncResponse>("/api/v1/routes/sync", {
      method: "POST",
    }),
};

export interface AuditFilters {
  action?: string;
  target_type?: string;
  target_id?: string;
  outcome?: string;
}

export const auditApi = {
  list: (
    params: AuditFilters & { limit?: number; cursor?: string | null } = {},
  ) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 50));
    if (params.cursor) qs.set("cursor", params.cursor);
    if (params.action) qs.set("action", params.action);
    if (params.target_type) qs.set("target_type", params.target_type);
    if (params.target_id) qs.set("target_id", params.target_id);
    if (params.outcome) qs.set("outcome", params.outcome);
    return apiFetch<CursorPage<AuditEvent>>(`/api/v1/audit-logs?${qs.toString()}`);
  },
};
