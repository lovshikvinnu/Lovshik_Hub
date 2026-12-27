# Lovshik Hub — Security Architecture

> **Document Status:** Milestone 0 (Finalized M1 Implementation Baseline — `SEC-01` through `SEC-06` ACCEPTED; `ADR-009` ACCEPTED)  
> **Last Updated:** 2026-12-19

---

## 1. Security Posture & Mandatory Rules

Lovshik Hub's control plane manages containers, ingress routing, encrypted secrets, and backups. Compromise of the Hub control plane risks all hosted applications (**Akira**, **Tymora**, **FieldSense**) and host resources.

### Mandatory Security Rules
1. **No Arbitrary Shell Execution:** Hub API must not expose arbitrary shell execution.
2. **Structured Agent Operations Only:** The deployment agent must accept validated structured operations only.
3. **Restricted Docker Boundary:** Docker access must be restricted to the execution boundary (the deployment agent).
4. **Local Unix Socket IPC:** The deployment agent must communicate through a local-only Unix socket with restrictive permissions.
5. **Non-Overridable Security Restrictions:** Hub-enforced security restrictions sit at the top of configuration precedence (`ARC-03`) and cannot be overridden by app manifests or ordinary operator configuration.
6. **No Auto-Public Exposure:** Applications must never become publicly accessible automatically upon registration.
7. **Mandatory Audit Trail:** Every privileged operation must produce an audit event.

---

## 2. Authentication & Session Baseline (`SEC-01`, `SEC-02`, `SEC-03 — ACCEPTED`)

### 2.1 Browser / Operator Authentication (`SEC-01 — ACCEPTED`)
Browser authentication uses **server-side session records** stored in SQLite (`sessions` table) paired with hardened session cookies and CSRF protection:

| Control | Baseline Specification |
| :--- | :--- |
| **Cookie Flags** | `HttpOnly=true`, `SameSite=Lax`, `Secure=true` in production (`path=/`, cookie name from `Settings.cookie_name`) |
| **Session Store** | Server-side session records in SQLite (`sessions` table storing SHA-256 hashes of opaque 256-bit URL-safe session and CSRF tokens; raw session token never stored or returned in JSON) |
| **Absolute Lifetime** | **12 hours** (`43200` seconds) maximum from login; non-extendable by activity |
| **Idle Timeout** | **30 minutes** (`1800` seconds) configurable idle expiration (`last_seen_at` sliding check updated on valid authenticated requests) |
| **Password Hashing & Policy** | **Argon2id** (`argon2-cffi` defaults); 12–128 characters, non-empty/non-whitespace, no NUL bytes, no silent truncation; constant-time verification with dummy-hash timing equalization |
| **CSRF Protection** | Required via `X-CSRF-Token` header on all cookie-authenticated state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`, excluding `POST /api/v1/auth/login`); hashed with SHA-256 and verified via `hmac.compare_digest` |
| **Session Invalidation** | Logout revokes the active session (`revoked_at`) and clears the cookie with matching attributes; password rotation revokes **all** unrevoked sessions for the account |
| **Default-Deny Policy** | Centralized `ApiV1AuthMiddleware` + `/api/v1` router dependency require an active admin session for all HTTP endpoints (including unversioned paths, unknown routes, alternate methods, and trailing-slash variants), except exact `POST /api/v1/auth/login` and exact `GET /health` |

### 2.2 Local Development `Secure` Cookie Strategy
- **`Secure=true` is mandatory in production** and must never be silently disabled in production deployments.
- For **local WSL2 development and automated tests**:
  - Modern browsers treat `http://localhost` and `http://*.localhost` as potentially trustworthy origins for `Secure` cookies, and FastAPI automated test clients can simulate HTTPS (`base_url="https://testserver"`).
  - If plain HTTP testing on non-HTTPS local loopback is needed during development, any relaxation of `Secure` MUST require an explicit, non-default development-only setting (e.g., `HUB_ENV=development` paired with explicit `HUB_COOKIE_SECURE=false`) that is **rejected at startup** when `HUB_ENV=production`.

### 2.3 Phased Auth & RBAC Rollout (`SEC-02 — ACCEPTED`)
- **Milestone 1:** **Single local admin bootstrap** via CLI only (`Section 3`). There is **no publicly accessible first-admin setup endpoint**.
- **Milestone 2:** **Multi-user RBAC** (`viewer`, `operator`, `admin`) and scoped API tokens for CI/automation.

### 2.4 Managed App Authentication (`SEC-03 — ACCEPTED`)
- **Centralized ForwardAuth / SSO is deferred.** Managed applications continue to handle their own authentication until a future milestone introduces optional Caddy `forward_auth`.

---

## 3. M1 Admin Bootstrap Contract (CLI-Only)

