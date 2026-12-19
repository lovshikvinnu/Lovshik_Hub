# Lovshik Hub — Implementation Roadmap (M0–M7)

> **Document Status:** Milestone 0 (Reviewed & Updated Baseline — M1 Scope Frozen)  
> **Last Updated:** 2026-12-19

---

## Overview

| Milestone | Focus | Primary Dependencies |
| :--- | :--- | :--- |
| **M0** | Architecture Baseline & Decision Approvals | Complete (`ADR-001`–`ADR-010` ACCEPTED) |
| **M1** | Core Backend Foundation, Registry, Single-Admin Auth & Audit *(Scope Frozen)* | Owner approval to start M1 |
| **M2** | Multi-User RBAC, Operator Overrides, `SOPS+age` Secrets & Dashboard Shell | M1 complete |
| **M3** | Restricted Execution Agent, Docker Compose Lifecycle & Caddy `*.localhost` Ingress | M2 complete; Docker + Caddy installed in WSL2 |
| **M4** | Observability, SSE Live Log Streaming & Resource Guardrails | M3 complete |
| **M5** | `Restic` Local Two-Layer Backup & Restore Automation | M3 complete |
| **M6** | First-Wave Application Onboarding (`Akira`, `Tymora`, `FieldSense`) | M3–M5 complete; app repos ready |
| **M7** | Dedicated Linux Server Migration, VPN Admin Hardening & S3 Offsite Backups | M5–M6 verified in WSL2 |

---

## M0: Architecture Baseline & Decision Approvals

- **Status:** Architecture Review Updated (`ADR-001`–`ADR-010` **ACCEPTED**; awaiting final owner sign-off to begin M1)
- **Deliverables:**
  - `docs/architecture/system-architecture.md`
  - `docs/architecture/application-registration-contract.md`
  - `docs/architecture/application-lifecycle.md`
  - `docs/security/security-architecture.md`
  - `docs/api/api-design.md`
  - `docs/adr/adr-001` through `adr-010` + `docs/adr/README.md`
  - `docs/implementation-roadmap.md`
- **Acceptance Criteria:**
  - All `ADR-001`–`ADR-010` aligned with approved owner decisions and mandatory architecture rules.
  - M1 scope freeze and acceptance criteria locked prior to implementation.

---

## M1: Core Backend Foundation, Registry, Single-Admin Auth & Audit *(Scope Frozen)*

### Strict M1 Scope
**Included in M1:**
- FastAPI backend foundation (`ADR-002`, host-native in WSL2 per `SYS-01`).
- SQLite database (`ADR-004`, WAL mode).
- SQLAlchemy models and Alembic migrations.
- Application manifest validation (`hub-app.yaml` + `compose.yaml` contract rules, `ARC-01`, security restriction checks).
- Application registration and registry APIs (`/api/v1/apps` with cursor-based pagination `API-02` and RFC 9457 Problem Details errors `API-03`; registered apps never auto-exposed publicly).
- Single-admin authentication bootstrap (`SEC-02`; `HttpOnly`/`Secure`/`SameSite` session cookies per `SEC-01`).
- Audit event foundation (`audit_events` persisted for administrative actions; immutable via API).
- Automated tests (pytest suite covering migrations, validation, registry persistence, auth, authorization, and audit events).

**Explicitly Excluded from M1:**
- Docker deployment integration (and execution agent).
- Caddy routing implementation.
- Public domain configuration.
- Production HTTPS.
- Multi-user administration.
- Automated backup scheduling.
- Blue/green deployments.
- *(Note: Management frontend UI, `SOPS + age` secret storage, and Restic backup automation are also scheduled post-M1 so M1 stays strictly bounded to the items above.)*

### M1 Dependencies
- Owner approval of Milestone 0 updated docs and M1 start.
- Git initialization and Python 3.12 virtual environment in `/home/lovshik_ubuntu/Lovshik_Hub`.
- Resolution of M1 `OPEN IMPLEMENTATION DETAIL` items (`IMP-SEC-01`, `IMP-SEC-02`, `IMP-ARC-01`, `IMP-API-01`, `IMP-API-02`).

