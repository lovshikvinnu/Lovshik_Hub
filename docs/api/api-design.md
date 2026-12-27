# Lovshik Hub — REST API Design

> **Document Status:** Milestone 0 (Finalized M1 Implementation Baseline — `API-01`, `API-02`, `API-03`, `SEC-01`, `SEC-02` ACCEPTED)  
> **Backend Baseline:** FastAPI + Python 3.12 (`ADR-002 — ACCEPTED`)  
> **Last Updated:** 2026-12-19

---

## 1. Design Principles & Versioning

- **API Style:** Resource-oriented JSON REST API served by FastAPI (`ADR-002 — ACCEPTED`), with OpenAPI schema generation.
- **Versioning Strategy:** Explicit URI path prefix **`/api/v1`** for all control plane endpoints. Breaking contract changes introduce `/api/v2`.
- **Health Probe Endpoint:** Unversioned `GET /health` at the service root returning minimal non-sensitive status (`{"status": "ok"}`).
- **Scope Note (M1 Freeze):** M1 implements the backend foundation, cookie-authenticated single-admin endpoints, manifest/Compose static validation, application registry endpoints (`/api/v1/apps`), and audit log query foundation. Lifecycle, Docker, Caddy, secrets, SSE, and backup endpoints are implemented in M2–M5.

---

## 2. Authentication & Security Requirements (`SEC-01`, `SEC-02 — ACCEPTED`)

- **Default Protection:** All `/api/v1/*` endpoints require authentication by default, except `POST /api/v1/auth/login` (and unversioned `GET /health`).
- **No Public Setup Endpoint:** There is **no** public first-admin bootstrap endpoint; initial admin creation is CLI-only (`security-architecture.md`).
- **Browser Auth (`SEC-01 — ACCEPTED`):** Server-side sessions in SQLite with **`HttpOnly=true`**, **`SameSite=Lax`**, and **`Secure=true`** (in production) session cookies, **12-hour** absolute lifetime, and **30-minute** configurable idle timeout.
- **CSRF Protection:** All cookie-authenticated state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`, excluding `POST /api/v1/auth/login`) MUST supply a valid `X-CSRF-Token` header matching the active session.
- **Phased Auth (`SEC-02 — ACCEPTED`):**
  - **M1:** Single bootstrapped local admin account.
  - **M2+:** Multi-user RBAC (`viewer`, `operator`, `admin`) and scoped API tokens.
- **Mandatory Rules:**
  - Hub API must **never** expose arbitrary shell execution endpoints.
  - Every privileged operation must generate an audit event.
  - Unauthorized requests return RFC 9457 `401 Unauthorized`; insufficient privileges or CSRF failures return RFC 9457 `403 Forbidden`.

---

## 3. Resource Naming & Endpoints

All collections use plural lowercase nouns (`kebab-case` for multi-word paths):

### 3.1 Authentication & Access
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/v1/auth/login` | M1 | Public | Authenticate with Argon2id-verified credentials; issue `HttpOnly`, `SameSite=Lax`, `Secure` (prod) session cookie + one-time `csrf_token` |
| `POST` | `/api/v1/auth/logout` | M1 | Authenticated | Require valid session + `X-CSRF-Token`; revoke server-side session (`auth.logout`) and clear cookie |
| `GET` | `/api/v1/auth/me` | M1 | Authenticated | Return authenticated user profile (`id`, `username`, `role`, `is_active`, timestamps) and safe session metadata (`id`, `created_at`, `last_seen_at`, `expires_at`) without hashes or tokens |
| `GET` / `POST` / `DELETE` | `/api/v1/users`, `/api/v1/tokens` | M2 | `admin` | Multi-user RBAC and scoped CI token management *(deferred to M2)* |

