export interface ErrorDetail {
  field: string;
  issue: string;
}

export interface ProblemDetails {
  type: string;
  title: string;
  status: number;
  detail: string;
  instance: string;
  code: string;
  request_id?: string | null;
  errors?: ErrorDetail[] | null;
}

export interface PaginationMeta {
  limit: number;
  next_cursor: string | null;
  has_more: boolean;
}

export interface CursorPage<T> {
  items: T[];
  pagination: PaginationMeta;
}

export interface AuthUser {
  id: string;
  username: string;
  role: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AuthSession {
  id: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
}

export interface LoginResponse {
  user: AuthUser;
  csrf_token: string;
  expires_at: string;
}

export interface AuthMeResponse {
  user: AuthUser;
  session: AuthSession;
  csrf_token: string;
}

export interface AppSummary {
  app_id: string;
  name: string;
  description: string | null;
  source_type: string;
  manifest_version: string;
  subdomain: string | null;
  routing_enabled: boolean;
  desired_state: string;
  actual_state: string;
  created_at: string;
  updated_at: string;
}

export interface AppDetail extends AppSummary {
  source_url: string;
  source_ref: string;
}

export interface RouteItem {
  id: string;
  app_row_id: string;
  app_id: string;
  subdomain: string;
  hostname: string;
  upstream_service: string;
  upstream_host: string;
  internal_port: number;
  enabled: boolean;
  tls_mode: string;
  sync_status: string;
  snippet_sha256: string | null;
  last_synced_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface RoutesSyncResponse {
  synced_count: number;
  error_count: number;
  results: Array<Record<string, unknown>>;
}

export interface AuditEvent {
  id: string;
  created_at: string;
  request_id: string | null;
  actor_id: string | null;
  actor_type: string;
  source_ip: string | null;
  action: string;
  target_type: string;
  target_id: string;
  outcome: string;
  details: Record<string, unknown>;
}

export interface LifecycleAcceptedResponse {
  app_id: string;
  operation: string;
  status: string;
  request_id: string;
  deployment_id?: string | null;
}

export interface PurgeRequest {
  confirm_app_id: string;
  confirm_destroy_volumes: boolean;
  remove_images: boolean;
  remove_project_dir: boolean;
  remove_secrets: boolean;
  reason: string;
}

export interface DeploymentSummary {
  id: string;
  app_id: string;
  action: string;
  status: string;
  trigger_actor_id: string;
  source_type: string;
  source_ref: string;
  source_revision: string | null;
  manifest_version: string;
  rollback_of_deployment_id: string | null;
  failure_phase: string | null;
  error_code: string | null;
  error_summary: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface DeploymentDetail extends DeploymentSummary {
  app_row_id: string;
  source_url: string;
  manifest_sha256: string;
  compose_sha256: string;
  override_sha256: string | null;
  effective_config: Record<string, unknown>;
  override_yaml: string | null;
  image_tags: Record<string, string> | unknown[];
  log_tail: string | null;
}

export interface RuntimeVolumeMount {
  name?: string;
  destination?: string;
  type?: string;
}

export interface RuntimeContainer {
  id: string;
  name: string;
  service: string;
  state: string;
  health_status: string;
  restart_count: number;
  image_ref: string | null;
  image_digests: string[];
  is_entrypoint: boolean;
  networks: string[];
  named_volumes: Array<string | RuntimeVolumeMount>;
  started_at: string | null;
  exit_code: number | null;
}

export interface AppRuntimeResponse {
  app_id: string;
  desired_state: string;
  actual_state: string;
  deployment_id: string | null;
  source_rev: string | null;
  containers: RuntimeContainer[];
}

export type PortBindScope = "loopback" | "lan" | "vpn" | "all_interfaces";

export interface PortApprovalRequest {
  host_port: number;
  host_bind_ip: string;
  bind_scope: PortBindScope;
  reason: string;
}

export interface PortApprovalResponse {
  id: string;
  port_name: string;
  service: string;
  container_port: number;
  protocol: string;
  host_port: number;
  host_bind_ip: string;
  bind_scope: PortBindScope;
  reason: string;
  approved_by_user_id: string;
  created_at: string;
  updated_at: string;
}

export interface DeclaredPortView {
  port_name: string;
  service: string;
  container_port: number;
  protocol: string;
  host_expose_requested: boolean;
  approval: PortApprovalResponse | null;
}

export interface Tier1LimitsView {
  max_memory_mb: number;
  max_cpus: number;
  deploy_health_timeout_max_s: number;
  log_max_size_bytes: number;
  log_max_file_max: number;
}

export interface EffectiveDiffRow {
  field: string;
  manifest_value: unknown;
  override_value: unknown;
  effective_value: unknown;
  source: "default" | "manifest" | "override";
  clamped: boolean;
}

export interface AppOverrideVersion {
  id: string;
  app_row_id: string;
  app_id: string;
  version: number;
  overrides: {
    resources?: { memory_mb?: number; cpus?: number };
    env?: Record<string, string | number | boolean>;
    logging?: { max_size?: string; max_file?: number };
    healthcheck?: { wait_timeout_s?: number; poll_interval_s?: number };
  };
  overrides_sha256: string;
  changed_fields: string[];
  reason: string;
  created_by_user_id: string;
  created_at: string;
  superseded_at: string | null;
}

export interface AppOverridesView {
  app_id: string;
  active_version: number | null;
  active_override: AppOverrideVersion | null;
  pending_redeploy: boolean;
  clamped_fields: string[];
  tier1_limits: Tier1LimitsView;
  effective: Record<string, unknown>;
  diff: EffectiveDiffRow[];
}

export interface OverridePutRequest {
  overrides: {
    resources?: { memory_mb?: number; cpus?: number };
    env?: Record<string, string | number | boolean>;
    logging?: { max_size?: string; max_file?: number };
    healthcheck?: { wait_timeout_s?: number; poll_interval_s?: number };
  };
  reason: string;
  expected_version?: number;
}

export interface SecretKeyStatus {
  key: string;
  is_required: boolean;
}

export interface AppSecretsView {
  app_id: string;
  sops_configured: boolean;
  sops_available: boolean;
  age_key_ready: boolean;
  file_exists: boolean;
  required_secrets: string[];
  configured_keys: string[];
  missing_required: string[];
  extra_keys: string[];
  last_modified_at: string | null;
  pending_redeploy: boolean;
  secrets: SecretKeyStatus[];
}

export interface SecretUpsertRequest {
  secrets: Record<string, string>;
  reason: string;
}

// --- M4 Observability Contracts ---

export interface LogEntry {
  id: string;
  timestamp: string;
  service: string;
  container_id: string;
  stream: "stdout" | "stderr";
  message: string;
  truncated: boolean;
}

export interface AppLogsResponse {
  app_id: string;
  service: string | null;
  services: string[];
  since: string | null;
  tail: number;
  truncated: boolean;
  last_event_id: string | null;
  entries: LogEntry[];
}

export interface DiskMountMetric {
  mount: string;
  total_bytes: number;
  used_bytes: number;
  available_bytes: number;
  used_percent: number;
  same_fs_as_root: boolean;
}

export interface HostMemoryMetric {
  total_bytes: number;
  available_bytes: number;
  used_bytes: number;
  swap_total_bytes: number;
  swap_used_bytes: number;
}

export interface HostTelemetry {
  cpu_percent: number | null;
  cpu_count: number;
  load_avg: number[];
  uptime_seconds: number | null;
  memory: HostMemoryMetric;
  disks: DiskMountMetric[];
}

export interface DockerStatus {
  reachable: boolean;
  version: string | null;
  api_version: string | null;
  compose_available: boolean;
  compose_version: string | null;
  cgroup_driver: string | null;
  cgroup_version: string | null;
  mem_limit_supported: boolean | null;
  swap_limit_supported: boolean | null;
  pids_limit_supported: boolean | null;
}

export interface CaddyStatus {
  reachable: boolean;
  status: string | null;
  uptime_seconds: number | null;
}

export interface ContainersSummary {
  total: number;
  running: number;
  stopped: number;
  unhealthy: number;
  restarting: number;
}

export interface MemoryBudget {
  mode: "warn" | "enforce";
  reserve_mb: number;
  total_mb: number;
  allocatable_mb: number;
  allocated_limits_mb: number;
  available_mb: number;
}

export interface TelemetryWarning {
  code: string;
  severity: "warning" | "critical";
  target: string;
  message: string;
}

export interface ContainerMetric {
  id: string;
  name: string;
  service: string;
  state: string;
  health_status: string;
  restart_count: number;
  oom_killed: boolean;
  exit_code: number | null;
  started_at: string | null;
  uptime_seconds: number | null;
  cpu_percent: number | null;
  cpu_limit_cores: number | null;
  mem_usage_bytes: number | null;
  mem_limit_bytes: number | null;
  mem_percent: number | null;
  pids_current: number | null;
  pids_limit: number | null;
  net_rx_bytes: number;
  net_tx_bytes: number;
}

export interface AppTelemetrySummary {
  app_id: string;
  containers: ContainerMetric[];
}

export interface SystemStatusResponse {
  status: "healthy" | "degraded";
  agent_reachable: boolean;
  collected_at: string;
  host: HostTelemetry | null;
  docker: DockerStatus;
  caddy: CaddyStatus;
  containers_summary: ContainersSummary;
  memory_budget: MemoryBudget;
  apps: AppTelemetrySummary[];
  warnings: TelemetryWarning[];
}

export interface AppMetricsResponse {
  app_id: string;
  collected_at: string;
  containers: ContainerMetric[];
  warnings: TelemetryWarning[];
}
