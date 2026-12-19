# Lovshik Hub — Application Registration Contract

> **Document Status:** Milestone 0 (Finalized M1 Validation Baseline — `ARC-01`, `ARC-02`, `ARC-03` ACCEPTED; `ADR-007` ACCEPTED)  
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
Lovshik Hub supports **validated operator overrides** (implemented in M2, e.g., adjusting subdomain, memory/CPU caps, environment profile, or owner-approved TCP/UDP host-port exposure). Effective configuration resolves in strict precedence order:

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
- **Major updates (`1.0 -> 2.0`):** Breaking schema changes; Hub rejects unsupported major versions with RFC 9457 `422 Unprocessable Entity` (`code: "UNSUPPORTED_SCHEMA_VERSION"`).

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
| `backup` | No | object | Optional structured pre-backup / post-backup container hook declarations and retention hints (`M5`). |

---

## 6. Explicit M1 Validation Boundary (Registration vs. Deployment)

### 6.1 M1 Registration-Time Validation Scope (Static Only)
In **Milestone 1**, registration validation runs **purely statically inside the FastAPI control plane**:
- **NEVER executes `docker compose` or any shell command.**
- **NEVER requires Docker Engine to be installed or running.**

M1 registration validation MUST enforce all of the following:
1. **Safe YAML Parsing:** Parse `hub-app.yaml` and referenced `compose.yaml` using safe YAML loading (`yaml.SafeLoader` equivalent — custom YAML tags/objects rejected).
2. **Duplicate Key Rejection:** Reject duplicate YAML keys at any nesting level in `hub-app.yaml` and inspected `compose.yaml`.
3. **Strict Schema Enforcement:** Reject unknown manifest fields unless explicitly allowed by the schema (`extra="forbid"`).
4. **Schema Version Check:** Validate `schema_version` (`"1.0"` supported).
5. **Identifier & Reserved Name Validation (`app.id`):**
   - Must match `^[a-z][a-z0-9-]{1,30}[a-z0-9]$` (3–32 lowercase alphanumeric chars/hyphens).
   - Reserved IDs (`hub`, `caddy`, `agent`, `system`, `admin`, `api`) are rejected (`422`).
   - Duplicate `app.id` (or colliding subdomain) against existing registrations is rejected (`409 Conflict`, `code: "DUPLICATE_APP_ID"`).
6. **Required Sections & Field Types:** Validate presence and types of `schema_version`, `app`, `runtime`, and `healthcheck`.
7. **Ports & Resource Values:**
   - `runtime.internal_port` and declared `runtime.ports[].container_port` must be integers in `1..65535`.
   - Manifests must not claim host ports `80` or `443` directly.
   - `runtime.resources.memory_mb` and `runtime.resources.cpus` must be positive numbers within Hub ceiling bounds.
8. **Literal Secret Rejection:**
   - `env.required_secrets` accepts key names and descriptions only.
   - Reject literal secret values or sensitive credential keys/patterns in `env.defaults` (e.g., keys matching `*PASSWORD*`, `*SECRET*`, `*TOKEN*`, `*PRIVATE_KEY*`, `*API_KEY*` with non-empty literal values, or token/key value signatures such as `AGE-SECRET-KEY-`, `BEGIN ... PRIVATE KEY`, `ghp_`, `github_pat_`).
9. **Static Compose Security Inspection:** Inspect the referenced `compose.yaml` using the bounded inspection grammar in Section 6.2 and reject prohibited configuration with `422 Unprocessable Entity` (`code: "COMPOSE_SECURITY_VIOLATION"`).

### 6.2 Initial Supported Compose Inspection Grammar (M1 Static Check)
Lovshik Hub does **not** attempt to reimplement the full Docker Compose specification in M1. Instead, static inspection validates a security-focused subset of `compose.yaml`:

