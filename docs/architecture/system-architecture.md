# Lovshik Hub — System Architecture

> **Document Status:** Milestone 0 (Finalized M1 Implementation Baseline)  
> **Last Updated:** 2026-12-19  
> **Environment Baseline:** Ubuntu 24.04.5 LTS on WSL2 (Development) -> Dedicated Linux Server (Production Target)

---

## 1. Architectural Goals & Principles

Lovshik Hub is a central infrastructure and orchestration platform for hosting and managing multiple independently developed applications (such as **Akira**, **Tymora**, **FieldSense**, and future services) on a single host, with a clean migration path from a local WSL2 development laptop to a dedicated Linux server.

### Mandatory Architecture Rules
1. **No Ownership of App Logic or Data:** Lovshik Hub must not own application business logic or application data.
2. **No Automatic Public Exposure:** Applications must never become publicly accessible automatically upon registration.
3. **Immutable Deployment Provenance:** Deployment history must record source revision or image digest, manifest version, and relevant deployment configuration.
4. **No Arbitrary Shell Execution:** Hub API must not expose arbitrary shell execution.
5. **Structured Agent Operations Only:** The deployment execution agent must accept validated structured operations only.
6. **Restricted Docker Boundary:** Docker access must be restricted strictly to the execution boundary (the deployment agent).
7. **Local Unix Socket IPC:** The deployment agent must communicate with the Hub API through a local-only Unix socket with restrictive filesystem permissions.
8. **Mandatory Audit Trail:** Every privileged operation must produce an audit event.

### Core Design Principles
- **Independent Repositories & Deployability (`ADR-006 — ACCEPTED`):** Each application lives in its own Git repository and remains independently buildable and deployable.
- **Linux-Native Portability (`ADR-001 — ACCEPTED`):** All container workloads run on native Docker Engine inside WSL2 in development and on Linux in production.
- **Explicit State Separation:** Desired state and actual runtime state are tracked separately and reconciled without altering operator intent.

---

## 2. High-Level Plane Separation

Lovshik Hub separates the **Control Plane** (Hub API + Metadata + UI) from the **Restricted Execution Boundary** (Deployment Execution Agent + Docker Engine + Caddy):

```text
+-------------------------------------------------------------------------+
|                           USER / OPERATOR                               |
|        (Browser via Private VPN / SSH Tunnel; CLI / CI Webhook)         |
+------------------------------------+------------------------------------+
                                     | HTTPS / HTTP (Caddy, M3+)
                                     v
+-------------------------------------------------------------------------+
|                       REVERSE PROXY & INGRESS                           |
|                     Caddy (ADR-005 — ACCEPTED, M3+)                     |
|   - Routes hub.<domain>    --> Hub Control Plane (VPN/SSH/Local only)   |
|   - Routes <app>.localhost --> App Ingress Containers (Dev, SYS-04)     |
|   - Validated Caddyfile snippets + local admin reload (SYS-03)          |
+------------------+-----------------------------------+------------------+
                   |                                   |
                   v                                   |
+--------------------------------------+               |
|           CONTROL PLANE              |               |
|  Host-native in WSL2 / systemd in    |               |
|  Linux production (SYS-01, ACCEPTED) |               |
|                                      |               |
|  - Hub API (FastAPI + Python 3.12)   |               |
|  - SQLite + SQLAlchemy + Alembic     |               |
|  - CLI Admin Bootstrap (M1)          |               |
|  - Audit Event Store (M1)            |               |
|  - SOPS+age Secrets / React UI (M2+) |               |
+------------------+-------------------+               |
                   | Local-Only Unix Socket (restrictive permissions)
                   | Validated Structured Operations Only (SEC-04, M3+)
                   v                                   |
+--------------------------------------+               |
|     RESTRICTED EXECUTION AGENT       |               |
|              (M3+)                   |               |
|  - Docker Compose CLI (lifecycle)    |               |
|  - Docker SDK (runtime inspection)   |               |
|  - Caddy snippet write & reload      |               |
|  - Restic local backup execution     |               |
+------------------+-------------------+               |
                   | Docker Engine API / Compose       |
                   v                                   v
+-------------------------------------------------------------------------+
|                          EXECUTION PLANE                                |
|             Native Docker Engine in WSL2 (ADR-001, M3+)                 |
|                                                                         |
|  +-----------------------+  +-----------------------+  +-------------+  |
|  | App Stack: Akira      |  | App Stack: Tymora     |  | FieldSense  |  |
|  | [net: akira_internal] |  | [net: tymora_internal]|  | [internal]  |  |
|  |  - web/api container  |  |  - api container      |  |  - ...      |  |
|  |  - app db container   |  |  - app db container   |  |             |  |
|  |  - [vol: akira_data]  |  |  - [vol: tymora_data] |  |             |  |
|  +-----------+-----------+  +-----------+-----------+  +------+------+  |
|              |                          |                     |         |
|              +--------------------------+---------------------+         |
|                     Shared Docker Network: hub_ingress                  |
|            (Only explicitly routed HTTP services attach)                |
+-------------------------------------------------------------------------+
```

