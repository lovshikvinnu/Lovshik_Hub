import { apiFetch } from "./client";
import type {
  AppBackupHooksResponse,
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
  BackupAsyncAcceptedResponse,
  BackupCheckRequest,
  BackupCreateRequest,
  BackupDispatchResponse,
  BackupHookApprovalResponse,
  BackupHookApproveRequest,
  BackupOffsiteCheckRequest,
  BackupOffsiteInitRequest,
  BackupOffsitePruneRequest,
  BackupOffsiteSyncRequest,
  BackupPruneRequest,
  BackupRepoStatusResponse,
  BackupResponse,
  BackupScheduleCreateRequest,
  BackupScheduleResponse,
  BackupScheduleUpdateRequest,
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
  RepoInitRequest,
  RepoInitResponse,
  RestoreJobResponse,
  RestoreRequest,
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

export interface BackupListFilters {
  layer?: string;
  app_id?: string;
  status?: string;
  trigger_type?: string;
  group_id?: string;
  repo_backend?: string;
  limit?: number;
  cursor?: string | null;
}

export interface RestoreListFilters {
  backup_id?: string;
  app_id?: string;
  mode?: string;
  status?: string;
  limit?: number;
  cursor?: string | null;
}

export const backupsApi = {
  getStatus: () => apiFetch<BackupRepoStatusResponse>("/api/v1/backups/status"),
  initRepo: (payload: RepoInitRequest) =>
    apiFetch<RepoInitResponse>("/api/v1/backups/repo/init", {
      method: "POST",
      body: payload,
    }),
  triggerBackup: (payload: BackupCreateRequest) =>
    apiFetch<BackupDispatchResponse>("/api/v1/backups", {
      method: "POST",
      body: payload,
    }),
  listBackups: (params: BackupListFilters = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 20));
    if (params.cursor) qs.set("cursor", params.cursor);
    if (params.layer) qs.set("layer", params.layer);
    if (params.app_id) qs.set("app_id", params.app_id);
    if (params.status) qs.set("status", params.status);
    if (params.trigger_type) qs.set("trigger_type", params.trigger_type);
    if (params.group_id) qs.set("group_id", params.group_id);
    if (params.repo_backend) qs.set("repo_backend", params.repo_backend);
    return apiFetch<CursorPage<BackupResponse>>(`/api/v1/backups?${qs.toString()}`);
  },
  getBackup: (backupId: string) =>
    apiFetch<BackupResponse>(`/api/v1/backups/${encodeURIComponent(backupId)}`),
  checkRepo: (payload: BackupCheckRequest) =>
    apiFetch<BackupAsyncAcceptedResponse>("/api/v1/backups/check", {
      method: "POST",
      body: payload,
    }),
  pruneBackups: (payload: BackupPruneRequest) =>
    apiFetch<BackupAsyncAcceptedResponse>("/api/v1/backups/prune", {
      method: "POST",
      body: payload,
    }),
  initOffsiteRepo: (payload: BackupOffsiteInitRequest) =>
    apiFetch<RepoInitResponse>("/api/v1/backups/offsite/init", {
      method: "POST",
      body: payload,
    }),
  syncOffsiteBackups: (payload: BackupOffsiteSyncRequest = {}) =>
    apiFetch<BackupAsyncAcceptedResponse>("/api/v1/backups/offsite/sync", {
      method: "POST",
      body: payload,
    }),
  checkOffsiteRepo: (payload: BackupOffsiteCheckRequest) =>
    apiFetch<BackupAsyncAcceptedResponse>("/api/v1/backups/offsite/check", {
      method: "POST",
      body: payload,
    }),
  pruneOffsiteBackups: (payload: BackupOffsitePruneRequest) =>
    apiFetch<BackupAsyncAcceptedResponse>("/api/v1/backups/offsite/prune", {
      method: "POST",
      body: payload,
    }),
  restoreBackup: (backupId: string, payload: RestoreRequest) =>
    apiFetch<RestoreJobResponse>(
      `/api/v1/backups/${encodeURIComponent(backupId)}/restore`,
      {
        method: "POST",
        body: payload,
      },
    ),
  listRestores: (params: RestoreListFilters = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 20));
    if (params.cursor) qs.set("cursor", params.cursor);
    if (params.backup_id) qs.set("backup_id", params.backup_id);
    if (params.app_id) qs.set("app_id", params.app_id);
    if (params.mode) qs.set("mode", params.mode);
    if (params.status) qs.set("status", params.status);
    return apiFetch<CursorPage<RestoreJobResponse>>(`/api/v1/backups/restores?${qs.toString()}`);
  },
  getRestore: (restoreJobId: string) =>
    apiFetch<RestoreJobResponse>(`/api/v1/backups/restores/${encodeURIComponent(restoreJobId)}`),
  listSchedules: (params: { limit?: number; cursor?: string | null } = {}) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 20));
    if (params.cursor) qs.set("cursor", params.cursor);
    return apiFetch<CursorPage<BackupScheduleResponse>>(
      `/api/v1/backups/schedules?${qs.toString()}`,
    );
  },
  createSchedule: (payload: BackupScheduleCreateRequest) =>
    apiFetch<BackupScheduleResponse>("/api/v1/backups/schedules", {
      method: "POST",
      body: payload,
    }),
  updateSchedule: (scheduleId: string, payload: BackupScheduleUpdateRequest) =>
    apiFetch<BackupScheduleResponse>(
      `/api/v1/backups/schedules/${encodeURIComponent(scheduleId)}`,
      {
        method: "PATCH",
        body: payload,
      },
    ),
  deleteSchedule: (scheduleId: string) =>
    apiFetch<void>(`/api/v1/backups/schedules/${encodeURIComponent(scheduleId)}`, {
      method: "DELETE",
    }),
  getAppBackupHooks: (appId: string) =>
    apiFetch<AppBackupHooksResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/backup-hooks`,
    ),
  approveAppBackupHook: (appId: string, payload: BackupHookApproveRequest) =>
    apiFetch<BackupHookApprovalResponse>(
      `/api/v1/apps/${encodeURIComponent(appId)}/backup-hooks/approve`,
      {
        method: "POST",
        body: payload,
      },
    ),
  revokeAppBackupHook: (appId: string, approvalId: string) =>
    apiFetch<void>(
      `/api/v1/apps/${encodeURIComponent(appId)}/backup-hooks/${encodeURIComponent(approvalId)}`,
      { method: "DELETE" },
    ),
};
