# Lovshik Hub — Application Registration Contract

> **Document Status:** Milestone 0 (`ACCEPTED` Contract Architecture — see `ADR-007`)  
> **Last Updated:** 2026-12-19

---

## 1. Purpose

To manage independently developed applications (**Akira**, **Tymora**, **FieldSense**, and future services) without coupling Lovshik Hub to their internal implementations, every managed application integrates through a **declarative registration contract**.

### Mandatory Boundary Rules
- **Hub must not own application business logic or application data.**
- **Applications must never become publicly accessible automatically upon registration.**
- **Security restrictions cannot be overridden by application manifests or ordinary operator configuration.**

---

## 2. Application Independence Requirements

An application managed by Lovshik Hub **MUST** satisfy these independence invariants:

1. **Independent Git Repository (`ADR-006 — ACCEPTED`):** Lives in its own repository with independent release history and CI/build pipeline.
2. **Zero Hub SDK Dependency:** Does not require importing Lovshik Hub libraries or calling Hub APIs to start or function.
3. **Standard Compose Contract (`ARC-01 — ACCEPTED`):** Provides a standard `compose.yaml` alongside `hub-app.yaml` so developers can run the app independently with Docker Compose outside Lovshik Hub.
4. **Source Support (`SYS-05 — ACCEPTED`):** Deployable from either a **Git repository checkout** or an **OCI image source** referenced in the contract/deployment request.
5. **Environment-Driven Configuration:** Runtime parameters and secrets are injected via environment variables or mounted secret files—never hardcoded to Hub or WSL2 paths.
6. **Private Data Ownership:** Application databases, caches, and persistent volumes live within the app's own Compose stack; Hub does not read or mutate app schemas.
7. **Standard Health & Logging:** Exposes an HTTP healthcheck endpoint (for HTTP services) and writes logs to `stdout`/`stderr`.

---

## 3. Registration Contract Files & Configuration Precedence

### 3.1 Required Files (`ARC-01 — ACCEPTED`)
- **`hub-app.yaml`**: Declarative Lovshik Hub metadata, routing intent, healthcheck expectations, resource defaults, required secret keys, declared ports, and backup hints.
- **`compose.yaml`**: Standard Docker Compose v2 stack definition defining the application's services, internal networks, and named volumes.

### 3.2 Validated Operator Overrides & Precedence (`ARC-03 — ACCEPTED`)
Lovshik Hub supports **validated operator overrides** (e.g., adjusting domain/subdomain, memory/CPU caps, environment profile, or owner-approved TCP/UDP host-port exposure). Effective configuration resolves in strict precedence order:

1. **Hub-enforced security restrictions** *(immutable; highest precedence)*
2. **Owner-approved operator overrides**
3. **Application manifest defaults (`hub-app.yaml`)** *(lowest precedence)*

Security restrictions **cannot** be bypassed or weakened by `hub-app.yaml`, `compose.yaml`, or ordinary operator overrides.

---

## 4. Manifest Versioning

Every `hub-app.yaml` MUST declare `schema_version`:

```yaml
schema_version: "1.0"
```

- **Format:** `MAJOR.MINOR` string (initial version `"1.0"`).
- **Minor updates (`1.0 -> 1.1`):** Backwards-compatible optional fields.
- **Major updates (`1.0 -> 2.0`):** Breaking schema changes; Hub rejects unsupported major versions with RFC 9457 `422 Unprocessable Entity` (`API-03 — ACCEPTED`).

---

## 5. Manifest Specification (`schema_version: "1.0"`)

### 5.1 Top-Level Sections

| Field | Required | Type | Description |
| :--- | :--- | :--- | :--- |
| `schema_version` | Yes | string | Contract version (`"1.0"`). |
| `app` | Yes | object | Identity and source metadata (`id`, `name`, `description`, `source`). |
| `runtime` | Yes | object | Compose file reference (`compose.yaml`), entrypoint service, internal HTTP port, optional TCP/UDP port declarations, and resource defaults. |
| `routing` | No | object | Desired HTTP/HTTPS subdomain routing metadata for Caddy (`enabled` defaults to `false`; registration never auto-exposes publicly). |
| `healthcheck` | Yes | object | Readiness/liveness endpoint parameters. |
| `env` | No | object | Non-secret defaults and required secret key names (never literal values). |
| `storage` | No | list | Named persistent volumes and backup eligibility flags. |
| `backup` | No | object | Optional pre-backup / post-backup commands and retention hints. |