The initial admin account is provisioned exclusively via a local CLI command independent of any future React dashboard:

### 3.1 Commands & Arguments
- **Initial Bootstrap:**
  `python -m hub.cli admin bootstrap --username <username>`
- **Password Rotation:**
  `python -m hub.cli admin rotate-password --username <username>`

### 3.2 Behavioral Rules
1. **Interactive Secret Input:** Both commands prompt interactively for the password and confirmation using masked terminal input (`getpass`). Plaintext `--password` CLI flags are **rejected** by `argparse` so credentials never appear in shell history, process lists, or logs.
2. **No Default Credentials & Password Policy:** Lovshik Hub ships with zero built-in/default username or password. Passwords must be 12–128 characters, non-empty/non-whitespace, free of NUL bytes, and are never silently truncated; usernames must match `^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$`.
3. **Argon2id Hashing:** Passwords are validated for minimum policy requirements and hashed with **Argon2id** (`argon2-cffi` defaults) before storage.
4. **First-Admin-Only Creation (`bootstrap`):**
   - Succeeds **only when zero admin users exist** in the database (enforced by application check and `uq_users_single_admin_m1`).
   - If an admin account already exists, `bootstrap` exits with status `1` and refuses to create or overwrite an account, directing the operator to `rotate-password`.
5. **Password Rotation (`rotate-password`):**
   - Verifies the target admin account exists and is active, hashes the new password with **Argon2id**, updates `password_hash` and `updated_at`, and **immediately revokes all existing unrevoked sessions** (`revoked_at`) in the same atomic transaction.
6. **Audit Events:** Both `bootstrap` and `rotate-password` emit immutable audit events (`auth.admin.bootstrapped`, `auth.admin.password_rotated`) atomically with `actor_type="cli"`, `actor_id="local-cli"`, `source_ip=None`, `request_id=None`, without logging credential material.

### 3.3 M1 Login & Logout Audit Actions (`hub/auth/`)
- `auth.login.success`: Recorded atomically in the login transaction (`actor_type="admin"`, `actor_id=<user.id>`, `target_type="user"`, `target_id=<user.id>`, ASGI peer `source_ip` without trusting `X-Forwarded-For`).
- `auth.login.failed`: Recorded via `record_failure_event()` in an independent audit transaction (`actor_type="anonymous"`, `actor_id=None`, `target_type="user"`, `target_id="authentication"`, generic `details={"reason":"invalid_credentials"}` with zero submitted username/password leakage).
- `auth.logout`: Recorded atomically with session `revoked_at` update (`actor_type="admin"`, `actor_id=<user.id>`, `target_type="session"`, `target_id=<session.id>`).

---

## 4. Authorization (`SEC-02 — ACCEPTED`)

- **M1:** Single bootstrapped `admin` identity; all `/api/v1/*` management endpoints require a valid authenticated session (plus CSRF token on state-changing requests). Unauthenticated requests fail with RFC 9457 `401 Unauthorized`.
- **M2+ RBAC Matrix:**

| Role | View Apps/Logs/Health | Trigger Deploy / Start / Stop / Backup | Register / Update Overrides / Secrets / Purge / Users |
| :--- | :---: | :---: | :---: |
| **`viewer`** | Yes (non-secret) | No | No |
| **`operator`** | Yes | Yes | No (cannot read or mutate plaintext secrets) |
| **`admin`** | Yes | Yes | Yes |

- **Purge Authorization:** `Purge` (`POST /api/v1/apps/{app_id}/purge`) is separately authorized (`admin` only + explicit confirmation) and separately audited; `Unregister` never implicitly triggers `Purge`.
- **Owner-Approved Overrides (`ARC-03`, `ARC-02`):** Security-sensitive configuration such as host TCP/UDP port exposure or elevated operator overrides requires explicit owner/admin approval and cannot weaken Hub security restrictions.

---

## 5. Docker & Execution Boundary (`SEC-04 — ACCEPTED`, Mandatory Rules 4–7)

*(Scheduled for M3 implementation; enforced structurally in M1 manifest/Compose static checks.)*

1. **Separated Processes (`SEC-04 — ACCEPTED`):**
   - **Hub API (`FastAPI`):** Handles HTTP requests, authentication, manifest validation, SQLite state, and audit logging. It does **not** mount or connect to `/var/run/docker.sock`.
   - **Deployment Execution Agent:** Separate local worker process with exclusive access to the Docker boundary (Docker Compose CLI for lifecycle, Docker SDK for inspection) and Caddy reload/Restic operations.
2. **Local-Only Unix Socket IPC:**
   - Hub API communicates with the deployment agent exclusively over a **local-only Unix domain socket** with restrictive filesystem permissions (never bound to TCP).