#### M1 Authentication Contract Details (Implemented in T4)
- **Default-Deny Enforcement:** All HTTP endpoints (including unversioned paths, alternate HTTP methods, trailing-slash variants such as `POST /health` or `POST /api/v1/auth/login/`, and unknown routes) require an authenticated active admin session and return RFC 9457 `401 AUTH_REQUIRED` unless exact `POST /api/v1/auth/login` or exact `GET /health` (`{"status": "ok"}`).
- **`POST /api/v1/auth/login`:** Accepts `{"username": "...", "password": "..."}` (`extra="forbid"`). Returns HTTP `200` with `{"user": {...}, "csrf_token": "...", "expires_at": "..."}` and sets the `Settings.cookie_name` cookie (`HttpOnly`, `SameSite=Lax`, `Secure` in production, `path="/"`). Invalid usernames, wrong passwords, or inactive accounts all return generic RFC 9457 `401 AUTH_INVALID_CREDENTIALS` (`"Invalid username or password."`).
- **`POST /api/v1/auth/logout`:** Requires valid session cookie + `X-CSRF-Token` header (`403 CSRF_VALIDATION_FAILED` when missing/invalid). Revokes the session (`revoked_at`), records `auth.logout` atomically, deletes the cookie with matching attributes, and returns HTTP `200` (`{"status": "logged_out"}`).
- **`GET /api/v1/auth/me`:** Requires valid session cookie (no CSRF header on `GET`/`HEAD`), updates `last_seen_at` without extending `expires_at`, and returns `{"user": {...}, "session": {...}}`.

### 3.2 Application Registry & Overrides (`M1` Core + `M2` Overrides)
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/v1/apps` | M1 | `viewer` | Cursor-paginated list of registered apps ordered by `(created_at, id)` |
| `POST` | `/api/v1/apps` | M1 | `admin` | Statically validate `hub-app.yaml` + `compose.yaml` and register app (`REGISTERED`, not publicly exposed) |
| `GET` | `/api/v1/apps/{app_id}` | M1 | `viewer` | Fetch registered app metadata, manifest version, and configuration state |
| `PATCH` | `/api/v1/apps/{app_id}` | M1 / M2 | `admin` | Update registration metadata (M1) / validated operator overrides (M2, `ARC-03` precedence) |
| `DELETE` | `/api/v1/apps/{app_id}` | M1 / M3 | `admin` | **Unregister** app (`204 No Content`, non-destructive; preserves persistent volumes per `LC-03`; never invokes purge) |
| `POST` | `/api/v1/apps/{app_id}/purge` | M3 | `admin` | **Purge** app containers/volumes after separate explicit confirmation (`LC-03`) |

### 3.3 Application Lifecycle & Deployments (`M3`)
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/v1/apps/{app_id}/deploy` | M3 | `operator` | Dispatch structured deploy job to execution agent (`202 Accepted`) |
| `POST` | `/api/v1/apps/{app_id}/start` | M3 | `operator` | Start stopped stack via execution agent (`202 Accepted`) |
| `POST` | `/api/v1/apps/{app_id}/stop` | M3 | `operator` | Stop running stack via execution agent (`202 Accepted`) |
| `POST` | `/api/v1/apps/{app_id}/restart` | M3 | `operator` | Restart stack (`202 Accepted`) |
| `POST` | `/api/v1/apps/{app_id}/rollback` | M3 | `operator` | Explicit operator rollback to prior deployment record (`LC-01`, `202 Accepted`) |
| `GET` | `/api/v1/apps/{app_id}/deployments` | M3 | `viewer` | Cursor-paginated deployment history (source revision/digest, manifest version, config) |
| `GET` | `/api/v1/deployments/{deployment_id}` | M3 | `viewer` | Inspect deployment status and captured logs |

### 3.4 Secrets (`M2`), Routing & Observability (`M3`–`M4`), Backups & Audit (`M1`–`M5`)
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `GET` / `PUT` / `DELETE` | `/api/v1/apps/{app_id}/secrets` | M2 | `operator`/`admin` | Manage `SOPS + age` secret keys (write-only; never return plaintext) |
| `GET` / `POST` | `/api/v1/routes`, `/api/v1/routes/sync` | M3 | `viewer`/`admin` | View Caddy routes and sync validated Caddyfile snippets |
| `GET` | `/api/v1/apps/{app_id}/logs` | M4 | `viewer` | Fetch recent container logs |
| `GET` | `/api/v1/apps/{app_id}/logs/stream` | M4 | `viewer` | Live log streaming via **Server-Sent Events (`text/event-stream`)** (`API-01`) |
| `GET` | `/api/v1/system/status` | M4 | `viewer` | Host CPU/RAM/disk, Docker Engine & Caddy inspection status |
| `GET` / `POST` | `/api/v1/backups`, `/api/v1/backups/{id}/restore` | M5 | `viewer`/`operator`/`admin` | Restic backup and explicit restore operations (`BKP-01`, `BKP-02`) |
| `GET` | `/api/v1/audit-logs` | M1 | `viewer`/`admin` | Cursor-paginated immutable audit event query ordered by `(created_at, id)` |

---