### 5.2 Validation Rules

Hub validates both `hub-app.yaml` and referenced `compose.yaml` constraints on registration and before deployment:

1. **Identifier (`app.id`):**
   - Must match `^[a-z][a-z0-9-]{1,30}[a-z0-9]$` (3–32 lowercase alphanumeric chars/hyphens).
   - Must be globally unique; duplicate `app.id` registrations are rejected (`409 Conflict`).
   - Reserved IDs (`hub`, `caddy`, `agent`, `system`, `admin`, `api`) are rejected.
2. **Mandatory Security Restrictions (Non-Overridable):**
   - `privileged: true`, `network_mode: host`, `pid: host`, `ipc: host`, dangerous Linux capabilities, and mounting `/var/run/docker.sock` (or Hub Unix sockets) are **strictly rejected**.
   - Arbitrary host bind mounts outside Hub-approved scopes are rejected.
3. **HTTP Routing vs. TCP/UDP Ports (`ARC-02 — ACCEPTED`):**
   - Standard HTTP/HTTPS services declare `runtime.internal_port` and route through Caddy separately—they must **not** bind host ports `80` or `443`.
   - Explicitly declared **TCP/UDP ports** (`runtime.ports`) are supported in the contract, but **host-port exposure requires owner-approved configuration** (denied by default unless explicitly approved in operator overrides).
   - Registration alone **never** enables public routing; `routing.enabled` requires explicit deployment/route activation and healthy runtime status.
4. **Resource Bounds (`runtime.resources`):**
   - `memory_mb` and `cpus` must be positive numbers within host/owner bounds.
5. **Secret Separation (`SEC-05 — ACCEPTED`):**
   - `env.required_secrets` declares key names and descriptions only; literal secret values embedded in `hub-app.yaml` or `compose.yaml` are rejected. Actual values are managed via `SOPS + age`.
6. **Subdomain Collision Checks:**
   - Declared subdomains must be valid DNS labels and must not collide with Hub routes or another registered app.

---

## 6. Illustrative Manifest (`hub-app.yaml`)

> **Note:** Illustrative example aligned with `ARC-01`, `ARC-02`, `ARC-03`, and `SYS-05`.

```yaml
schema_version: "1.0"

app:
  id: fieldsense
  name: FieldSense
  description: Telemetry ingestion and field analytics service
  source:
    type: git # "git" | "oci" (SYS-05)
    repository_url: https://github.com/example/fieldsense.git
    default_ref: main

runtime:
  compose_file: compose.yaml
  entrypoint_service: api
  internal_port: 8000
  ports: # Explicitly declared TCP/UDP ports (host exposure requires owner approval, ARC-02)
    - name: mqtt-ingest
      service: broker
      container_port: 1883
      protocol: tcp
      host_expose_requested: true
  resources:
    memory_mb: 512
    cpus: 1.0

routing:
  enabled: false # Never publicly exposed automatically on registration
  subdomain: fieldsense # Resolves to fieldsense.localhost in dev (SYS-04)

healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 20

env:
  defaults:
    LOG_LEVEL: info
    APP_ENV: production
  required_secrets:
    - name: DATABASE_PASSWORD
      description: Password for FieldSense internal database
    - name: JWT_SECRET
      description: Signing key for FieldSense tokens

storage:
  - volume: fieldsense_pgdata
    mount_path: /var/lib/postgresql/data
    backup: true
  - volume: fieldsense_uploads
    mount_path: /app/uploads
    backup: true

backup:
  strategy: hook_plus_volume
  pre_backup_hook:
    service: db
    command: ["pg_dump", "-U", "fieldsense", "fieldsense"]
```

---

## 7. Open Implementation Details

- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-01):** Exact schema grammar and validation rules for parsing and inspecting `compose.yaml` alongside `hub-app.yaml` in M1 (e.g., validating disallowed fields in `compose.yaml` at registration time vs. deploy-time Compose override generation).
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-02):** Exact YAML/JSON structure for `runtime.ports` (including optional host bind IP restriction such as `127.0.0.1` vs. LAN interface) when owner approval is granted (`ARC-02`).
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-03):** Storage representation and diff format for owner-approved operator overrides (`ARC-03`) in SQLite and `config/`.