3. **Validated Structured Operations Only:**
   - The agent exposes a fixed set of typed operations (`deploy_stack`, `stop_stack`, `inspect_stack`, `stream_logs`, `sync_caddy_route`, `run_backup`, `run_pre_backup_hook`, `purge_stack`) with strict schema validation—no shell interpolation (`shell=False`) and no arbitrary host command execution.
   - The Hub API MUST NEVER expose a generic Docker `exec` or arbitrary command execution endpoint.
   - **M5 Backup Hook Safeguards:** Manifest-declared `pre_backup_hook` operations (`M5`) require explicit owner approval during onboarding/configuration, are validated by the execution agent against a restricted schema and approved executable/argument policy (never accepting host commands, shell strings, or unrestricted arguments), execute solely inside the target app container via `run_pre_backup_hook` with `shell=False`, enforce execution timeouts, output limits, and failure handling, and generate audit events.
4. **App Container Restrictions (Enforced statically in M1 & at runtime in M3):**
   - Forbidden: `privileged: true`, any `network_mode` field (`M1` deny-all; networking via `networks` only), `pid: host`, `ipc: host`, any `cap_add` field (`M1` deny-all policy), `devices` passthrough, and mounting `/var/run/docker.sock`, `/run/docker.sock`, Hub runtime sockets, or sensitive host system paths.
   - Volume boundary (`M1` static policy): Only declared top-level named Docker volumes and relative bind mounts whose resolved source remains strictly inside the registered application project directory are permitted; absolute host paths, `..`/symlink escapes, and anonymous or ambiguous mounts are rejected (`422 COMPOSE_SECURITY_VIOLATION`).
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-03 — M3):** Exact Unix socket path, OS user/group separation between Hub API and deployment agent, and structured IPC message framing/protocol over the socket.

---

## 6. Secret Management (`SEC-05 — ACCEPTED`)

*(Scheduled for M2 implementation; M1 rejects literal secrets in manifests and Compose definitions.)*

- **Encryption Stack:** **`SOPS` + `age`** for encrypted configuration secrets.
- **Key Custody Rule:** **`age` private keys MUST remain strictly outside Git** (and outside `projects/` and `docs/`), stored in a protected host location with restrictive file permissions (`0600`).
- **Repository Hygiene:** `.gitignore` excludes `.env*`, `data/`, plaintext secret files, and `age` private keys. Manifests (`hub-app.yaml`) declare secret key names only.
- **Log Redaction:** Secrets must never appear in API responses, SSE log streams, or audit records.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-04 — M2):** Exact `age` key location on host/server, SOPS file directory layout under `config/`, and ephemeral env/secret delivery mechanism into `docker compose`.

---

## 7. Network Exposure (`SEC-06 — ACCEPTED`)

- **Admin Interface Exposure (`SEC-06 — ACCEPTED`):** Lovshik Hub's management dashboard and administrative API are accessible **only through private VPN / SSH access (or localhost in WSL2 dev)**—**not** exposed to the public internet in the initial release.
- **Application Registration Rule:** Registering an application never makes it publicly accessible automatically.
- **Container Network Segmentation (`ADR-008 — ACCEPTED`):**
  - App databases and internal services remain on `<app_id>_internal` bridge networks with no host bindings.
  - Only explicitly routed HTTP app containers attach to `hub_ingress`.
  - Declared non-HTTP TCP/UDP ports (`ARC-02`) remain closed unless explicitly authorized via owner-approved configuration.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-05 — M7):** Exact firewall (`ufw`/`nftables`) and Caddy bind/allowlist configuration for restricting admin routes to VPN/SSH-tunnel interfaces on the dedicated server.

---

## 8. Audit Logging (Mandatory Rule 8)

Every privileged and state-mutating administrative operation MUST produce an immutable audit event in SQLite (`audit_events`) — established as a foundational component in **M1**:

### Required Audit Fields
- `event_id` (UUID/ULID)
- `timestamp` (UTC ISO-8601)
- `actor_id` & `actor_type` (`admin`, `user`, `api_token`, `cli`, `system`, `anonymous`) — identifies who initiated the operation (`actor_id` is `NULL` when `actor_type == 'anonymous'` and non-empty for all other actor types)
- `source_ip` (nullable client IP from the ASGI connection for HTTP events; CLI events use `source_ip=None` — do not fabricate an IP address)
- `request_id` (nullable HTTP correlation ID propagated via `X-Request-ID`, separate from actor identity and `source_ip`; `None` outside HTTP requests such as CLI operations)
- `action` (e.g., `auth.admin.bootstrapped`, `auth.admin.password_rotated`, `auth.login.success`, `auth.login.failed`, `auth.logout`, `app.register`, `app.update`, `app.unregister`, `app.purge`, `app.override.update`, `app.deploy`, `app.stop`, `secret.updated`, `backup.created`, `backup.restored`)
- `target_type` & `target_id`
- `outcome` (`success`, `failure`, `denied`)
- `details` (sanitized JSON metadata — zero secret values)