## 4. Request, Response & Pagination Conventions (`API-01`, `API-02 — ACCEPTED`)

### 4.1 General Conventions
- **Media Types:** `application/json; charset=utf-8` for standard endpoints; `text/event-stream` for SSE (`API-01 — ACCEPTED`); `application/problem+json` for all `4xx`/`5xx` errors (`API-03 — ACCEPTED`).
- **Timestamps:** UTC ISO-8601 (`2026-12-19T13:30:00Z`).
- **Asynchronous Operations:** Lifecycle, backup, and restore mutations return `202 Accepted` with a job/deployment reference.

### 4.2 Cursor-Based Pagination (`API-02 — ACCEPTED`)
All collection endpoints (`GET /api/v1/apps`, `GET /api/v1/audit-logs`, `GET /api/v1/apps/{app_id}/deployments`, etc.) enforce deterministic **cursor-based pagination**:

- **Ordering:** Stable sort by **`(created_at, id)`** ascending (`created_at ASC, id ASC`).
- **Cursor Encoding:** Opaque **Base64URL** (unpadded or standard Base64URL) encoded `(created_at, id)` tuple.
- **Query Parameters:** `?cursor=<opaque_base64url>&limit=<int>`
  - **Default `limit`:** `50`
  - **Maximum `limit`:** `200` (requests with `limit < 1` or `limit > 200` are rejected with HTTP `400 Bad Request`)
- **Invalid Cursors:** Malformed, non-Base64URL, tampered, or undecodable `cursor` values are rejected with **HTTP `400 Bad Request`** (`code: "INVALID_CURSOR"`, `application/problem+json`).

Example response (`limit=50`, Base64URL-encoded `{"created_at":"2026-12-19T13:30:00Z","id":"2f4c1c8e-9b2a-4c3f-a8c6-1234567890ab"}`):
```json
{
  "items": [
    {
      "app_id": "akira",
      "name": "Akira",
      "description": null,
      "source_type": "git",
      "manifest_version": "1.0",
      "subdomain": "akira",
      "routing_enabled": false,
      "desired_state": "registered",
      "actual_state": "registered",
      "created_at": "2026-12-19T13:30:00Z",
      "updated_at": "2026-12-19T13:30:00Z"
    }
  ],
  "pagination": {
    "limit": 50,
    "next_cursor": "eyJjcmVhdGVkX2F0IjoiMjAyNi0xMi0xOVQxMzozMDowMFoiLCJpZCI6IjJmNGMxYzhlLTliMmEtNGMzZi1hOGM2LTEyMzQ1Njc4OTBhYiJ9",
    "has_more": true
  }
}
```

### 4.2.1 M1 Application Registry Contracts (`/api/v1/apps`)

- **Request (`POST /api/v1/apps`):** Accepts strictly `{"manifest_yaml": "<raw>", "compose_yaml": "<raw>"}` (`extra="forbid"`). Client-supplied `project_dir` or `projects_root` values are never accepted.
- **Filesystem Validation Boundary:** Hub resolves `candidate_dir = Path(settings.projects_root) / manifest.app.id` strictly on the server:
  - If `candidate_dir` exists on disk, it is verified inside `HUB_PROJECTS_ROOT` (rejecting escaping symlinks) and relative bind mounts are checked against it.
  - If `candidate_dir` does not exist on disk, named-volume and volume-less registrations succeed, while any relative bind mount is rejected (`422 COMPOSE_SECURITY_VIOLATION`).
- **Detail / Create / Patch Response (`201 Created` / `200 OK`):** Returns `app_id`, `name`, `description`, `source_type`, `source_url`, `source_ref`, `manifest_version`, `subdomain`, `routing_enabled` (`false` in M1), `desired_state`, `actual_state`, `created_at`, and `updated_at`. Raw YAML, secret material, session data, and host paths are never returned.
- **Metadata Update (`PATCH /api/v1/apps/{app_id}`):** M1 permits only `name` and/or `description` (at least one required, `extra="forbid"`), updating only those database columns while preserving `manifest_yaml` and `compose_yaml` as immutable registration-time snapshots.
- **Non-Destructive Unregister (`DELETE /api/v1/apps/{app_id}`):** Enforces lifecycle state guard (`registered` or `stopped` only; returns `409 STATE_OR_LOCK_CONFLICT` otherwise), marks `desired_state="unregistered"`, `actual_state="unregistered"`, `routing_enabled=false`, and `unregistered_at`, preserves historical DB/audit records, excludes the app from active registry queries, and returns `204 No Content`.