### 2.1 Control Plane (`SYS-01 — ACCEPTED`)
- **Host Deployment Model (`SYS-01 — ACCEPTED`):** Lovshik Hub runs as a **host-native service during WSL2 development** and as a **`systemd`-managed service in Linux production**.
- **Hub API (`FastAPI + Python 3.12`, `ADR-002 — ACCEPTED`):** Exposes versioned REST APIs (`/api/v1`) with Base64URL cursor pagination (`API-02`), RFC 9457 Problem Details errors (`API-03`), and SSE log streams (`API-01`, M4); validates `hub-app.yaml` + static `compose.yaml` security rules; enforces cookie/CSRF authentication (`SEC-01`, `SEC-02`); records audit events; and (in M3+) dispatches structured operations to the deployment execution agent. It has **no direct Docker socket access**.
- **CLI Admin Bootstrap (`M1`):** `python -m hub.cli admin bootstrap` and `rotate-password` provision and rotate the initial Argon2id admin account interactively without any public setup endpoint.
- **Management Dashboard (`React + TypeScript + Vite`, `ADR-003 — ACCEPTED`):** Single-page web application communicating exclusively with the Hub API over authenticated `HttpOnly`/`SameSite=Lax` session cookies + CSRF tokens. *(Deferred from M1 Scope Freeze; starts in M2.)*
- **Metadata Database (`SQLite` + SQLAlchemy + Alembic, `ADR-004 — ACCEPTED`):** Persists application registrations, manifest snapshots, operator overrides, deployment history, desired/actual state, server-side sessions, user accounts, backup records, and audit events.
- **Secrets Management (`SOPS + age`, `SEC-05 — ACCEPTED`, `M2`):** Stores encrypted configuration secrets with `age` private keys maintained strictly outside Git.

### 2.2 Restricted Execution Boundary & Execution Plane (`M3+`)
- **Deployment Execution Agent (`SEC-04 — ACCEPTED`):** Separate restricted local process communicating with the Hub API exclusively over a **local-only Unix socket with restrictive permissions**, accepting **validated structured operations only**:
  - **Docker Compose CLI** for lifecycle operations (`up`, `down`, `build`, `pull`, `restart`) (`SYS-02 — ACCEPTED`).
  - **Docker SDK (`docker-py`)** for runtime inspection (`SYS-02 — ACCEPTED`).
  - **Validated Caddyfile configuration snippets** written and reloaded via Caddy's local administrative mechanism (`SYS-03 — ACCEPTED`).
  - **Restic** local backup/restore and container-scoped `pre_backup_hook` execution (`BKP-01`, `BKP-02 — ACCEPTED`, `M5`).
- **Container Runtime (`Native Docker Engine in WSL2`, `ADR-001 — ACCEPTED`):** Runs isolated per-application Compose stacks (`ADR-008 — ACCEPTED`).
- **Reverse Proxy (`Caddy`, `ADR-005 — ACCEPTED`):** Runs as a Hub-managed container (`hub-caddy`, `config/caddy/compose.caddy.yaml`, `caddy:2-alpine`) on the `hub_ingress` network with `Caddyfile`, `snippets/`, `sites-enabled/`, and `staging/` mounted `:ro`, loopback-only dev ports (`127.0.0.1:80/443`), and a Unix socket admin endpoint (`admin unix//tmp/caddy-admin.sock`, no TCP `2019` exposed). Serves `*.localhost` in local development (`SYS-04 — ACCEPTED`) and public ACME TLS domains in dedicated-server production, while `hub-api` and `hub-agent` remain host-native / `systemd` per `SYS-01`.

---

## 3. Component Responsibilities & Ownership

| Component | Decision Status | Primary Responsibilities | Explicit Non-Responsibilities |
| :--- | :--- | :--- | :--- |
| **Hub API (FastAPI + SQLAlchemy/Alembic)** | **ACCEPTED (`ADR-002`, `SYS-01`)** | Manifest & static Compose validation, registry CRUD, cookie/CSRF auth & sessions, CLI bootstrap, audit logging, dispatching structured jobs | Direct Docker daemon calls, arbitrary shell execution, app business logic, app data |
| **Deployment Execution Agent** *(M3+)* | **ACCEPTED (`SEC-04`, `SYS-02`)** | Executing structured Docker Compose CLI lifecycle ops, Docker SDK inspection, validated Caddyfile snippet reload, Restic execution, container-scoped backup hooks | Exposing public HTTP APIs, accepting raw shell/host commands, managing auth/RBAC |
| **Management UI (React+TS+Vite)** *(M2+)* | **ACCEPTED (`ADR-003`)** | Operator dashboard, registry & lifecycle UX, SSE log viewing | Direct Docker/agent access, app business logic |
| **Hub Metadata DB (SQLite)** | **ACCEPTED (`ADR-004`)** | Control plane records (apps, overrides, deployments, routes, users, server-side sessions, audit events) | Storing end-user data for Akira, Tymora, FieldSense, etc. |
| **Container Runtime (Docker Engine)** *(M3+)* | **ACCEPTED (`ADR-001`)** | Container isolation, cgroups, healthchecks, virtual networks, persistent volumes | Application routing rules or Hub auth |
| **Reverse Proxy (Caddy)** *(M3+)* | **ACCEPTED (`ADR-005`, `SYS-03`, `SYS-04`)** | Virtual-host HTTP/HTTPS routing via validated snippets, TLS termination | Container orchestration, raw TCP/UDP routing, public exposure without route enablement |
| **App Repositories** | **ACCEPTED (`ADR-006`, `ARC-01`)** | App code, `Dockerfile`, `compose.yaml`, `hub-app.yaml`, internal DB migrations | Host networking, TLS certs, Hub auth, host backups |