### M1 Acceptance Criteria
1. Hub starts successfully.
2. Database migrations work.
3. Valid application manifests can be registered.
4. Invalid manifests are rejected.
5. Duplicate application IDs are rejected.
6. Application registration survives a Hub restart.
7. Authentication protects management endpoints.
8. Unauthorized operations are rejected.
9. Audit events are generated for administrative actions.
10. Automated tests pass.

---

## M2: Multi-User RBAC, Operator Overrides, `SOPS+age` Secrets & Dashboard Shell

- **Deliverables:**
  - **Multi-User RBAC (`SEC-02`):** `viewer`, `operator`, and `admin` roles, user management endpoints, and scoped API tokens.
  - **Validated Operator Overrides (`ARC-03`, `ARC-02`):** Enforce strict 3-tier precedence (`Hub security restrictions > owner-approved operator overrides > manifest defaults`).
  - **Secrets Management (`SEC-05`):** `SOPS` + `age` integration with private keys stored strictly outside Git; write-only secrets API (`/api/v1/apps/{app_id}/secrets`).
  - **Management Dashboard Foundation (`ADR-003`):** Native Linux Node.js LTS + React + TypeScript + Vite SPA consuming cookie-authenticated `/api/v1` endpoints for login, app registry, overrides, and audit logs.
- **Dependencies:**
  - M1 complete and passing all 10 acceptance criteria.
  - Native Linux Node.js LTS + `npm`, `sops`, and `age` installed in WSL2.
- **Acceptance Criteria:**
  - Role enforcement blocks `viewer`/`operator` from admin-only endpoints with RFC 9457 `403 Forbidden`.
  - Operator overrides cannot weaken Hub-enforced security restrictions.
  - Secrets are encrypted via `SOPS + age` and never returned in plaintext via API or logs.
  - Vite frontend authenticates using `HttpOnly`/`SameSite` session cookies and displays registered apps and audit logs.

---

## M3: Restricted Execution Agent, Docker Compose Lifecycle & Caddy `*.localhost` Ingress

- **Deliverables:**
  - **Restricted Deployment Execution Agent (`SEC-04`, Mandatory Rules 4–7):** Separate local process communicating over a **local-only Unix socket with restrictive permissions**, accepting **validated structured operations only** (zero arbitrary shell execution), holding exclusive Docker boundary access.
  - **Docker Lifecycle & Inspection (`SYS-02`, `SYS-05`, `ADR-008`):** Docker Compose CLI lifecycle operations (`deploy`, `start`, `stop`, `restart`, explicit `rollback`), Docker SDK runtime inspection, Git checkout and OCI image source support, isolated `<app_id>_internal` networks, and `hub_ingress` attachment.
  - **State Machine & Provenance (`LC-01`, `LC-02`, `LC-03`):** Desired/actual state reconciliation, `FAILED` halt on failed health checks (explicit operator rollback only), immutable deployment provenance (source revision/digest, manifest version, config snapshot), and distinct `Unregister` (preserves volumes) vs. confirmed `Purge` (removes resources/data).
  - **Caddy Local Ingress (`ADR-005`, `SYS-03`, `SYS-04`):** Generate validated Caddyfile snippets and reload Caddy locally for `*.localhost` routing (only when explicitly enabled and healthy).
- **Dependencies:**
  - M2 complete.
  - Native Docker Engine + Compose v2 (`ADR-001`) and Caddy (`ADR-005`) installed inside WSL2.
- **Acceptance Criteria:**
  - A standalone sample app in an independent Git repository deploys end-to-end via the Unix socket execution agent, routes via `<app>.localhost` through Caddy, and records deployment provenance.
  - Hub API process has no direct Docker socket access; arbitrary shell inputs are impossible by design.
  - Failed health checks halt in `FAILED` state without automatic rollback; `Unregister` preserves volumes while `Purge` requires separate confirmation.

