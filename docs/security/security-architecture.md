# Lovshik Hub — Security Architecture

> **Document Status:** Milestone 0 (Reviewed & Updated Baseline — `SEC-01` through `SEC-06` ACCEPTED; `ADR-009` ACCEPTED)  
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

## 2. Authentication (`SEC-01`, `SEC-02`, `SEC-03 — ACCEPTED`)

### 2.1 Browser / Operator Authentication (`SEC-01 — ACCEPTED`)
- **Session Cookies:** Browser authentication uses **`HttpOnly`, `Secure`, and `SameSite` session cookies** backed by server-side session records in SQLite (with strong password hashing such as Argon2id/bcrypt and login rate limiting).
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-01):** Exact `SameSite` mode (`Lax` vs. `Strict`), session expiration/idle timeout policy, CSRF token enforcement on cookie-authenticated mutating requests, and local HTTP/HTTPS cookie behavior under `*.localhost` in WSL2 dev.

### 2.2 Phased Auth & RBAC Rollout (`SEC-02 — ACCEPTED`)
- **Milestone 1:** **Single local admin bootstrap** — protects all management endpoints with a single bootstrapped admin identity; multi-user administration is explicitly excluded from M1.
- **Milestone 2:** **Multi-user RBAC** (`viewer`, `operator`, `admin`) and scoped API tokens for CI/automation.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-02):** Exact M1 single-admin credential bootstrap command/environment variable contract and initial password rotation workflow.

### 2.3 Managed App Authentication (`SEC-03 — ACCEPTED`)
- **Centralized ForwardAuth / SSO is deferred.** Managed applications continue to handle their own authentication if needed until a future milestone introduces optional Caddy `forward_auth`.

---

## 3. Authorization (`SEC-02 — ACCEPTED`)

- **M1:** Single bootstrapped `admin` identity; unauthenticated requests to protected management endpoints are rejected (`401 Unauthorized`).
- **M2+ RBAC Matrix:**

| Role | View Apps/Logs/Health | Trigger Deploy / Start / Stop / Backup | Register / Update Overrides / Secrets / Purge / Users |
| :--- | :---: | :---: | :---: |
| **`viewer`** | Yes (non-secret) | No | No |
| **`operator`** | Yes | Yes | No (cannot read or mutate plaintext secrets) |
| **`admin`** | Yes | Yes | Yes |

- **Owner-Approved Overrides (`ARC-03`, `ARC-02`):** Security-sensitive configuration such as host TCP/UDP port exposure or elevated operator overrides requires explicit owner/admin approval and cannot weaken Hub security restrictions.

---

## 4. Docker & Execution Boundary (`SEC-04 — ACCEPTED`, Mandatory Rules 4–7)

To ensure the FastAPI web layer never directly holds raw Docker daemon access:

1. **Separated Processes (`SEC-04 — ACCEPTED`):**
   - **Hub API (`FastAPI`):** Handles HTTP requests, authentication, manifest validation, SQLite state, and audit logging. It does **not** mount or connect to `/var/run/docker.sock`.
   - **Deployment Execution Agent:** Separate local worker process with exclusive access to the Docker boundary (Docker Compose CLI for lifecycle, Docker SDK for inspection) and Caddy reload/Restic operations.
2. **Local-Only Unix Socket IPC:**
   - Hub API communicates with the deployment agent exclusively over a **local-only Unix domain socket** with restrictive filesystem permissions (e.g., dedicated user/group ownership, `0660`, never bound to TCP).
3. **Validated Structured Operations Only:**
   - The agent exposes a fixed set of typed operations (e.g., `deploy_stack`, `stop_stack`, `inspect_stack`, `stream_logs`, `sync_caddy_route`, `run_backup`) with strict schema validation—no shell interpolation (`shell=False`) and no arbitrary command endpoints.
4. **App Container Restrictions (Enforced in Manifest Validation & Compose Overrides):**
   - Forbidden: `privileged: true`, `network_mode: host`, `pid: host`, `ipc: host`, dangerous Linux capabilities, and mounting `/var/run/docker.sock` or Hub Unix sockets.
   - Forbidden: Arbitrary host bind mounts outside approved data paths.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-03):** Exact Unix socket path, OS user/group separation between Hub API and deployment agent, and structured IPC message framing/protocol over the socket.

---

## 5. Secret Management (`SEC-05 — ACCEPTED`)

- **Encryption Stack:** **`SOPS` + `age`** is used for encrypted configuration secrets.
- **Key Custody Rule:** **`age` private keys MUST remain strictly outside Git** (and outside `projects/` and `docs/`), stored in a protected host location with restrictive file permissions (`0600`).
- **Repository Hygiene:** `.gitignore` must exclude `.env*`, `data/`, plaintext secret files, and `age` private keys. Manifests (`hub-app.yaml`) declare secret key names only.
- **Runtime Injection & Redaction:** Secrets are decrypted only at deployment/runtime boundary by the authorized workflow and injected into app containers without logging plaintext values in API responses, SSE log streams, or audit records.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-04):** Exact `age` key location on host/server, SOPS file directory layout under `config/`, and ephemeral env/secret delivery mechanism into `docker compose`.

---

## 6. Network Exposure (`SEC-06 — ACCEPTED`)

- **Admin Interface Exposure (`SEC-06 — ACCEPTED`):** Lovshik Hub's management dashboard and administrative API are accessible **only through private VPN / SSH access (or localhost in WSL2 dev)**—**not** exposed to the public internet in the initial release.
- **Application Registration Rule:** Registering an application never makes it publicly accessible automatically.
- **Container Network Segmentation (`ADR-008 — ACCEPTED`):**
  - App databases and internal services remain on `<app_id>_internal` bridge networks with no host bindings.
  - Only explicitly routed HTTP app containers attach to `hub_ingress`.
  - Declared non-HTTP TCP/UDP ports (`ARC-02`) remain closed unless explicitly authorized via owner-approved configuration.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-05):** Exact firewall (`ufw`/`nftables`) and Caddy bind/allowlist configuration for restricting admin routes to VPN/SSH-tunnel interfaces on the dedicated server.

---

## 7. Audit Logging (Mandatory Rule 8)

Every privileged and state-mutating administrative operation MUST produce an immutable audit event in SQLite (`audit_events`) — established as a foundational component in **M1**:

### Required Audit Fields
- `event_id` (UUID/ULID)
- `timestamp` (UTC ISO-8601)
- `actor_id` & `actor_type` (`admin`, `user`, `api_token`, `system`)
- `source_ip`
- `action` (e.g., `auth.login.success`, `auth.login.failed`, `app.register`, `app.override.update`, `app.deploy`, `app.stop`, `app.unregister`, `app.purge`, `secret.updated`, `backup.created`, `backup.restored`)
- `target_type` & `target_id`
- `outcome` (`success`, `failure`, `denied`)
- `details` (sanitized JSON metadata — zero secret values)

### Audit Integrity Rules
- Audit records are append-only via the API (no `PUT`/`PATCH`/`DELETE` endpoints on audit events).
- Included in Layer 1 Hub backups (`BKP-01`, `ADR-010`).