---

## 4. Infrastructure Boundaries & Precedence

### 4.1 Workspace Directory Mapping
Under `/home/lovshik_ubuntu/Lovshik_Hub`:
- `hub/` — Hub API, CLI, SQLAlchemy models/Alembic migrations, deployment execution agent (M3+), tests, and React UI (M2+).
- `projects/` — Local Git checkouts of registered applications (`SYS-05 — ACCEPTED`, M3+) and OCI metadata caches when needed (excluded from Hub Git repo).
- `config/` — Hub environment configuration, validated Caddyfile snippets (M3+), owner-approved operator overrides (M2+), and SOPS-encrypted secrets (M2+; `age` private keys stored outside Git).
- `data/` — Runtime state: Hub SQLite database, local Restic backup repository (`BKP-01`, `BKP-02`, M5), and runtime artifacts (excluded from Hub Git repo).
- `docs/` — Architecture documentation, ADRs, API specs, and roadmap.

### 4.2 Configuration Precedence (`ARC-03 — ACCEPTED`)
1. **Hub-enforced security restrictions** *(highest — immutable)*
2. **Owner-approved operator overrides**
3. **Application manifest defaults (`hub-app.yaml`)** *(lowest)*

Security restrictions cannot be overridden by application manifests or ordinary operator configuration.

### 4.3 Network & Exposure Boundary
- **Default Non-Exposure:** Registering an application **never** makes it publicly accessible automatically.
- **Internal App Networks (`<app_id>_internal`):** Private Docker bridge networks isolating app databases and workers.
- **Ingress Network (`hub_ingress`):** Only Caddy and explicitly routed HTTP service containers attach here.
- **TCP/UDP Ports (`ARC-02 — ACCEPTED`):** Explicitly declared TCP/UDP ports are supported when host-port exposure is backed by owner-approved configuration; Caddy HTTP/HTTPS routing remains separate.

---

## 5. Migration Architecture: WSL2 Laptop -> Dedicated Linux Server

| Concern | WSL2 Development Environment | Dedicated Linux Server Target | Migration Mechanism |
| :--- | :--- | :--- | :--- |
| **Hub Service Hosting (`SYS-01`)** | Host-native process inside WSL2 | `systemd`-managed service on Ubuntu Linux | Identical Python 3.12 + agent architecture |
| **Container Runtime (`ADR-001`)** | Native Docker Engine in WSL2 | Native Docker Engine on Linux server | Identical Compose CLI + Docker SDK (`SYS-02`) |
| **Domains & TLS (`SYS-04`, `ADR-005`)** | `*.localhost` with Caddy local TLS | Public domains + Let's Encrypt ACME TLS | Environment-specific base Caddyfile + snippets (`SYS-03`) |
| **Admin Exposure (`SEC-06`)** | Localhost / WSL2 host boundary | Private VPN / SSH tunnel only (no public admin exposure) | Firewall + Caddy bind/allowlist config |
| **App Sources (`SYS-05`)** | Git repo checkouts / OCI images | Git repo checkouts / OCI images | Identical manifest `source` contract |
| **Backups (`BKP-01`, `BKP-02`)** | Restic local repository in `data/` | Restic local + S3-compatible offsite storage | Add S3 target config without changing backup model |

---

## 6. Open Implementation Details (Post-M1 Only)

All M1 implementation details are resolved. The following post-M1 implementation details remain for M2–M7:
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-01 — M3/M7):** Exact `systemd` unit user/group, socket directory, and process supervision layout for Hub API and deployment agent.
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-02 — M3):** Exact Compose override generation mechanics (`-f compose.yaml -f hub.override.yaml`) used by the agent to apply resource caps, networks, and labels without modifying app repository files.
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-03 — M3):** Exact local administrative reload mechanism for Caddy (`caddy validate` + `caddy reload` CLI vs. local Caddy admin endpoint) and snippet file layout in `config/`.
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-04 — M3):** WSL2 local port binding (`80`/`443` vs. unprivileged ports) and local internal CA trust instructions for Windows browsers accessing `*.localhost`.
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-05 — M3):** Git credential handling (SSH deploy keys vs. HTTPS tokens) for private repository checkouts under `projects/`.