### 4.3 Live Log Streaming (`API-01 — ACCEPTED`)
- Implemented in **M4** using **Server-Sent Events (SSE)** over `GET /api/v1/apps/{app_id}/logs/stream` (`Content-Type: text/event-stream`), compatible with Caddy streaming and standard browser `EventSource`.
- **OPEN IMPLEMENTATION DETAIL (IMP-API-03 — M4):** SSE event names (`log`, `heartbeat`, `end`), heartbeat interval, and `Last-Event-ID` resume semantics.

---

## 5. Error Handling (`API-03 — ACCEPTED`: RFC 9457 Problem Details)

All `4xx` and `5xx` API errors conform to **RFC 9457 Problem Details** with media type **`application/problem+json`**.

### 5.1 Canonical Problem Type URI Namespace
All problem `type` URIs follow the canonical namespace:

`urn:lovshik-hub:problem:<error-slug>`

Using a host-independent URN namespace prevents environment-specific URL drift between WSL2 local development (`*.localhost`) and dedicated-server deployments.

### 5.2 Centralized Machine-Readable Error Code Registry

| `code` | HTTP Status | Problem `type` | Meaning |
| :--- | :---: | :--- | :--- |
| `INVALID_REQUEST` | `400` | `urn:lovshik-hub:problem:invalid-request` | Malformed JSON/YAML payload or invalid query parameter (e.g., `limit`) |
| `INVALID_CURSOR` | `400` | `urn:lovshik-hub:problem:invalid-cursor` | Malformed or undecodable pagination cursor |
| `AUTH_REQUIRED` | `401` | `urn:lovshik-hub:problem:auth-required` | Missing, expired, or revoked session cookie |
| `AUTH_INVALID_CREDENTIALS` | `401` | `urn:lovshik-hub:problem:auth-invalid-credentials` | Invalid username or password |
| `FORBIDDEN` | `403` | `urn:lovshik-hub:problem:forbidden` | Authenticated actor lacks permission for the operation |
| `CSRF_VALIDATION_FAILED` | `403` | `urn:lovshik-hub:problem:csrf-validation-failed` | Missing or invalid `X-CSRF-Token` header on state-changing request |
| `RESOURCE_NOT_FOUND` | `404` | `urn:lovshik-hub:problem:resource-not-found` | Target `app_id`, `deployment_id`, or `backup_id` does not exist |
| `DUPLICATE_APP_ID` | `409` | `urn:lovshik-hub:problem:duplicate-app-id` | Application ID or reserved subdomain already registered |
| `STATE_OR_LOCK_CONFLICT` | `409` | `urn:lovshik-hub:problem:state-or-lock-conflict` | Invalid state conflict (e.g., unregistering a running app) or concurrent lock held |
| `MANIFEST_VALIDATION_FAILED` | `422` | `urn:lovshik-hub:problem:manifest-validation-failed` | Schema, field type, duplicate YAML key, or literal secret check failed |
| `COMPOSE_SECURITY_VIOLATION` | `422` | `urn:lovshik-hub:problem:compose-security-violation` | Prohibited Compose privilege, host namespace, or disallowed mount/port detected |
| `UNSUPPORTED_SCHEMA_VERSION` | `422` | `urn:lovshik-hub:problem:unsupported-schema-version` | Manifest `schema_version` major version is unsupported |
| `PURGE_CONFIRMATION_REQUIRED` | `422` | `urn:lovshik-hub:problem:purge-confirmation-required` | Purge invoked without valid explicit confirmation |
| `AGENT_UNAVAILABLE` | `503` | `urn:lovshik-hub:problem:agent-unavailable` | Execution agent, Docker Engine, or Caddy unreachable (M3+) |
| `INTERNAL_ERROR` | `500` | `urn:lovshik-hub:problem:internal-error` | Unexpected internal server error |

### 5.3 Example Error Response (`Content-Type: application/problem+json`)
```json
{
  "type": "urn:lovshik-hub:problem:manifest-validation-failed",
  "title": "Manifest Validation Failed",
  "status": 422,
  "detail": "Application manifest failed schema and security validation.",
  "instance": "/api/v1/apps",
  "code": "MANIFEST_VALIDATION_FAILED",
  "request_id": "req_01JFM9X8K2",
  "errors": [
    {
      "field": "runtime.internal_port",
      "issue": "Must be between 1 and 65535."
    }
  ]
}
```
