# Lovshik Hub — REST API Design

> **Document Status:** Milestone 0 (Reviewed & Updated Baseline — `API-01`, `API-02`, `API-03`, `SEC-01`, `SEC-02` ACCEPTED)  
> **Backend Baseline:** FastAPI + Python 3.12 (`ADR-002 — ACCEPTED`)  
> **Last Updated:** 2026-12-19

---

## 1. Design Principles & Versioning

- **API Style:** Resource-oriented JSON REST API served by FastAPI (`ADR-002 — ACCEPTED`), with OpenAPI schema generation.
- **Versioning Strategy:** Explicit URI path prefix **`/api/v1`** for all control plane endpoints. Breaking contract changes introduce `/api/v2`.
- **Health Probe Endpoint:** Unversioned `GET /health` at the service root returning minimal non-sensitive status (`{"status": "ok"}`).
- **Scope Note (M1 Freeze):** M1 implements the backend foundation, authentication bootstrap, manifest validation, application registry endpoints (`/api/v1/apps`), and audit log foundation. Lifecycle/Docker/Caddy/SSE/Backup endpoints are implemented in M2–M5.

---

## 2. Authentication & Security Requirements (`SEC-01`, `SEC-02 — ACCEPTED`)

- **Default Protection:** All `/api/v1/*` endpoints require authentication by default, except `POST /api/v1/auth/login` (and unversioned `GET /health`).
- **Browser Auth (`SEC-01 — ACCEPTED`):** `HttpOnly`, `Secure`, and `SameSite` session cookies.
- **Phased Auth (`SEC-02 — ACCEPTED`):**
  - **M1:** Single bootstrapped local admin account.
  - **M2+:** Multi-user RBAC (`viewer`, `operator`, `admin`) and scoped API tokens.
- **Mandatory Rules:**
  - Hub API must **never** expose arbitrary shell execution endpoints.
  - Every privileged operation must generate an audit event.
  - Unauthorized requests return `401 Unauthorized`; insufficient privileges return `403 Forbidden`.

---

## 3. Resource Naming & Endpoints

All collections use plural lowercase nouns (`kebab-case` for multi-word paths):

### 3.1 Authentication & Access
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/v1/auth/login` | M1 | Public | Authenticate and set `HttpOnly`/`Secure`/`SameSite` session cookie |
| `POST` | `/api/v1/auth/logout` | M1 | Authenticated | Invalidate active session and clear cookie |
| `GET` | `/api/v1/auth/me` | M1 | Authenticated | Return current authenticated identity |
| `GET` / `POST` / `DELETE` | `/api/v1/users`, `/api/v1/tokens` | M2 | `admin` | Multi-user RBAC and scoped CI token management |

### 3.2 Application Registry & Overrides (`M1` Core + `M2` Overrides)
| Method | Path | Target Milestone | Min Role (M2+) | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/v1/apps` | M1 | `viewer` | Cursor-paginated list of registered apps (`desired_state`, `actual_state`) |
| `POST` | `/api/v1/apps` | M1 | `admin` | Validate `hub-app.yaml` + contract rules and register app (`REGISTERED`, not publicly exposed) |
| `GET` | `/api/v1/apps/{app_id}` | M1 | `viewer` | Fetch registered app metadata, manifest version, and configuration state |
| `PATCH` | `/api/v1/apps/{app_id}` | M1 / M2 | `admin` | Update registration metadata / validated operator overrides (`ARC-03` precedence) |
| `DELETE` | `/api/v1/apps/{app_id}` | M1 / M3 | `admin` | **Unregister** app (removes Hub registration; preserves persistent volumes per `LC-03`) |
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
| `GET` | `/api/v1/audit-logs` | M1 | `viewer`/`admin` | Cursor-paginated immutable audit event query |

---

## 4. Request, Response & Pagination Conventions (`API-01`, `API-02 — ACCEPTED`)

### 4.1 General Conventions
- **Media Type:** `application/json; charset=utf-8` for standard endpoints; `text/event-stream` for SSE (`API-01 — ACCEPTED`); `application/problem+json` for errors (`API-03 — ACCEPTED`).
- **Timestamps:** UTC ISO-8601 (`2026-12-19T13:30:00Z`).
- **Asynchronous Operations:** Lifecycle, backup, and restore mutations return `202 Accepted` with a job/deployment reference.

### 4.2 Cursor-Based Pagination (`API-02 — ACCEPTED`)
All collection endpoints use **cursor-based pagination** (`?cursor=<opaque_token>&limit=<int>`):

```json
{
  "items": [
    {
      "id": "akira",
      "name": "Akira",
      "desired_state": "registered",
      "actual_state": "registered",
      "manifest_version": "1.0",
      "created_at": "2026-12-19T13:30:00Z",
      "updated_at": "2026-12-19T13:30:00Z"
    }
  ],
  "pagination": {
    "limit": 50,
    "next_cursor": "eyJjcmVhdGVkX2F0IjoiMjAyNi0xMi0xOVQxMzozMDowMFoiLCJpZCI6ImFraXJhIn0=",
    "has_more": false
  }
}
```

### 4.3 Live Log Streaming (`API-01 — ACCEPTED`)
- Implemented using **Server-Sent Events (SSE)** over `GET /api/v1/apps/{app_id}/logs/stream` (`Content-Type: text/event-stream`), compatible with Caddy streaming and standard browser `EventSource`.

---

## 5. Error Handling (`API-03 — ACCEPTED`: RFC 9457 Problem Details)

All `4xx` and `5xx` API errors conform to **RFC 9457 Problem Details** (`Content-Type: application/problem+json`):

```json
{
  "type": "https://lovshik-hub.local/problems/manifest-validation-failed",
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

### Standard HTTP Status Mapping
| HTTP Status | Meaning in Lovshik Hub |
| :--- | :--- |
| `400 Bad Request` | Malformed JSON/YAML syntax or invalid cursor/query parameter |
| `401 Unauthorized` | Missing, expired, or invalid session cookie or credentials |
| `403 Forbidden` | Authenticated actor lacks permission for the operation |
| `404 Not Found` | `app_id`, `deployment_id`, or `backup_id` not found |
| `409 Conflict` | Duplicate `app_id`/subdomain, or concurrent lifecycle lock already held |
| `422 Unprocessable Entity` | Valid syntax, but failed `hub-app.yaml` validation, security restriction, or state transition |
| `503 Service Unavailable` | Deployment agent, Docker Engine, or Caddy unreachable |

---

## 6. Open Implementation Details

- **OPEN IMPLEMENTATION DETAIL (IMP-API-01):** Exact opaque cursor encoding format (e.g., base64url `(sort_key, id)`), default `limit` (e.g., `50`), and max `limit` (e.g., `200`).
- **OPEN IMPLEMENTATION DETAIL (IMP-API-02):** Canonical `type` URI prefix for RFC 9457 problem documents and exact machine-readable `code` enum registry.
- **OPEN IMPLEMENTATION DETAIL (IMP-API-03):** SSE event names (`log`, `heartbeat`, `end`), heartbeat interval, and `Last-Event-ID` resume semantics.