---

## M4: Observability, SSE Live Log Streaming & Resource Guardrails

- **Deliverables:**
  - **Docker SDK Telemetry (`SYS-02`):** Container health, CPU/memory, and host disk usage surfaced via `/api/v1/system/status` and dashboard views.
  - **Log Streaming (`API-01`):** Historical logs (`GET /logs`) and live **Server-Sent Events (`text/event-stream`)** log streaming (`GET /logs/stream`) relayed safely from the execution agent.
  - **WSL2 Resource Guardrails:** Default/max CPU and memory cgroup enforcement per stack protecting the 7.6 GiB WSL2 host.
- **Dependencies:**
  - M3 complete.
- **Acceptance Criteria:**
  - Dashboard renders live SSE container and deployment logs without polling loops.
  - Resource limits prevent single-app runaway memory consumption.

---

## M5: `Restic` Local Two-Layer Backup & Restore Automation

- **Deliverables:**
  - **Two-Layer Restic Backups (`BKP-01`, `BKP-02`, `ADR-010`):**
    - Layer 1: Hub SQLite consistent snapshot, `config/`, and SOPS-encrypted config secrets.
    - Layer 2: App volume backups + manifest-declared `pre_backup_hook` execution via the execution agent.
  - **Local Repository & Scheduling:** Initial Restic repository in `data/`, automated backup scheduling, retention policies, and audited restore workflow with confirmation safeguards.
- **Dependencies:**
  - M3 complete (`M4` recommended); `restic` installed in WSL2.
- **Acceptance Criteria:**
  - Automated scheduled backups produce encrypted incremental Restic snapshots locally without corrupting SQLite or active app DBs.
  - Clean restore drill successfully recovers Hub state and sample app volumes.

---

## M6: First-Wave Application Onboarding (`Akira`, `Tymora`, `FieldSense`)

- **Deliverables:**
  - `hub-app.yaml` added alongside `compose.yaml` in the independent repositories of **Akira**, **Tymora**, and **FieldSense** (preserving standalone `docker compose` independence).
  - App secrets encrypted via `SOPS + age` and any required non-HTTP TCP/UDP ports (`ARC-02`) explicitly approved via operator overrides.
  - Multi-app concurrent validation in WSL2 (`akira.localhost`, `tymora.localhost`, `fieldsense.localhost`).
- **Dependencies:**
  - M3–M5 complete; individual app repositories ready for onboarding.
- **Acceptance Criteria:**
  - `Akira`, `Tymora`, and `FieldSense` run concurrently with isolated internal networks, passing healthchecks, independent Caddy routes, and verified Restic backups.
  - All three apps remain runnable independently outside Lovshik Hub.

---

## M7: Dedicated Linux Server Migration, VPN Admin Hardening & S3 Offsite Backups

- **Deliverables:**
  - **`systemd` Production Packaging (`SYS-01`):** `systemd` unit files for Hub API and restricted deployment execution agent with restrictive Unix socket permissions (`SEC-04`).
  - **Production Caddy & HTTPS (`ADR-005`, `SEC-06`):** Public domain ACME TLS for routed apps; Hub admin interface bound/restricted strictly to **private VPN / SSH access** (`ufw`/`nftables` + Caddy rules).
  - **Offsite Backups (`BKP-02`):** Restic S3-compatible offsite backup target configured alongside local snapshots.
  - **Migration Drill & Cutover:** Restoring Hub backup + app backups onto the dedicated Linux server without modifying application code or manifests.
- **Dependencies:**
  - M5–M6 verified in WSL2; dedicated Ubuntu Linux server provisioned; VPN/SSH admin access configured.
- **Acceptance Criteria:**
  - Hub and onboarded applications run under `systemd` + native Docker Engine on the dedicated server with valid HTTPS and zero public admin exposure.
  - Offsite S3-compatible Restic backup and restore verification succeeds on the production server.