- **Top-level keys inspected:** `services` (required non-empty mapping; `runtime.entrypoint_service` must exist in `services`), `networks` (optional mapping), `volumes` (optional mapping), `name` (optional string).
- **Per-service security fields inspected across every service in `services`:**
  - `privileged`: MUST be absent or `false`.
  - `network_mode`: **Rejected whenever present in M1, regardless of value** (`host`, `bridge`, `none`, `service:*`, `container:*`, or any other value). Lovshik Hub does not support or normalize `network_mode` in M1; service networking MUST be defined through the supported top-level and per-service Compose `networks` configuration. Presence of `network_mode` fails static validation with HTTP `422` (`code: "COMPOSE_SECURITY_VIOLATION"`).
  - `pid`: MUST be absent (never `host`).
  - `ipc`: MUST be absent (never `host`).
  - `cap_add`: **Deny-all in M1 — rejected whenever present in any service**, regardless of capability name. M1 does not rely on a partial dangerous-capability list and does not implement a permissive capability allowlist; capability customization is deferred to a future explicitly reviewed security decision. Presence of `cap_add` fails static validation with HTTP `422` (`code: "COMPOSE_SECURITY_VIOLATION"`).
  - `security_opt`: Rejected if disabling confinement (`seccomp:unconfined`, `apparmor:unconfined`, `label:disable`).
  - `devices`: Rejected (host hardware passthrough disallowed).
  - `volumes`: Static registration-time volume inspection (does not execute Docker; fails validation with HTTP `422`, `code: "COMPOSE_SECURITY_VIOLATION"`):
    - **Named Docker volumes** are permitted only when declared under the top-level `volumes` mapping of `compose.yaml`.
    - **Relative bind mounts** are permitted only when their resolved source path remains strictly inside the application's registered project directory.
    - **Rejected unconditionally:** absolute host paths; paths that escape the registered project directory via `..` traversal or symlinks; Docker socket mounts (`/var/run/docker.sock`, `/run/docker.sock`), Hub runtime sockets, and sensitive host system paths regardless of short or long syntax; and anonymous host bind mounts or ambiguous short/long volume syntax that cannot be validated safely.
    - Hub never resolves or accepts volume source paths outside the registered application project directory.
  - `ports`: Reject direct host port bindings on `80` or `443`, and reject host-port bindings not explicitly declared in `hub-app.yaml` (`ARC-02`).
  - `environment`: Reject plaintext literal secret patterns matching the manifest secret rules.

### 6.3 Separation: Registration Validation (M1) vs. Deployment-Time Validation (M3)
| Validation Phase | Milestone | Environment Needed | Responsibilities |
| :--- | :---: | :--- | :--- |
| **Registration Validation** | **M1** | FastAPI + SQLite only (No Docker) | Safe YAML parsing, duplicate-key check, strict `hub-app.yaml` schema, ID/uniqueness, port/resource bounds, literal secret rejection, static `compose.yaml` security inspection |
| **Deployment-Time Validation** | **M3** | Deployment Execution Agent + Docker Engine | Fetch Git commit / OCI digest, resolve 3-tier override precedence (`ARC-03`), decrypt `SOPS + age` secrets (`M2`), run `docker compose config` validation via agent, verify live port/resource/network availability |

---

## 7. Backup Hook Execution Security (`M5` Implementation Contract)

> **Milestone Scope Note:** Backup hook execution is a **future Milestone 5 (`M5`) implementation contract** and does **not** expand Milestone 1 (`M1`) scope. In M1, only static manifest schema validation applies (rejecting invalid hook structures or shell wrappers).

To support crash-consistent application backups (such as `pg_dump` before snapshotting a database volume) without introducing arbitrary command execution:

1. **Explicit Manifest Declaration:** Backup hooks (`backup.pre_backup_hook`) MUST be explicitly declared in the application manifest (`hub-app.yaml`).
2. **Owner Approval Required:** Hook execution requires **explicit owner approval** during application onboarding or configuration (via owner-approved configuration/overrides under `ARC-03`). Unapproved hooks MUST NOT execute.
3. **Restricted Schema & Approved Executable/Argument Policy:** The deployment execution agent MUST validate every hook against a strict schema and an approved executable and argument policy (allowlisted executables and validated argument constraints—never unrestricted binaries or unrestricted argument lists).
4. **No Arbitrary Host Commands, Shell Strings, or Shell Wrappers:**
   - Manifests MUST NEVER define host-level commands, scripts, or host paths.
   - Shell strings, shell metacharacters, and shell-wrapper invocations (`sh`, `/bin/sh`, `bash`, `/bin/bash`, `ash`, `zsh` with `-c`) are strictly forbidden and rejected.
5. **Container-Only Structured Execution (`shell=False`):**
   - Hooks execute **strictly inside the designated target application container** (`backup.pre_backup_hook.service`) using a fixed structured execution-agent operation (`run_pre_backup_hook`) with `shell=False`—never on the host OS.
6. **Timeouts, Output Limits & Failure Handling:**
   - The execution agent enforces a strict execution timeout, bounded `stdout`/`stderr` capture limits, and deterministic failure handling (aborting/failing the backup operation cleanly without leaving partial state or corrupting volumes).
7. **Mandatory Auditing:** Every hook execution, approval, denial, or failure MUST produce an immutable audit event (`backup.hook.executed`, `backup.hook.failed`, `backup.hook.denied`).
8. **No Generic `docker exec` or Arbitrary Command Endpoint:** The Hub API MUST NEVER expose a generic Docker `exec` endpoint or any arbitrary command execution endpoint.

---

## 8. Illustrative Manifest (`hub-app.yaml`)

> **Note:** Illustrative example aligned with `ARC-01`, `ARC-02`, `ARC-03`, `SYS-05`, and Section 7 backup hook rules.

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

## 9. Open Implementation Details (Post-M1)

- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-02 — M2/M3):** Exact `runtime.ports` host bind IP restriction field (e.g., `127.0.0.1` vs. LAN interface) when owner approval is granted (`ARC-02`).
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-03 — M2):** Storage representation and diff format for owner-approved operator overrides (`ARC-03`) in SQLite and `config/`.