### Audit Integrity Rules
- Audit records are append-only via the API (no `PUT`/`PATCH`/`DELETE` endpoints on audit events).
- Protected at both the ORM layer (`hub/db/guards.py` `before_flush` guard) and the SQLite database layer (`trg_audit_events_prevent_update`, `trg_audit_events_prevent_delete`, and per-connection `PRAGMA recursive_triggers=ON`).
- Included in Layer 1 Hub backups (`BKP-01`, `ADR-010`).

### Audit Writer Service & Responsibilities (`hub/audit/`)
- Validates required fields (`action`, `target_type`, `target_id`), `AuditOutcome` (`success`, `failure`, `denied`), and `AuditActorType` (`admin`, `user`, `api_token`, `cli`, `system`, `anonymous`).
- Enforces the actor consistency invariant: `actor_id` MUST be `NULL` when `actor_type == 'anonymous'` and non-empty (`<= 64` chars) for all other actor types.
- Generates UUIDv4 event IDs (`id`), timezone-aware UTC timestamps (`created_at`), and keeps network peer `source_ip`, actor identity (`actor_type`/`actor_id`), and HTTP correlation `request_id` cleanly separated (resolving `request_id` from request context when omitted, while CLI events may pass `request_id=None` and `source_ip=None` without fabricating IP addresses).
- Keeps audit-writing logic separate from ORM model definitions and never creates tables, migrations, or API endpoints.

### Transaction Ownership & Calling Sequences
1. **Successful Operations (`record_event`):**
   - The caller owns the business transaction (`OrmSession`).
   - Caller performs business mutations on `session`, calls `record_event(session, ..., outcome="success")`, and then explicitly calls `session.commit()`.
   - `record_event()` only stages (`session.add(event)`) the validated `AuditEvent` onto the caller's existing session; it **never** commits, rolls back, or closes `session`.
   - Business state changes and the audit record succeed or roll back atomically together.
2. **Failed or Denied Operations (`record_failure_event`):**
   - If a business transaction failed or must be aborted, the caller **must first roll back** its business `OrmSession` (`session.rollback()`).
   - Caller then invokes `record_failure_event(..., outcome="failure" | "denied")`.
   - `record_failure_event()` opens a separate, short-lived `OrmSession` from the configured `session_factory` (`hub.db.session.get_session_factory()` by default), writes and commits the audit record in its own independent transaction, rolls back that audit session on error, and closes it in `finally`.
   - It never reuses a failed business session and never silently alters the transaction state of the caller's original session.

### Metadata Sanitization & Deterministic Serialization (`hub/audit/sanitizer.py`)
- Rejects non-mapping top-level `details` payloads and non-string mapping keys (`AuditValidationError`).
- Redacts values to `"[REDACTED]"` for sensitive keys (including passwords, password hashes, session/API credential hashes such as `session_hash`, `session_token_hash`, `api_hash`, and `api_token_hash`, CSRF tokens/hashes, API tokens/keys, credentials, private/age/signing keys, authorization headers, cookies, environment variable maps, database URLs, and tracebacks) without redacting generic non-secret hash keys (such as `commit_hash` or `manifest_hash`), and for known sensitive string patterns (PEM private keys, `AGE-SECRET-KEY-`, Argon2/bcrypt hashes, Bearer/Basic/Cookie/`X-CSRF-Token` headers, `hub_session=` cookie values, credentialed URLs, database connection URLs, exception tracebacks, and host filesystem paths).
- Replaces unsupported object types (including arbitrary class instances, `Exception` objects, `bytes`, `Path`, non-finite floats) with `"[UNSUPPORTED]"` without invoking `str()`/`repr()` fallbacks; bounds nesting depth (`max_depth = 16`) and breaks cycles with `"[TRUNCATED]"`.
- Serializes sanitized mappings deterministically with `json.dumps(..., sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))`.
- **Limitation:** The sanitizer is a **defensive filter, not a universal secret detector**. Not every arbitrary secret or credential format can be automatically detected without destroying legitimate operational metadata (such as commit SHAs or OCI digests); callers remain responsible for never passing raw secret values into audit metadata.

### Audit Error Handling
- Invalid inputs or metadata contract violations raise `AuditValidationError` before any database session is opened or mutated.
- Database persistence errors during independent failure/denied recording are rolled back on the audit session, logged server-side, and raised as `AuditPersistenceError` so callers never falsely treat an unpersisted failure event as recorded.
- If `commit()` succeeds on the independent audit session and a subsequent `close()` fails, the event is not retried or duplicated; the failure is logged safely and raised distinctly as `AuditCleanupError` (carrying the committed `.event`, separate from `AuditPersistenceError`).
