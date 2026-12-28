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
