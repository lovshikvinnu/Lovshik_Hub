import { apiFetch } from "./client";
import type {
  AppDetail,
  AppLogsResponse,
  AppMetricsResponse,
  AppOverridesView,
  AppOverrideVersion,
  AppRuntimeResponse,
  AppSecretsView,
  AppSummary,
  AuditEvent,
  AuthMeResponse,
  CursorPage,
  DeclaredPortView,
  DeploymentDetail,
  DeploymentSummary,
  LifecycleAcceptedResponse,
  LoginResponse,
  OverridePutRequest,
  PortApprovalRequest,
  PortApprovalResponse,
  PurgeRequest,
  RouteItem,
  RoutesSyncResponse,
  SecretUpsertRequest,
  SystemStatusResponse,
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
  unregister: (appId: string) =>
    apiFetch<void>(`/api/v1/apps/${encodeURIComponent(appId)}`, {
      method: "DELETE",
    }),
};

export const deploymentsApi = {
  deploy: (appId: string, payload?: { source_ref?: string }) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/deploy`,
      {
        method: "POST",
        body: payload && payload.source_ref ? payload : undefined,
      },
    ),
  start: (appId: string) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/start`,
      { method: "POST" },
    ),
  stop: (appId: string) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/stop`,
      { method: "POST" },
    ),
  restart: (appId: string) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/restart`,
      { method: "POST" },
    ),
  rollback: (appId: string, targetDeploymentId: string) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/rollback`,
      {
        method: "POST",
        body: { target_deployment_id: targetDeploymentId },
      },
    ),
  purge: (appId: string, payload: PurgeRequest) =>
    apiFetch<LifecycleAcceptedResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/purge`,
      {
        method: "POST",
        body: payload,
      },
    ),
  list: (appId: string, params: { limit?: number; cursor?: string | null } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 20));
    if (params.cursor) qs.set("cursor", params.cursor);
    return apiFetch<CursorPage<DeploymentSummary>>(
      `/api/v1/apps/${encodeURIComponent(appId)}/deployments?${qs.toString()}`,
    );
  },
  get: (deploymentId: string) =>
    apiFetch<DeploymentDetail>(`/api/v1/deployments/${encodeURIComponent(deploymentId)}`),
};

export const runtimeApi = {
  get: (appId: string) =>
    apiFetch<AppRuntimeResponse>(`/api/v1/apps/${encodeURIComponent(appId)}/runtime`),
};

export const portsApi = {
  list: (appId: string) =>
    apiFetch<DeclaredPortView[]>(`/api/v1/apps/${encodeURIComponent(appId)}/ports`),
  upsertApproval: (appId: string, portName: string, payload: PortApprovalRequest) =>
    apiFetch<PortApprovalResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/ports/${encodeURIComponent(portName)}/approval`,
      {
        method: "PUT",
        body: payload,
      },
    ),
  revokeApproval: (appId: string, portName: string) =>
    apiFetch<void>(
      `/api/v1/apps/${encodeURIComponent(appId)}/ports/${encodeURIComponent(portName)}/approval`,
      { method: "DELETE" },
    ),
};

export const overridesApi = {
  get: (appId: string) =>
    apiFetch<AppOverridesView>(`/api/v1/apps/${encodeURIComponent(appId)}/overrides`),
  put: (appId: string, payload: OverridePutRequest) =>
    apiFetch<AppOverridesView>(`/api/v1/apps/${encodeURIComponent(appId)}/overrides`, {
      method: "PUT",
      body: payload,
    }),
  reset: (appId: string, reason?: string) => {
    const qs = new URLSearchParams();
    if (reason && reason.trim()) qs.set("reason", reason.trim());
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<void>(
      `/api/v1/apps/${encodeURIComponent(appId)}/overrides${suffix}`,
      { method: "DELETE" },
    );
  },
  history: (appId: string, params: { limit?: number; cursor?: string | null } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 20));
    if (params.cursor) qs.set("cursor", params.cursor);
    return apiFetch<CursorPage<AppOverrideVersion>>(
      `/api/v1/apps/${encodeURIComponent(appId)}/overrides/history?${qs.toString()}`,
    );
  },
};

export const secretsApi = {
  get: (appId: string) =>
    apiFetch<AppSecretsView>(`/api/v1/apps/${encodeURIComponent(appId)}/secrets`),
  upsert: (appId: string, payload: SecretUpsertRequest) =>
    apiFetch<AppSecretsView>(`/api/v1/apps/${encodeURIComponent(appId)}/secrets`, {
      method: "PUT",
      body: payload,
    }),
  remove: (appId: string, keyName: string, reason?: string) => {
    const qs = new URLSearchParams();
    if (reason && reason.trim()) qs.set("reason", reason.trim());
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<void>(
      `/api/v1/apps/${encodeURIComponent(appId)}/secrets/${encodeURIComponent(keyName)}${suffix}`,
      { method: "DELETE" },
    );
  },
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
  updateForApp: (appId: string, payload: { enabled: boolean; subdomain?: string }) =>
    apiFetch<RouteItem>(`/api/v1/apps/${encodeURIComponent(appId)}/route`, {
      method: "PUT",
      body: payload,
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

export interface LogsQueryParams {
  service?: string;
  tail?: number;
  since?: string;
  stream?: "all" | "stdout" | "stderr";
}

export const observabilityApi = {
  getSystemStatus: () =>
    apiFetch<SystemStatusResponse>("/api/v1/system/status"),
  getAppMetrics: (appId: string) =>
    apiFetch<AppMetricsResponse>(`/api/v1/apps/${encodeURIComponent(appId)}/metrics`),
  getAppLogs: (appId: string, params: LogsQueryParams = {}) => {
    const qs = new URLSearchParams();
    if (params.service) qs.set("service", params.service);
    if (params.tail !== undefined) qs.set("tail", String(params.tail));
    if (params.since) qs.set("since", params.since);
    if (params.stream && params.stream !== "all") qs.set("stream", params.stream);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<AppLogsResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/logs${suffix}`,
    );
  },
  buildLogsStreamUrl: (appId: string, params: LogsQueryParams = {}) => {
    const qs = new URLSearchParams();
    if (params.service) qs.set("service", params.service);
    if (params.tail !== undefined) qs.set("tail", String(params.tail));
    if (params.since) qs.set("since", params.since);
    if (params.stream && params.stream !== "all") qs.set("stream", params.stream);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return `/api/v1/apps/${encodeURIComponent(appId)}/logs/stream${suffix}`;
  },
};
