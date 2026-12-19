# Lovshik Hub — Implementation Roadmap (M0–M7)

> **Document Status:** Milestone 0 (Finalized M1 Implementation Baseline — M1 Scope Frozen)  
> **Last Updated:** 2026-12-19

---

## Overview

| Milestone | Focus | Primary Dependencies |
| :--- | :--- | :--- |
| **M0** | Architecture Baseline, Decision Approvals & M1 Detail Resolution | Complete (`ADR-001`–`ADR-010` ACCEPTED; M1 details resolved) |
| **M1** | Core Backend Foundation, Registry, Single-Admin Auth & Audit *(Scope Frozen)* | Owner approval to begin M1 |
| **M2** | Multi-User RBAC, Operator Overrides, `SOPS+age` Secrets & Dashboard Shell | M1 complete |
| **M3** | Restricted Execution Agent, Docker Compose Lifecycle & Caddy `*.localhost` Ingress | M2 complete; Docker + Caddy installed in WSL2 |
| **M4** | Observability, SSE Live Log Streaming & Resource Guardrails | M3 complete |
| **M5** | `Restic` Local Two-Layer Backup & Restore Automation | M3 complete |
| **M6** | First-Wave Application Onboarding (`Akira`, `Tymora`, `FieldSense`) | M3–M5 complete; app repos ready |
| **M7** | Dedicated Linux Server Migration, VPN Admin Hardening & S3 Offsite Backups | M5–M6 verified in WSL2 |

---

## M0: Architecture Baseline & M1 Implementation-Detail Resolution

- **Status:** Documentation Finalized (awaiting owner approval to begin M1)
- **Deliverables:**
  - `docs/architecture/system-architecture.md`
  - `docs/architecture/application-registration-contract.md`
  - `docs/architecture/application-lifecycle.md`
  - `docs/security/security-architecture.md`
  - `docs/api/api-design.md`
  - `docs/adr/adr-001` through `adr-010` + `docs/adr/README.md` (with ADR-005 historical clarification)
  - `docs/implementation-roadmap.md`
- **Acceptance Criteria:**
  - All `ADR-001`–`ADR-010` aligned with approved owner decisions and mandatory architecture rules.
  - All M1 implementation details resolved (`SameSite=Lax`, `HttpOnly`, `Secure` prod + localhost dev test strategy, CSRF, 12h/30m sessions, Argon2id, CLI bootstrap/rotation, static manifest + Compose inspection grammar, Base64URL cursor pagination, RFC 9457 `urn:lovshik-hub:problem:<slug>` error registry).

---

## M1: Core Backend Foundation, Registry, Single-Admin Auth & Audit *(Scope Frozen)*

### Strict M1 Scope
**Included in M1:**
- FastAPI backend foundation (`ADR-002`, host-native in WSL2 per `SYS-01`).
- SQLite database (`ADR-004`, WAL mode).
- SQLAlchemy models and Alembic migrations (`users`, `sessions`, `apps`, `audit_events`).
- Static application manifest and Compose security inspection (`hub-app.yaml` + static `compose.yaml` grammar; safe YAML parsing, duplicate-key rejection, unknown-field rejection, schema version/ID/port/resource checks, literal secret rejection — **no Docker or `docker compose` execution required**).
- Application registration and registry APIs (`/api/v1/apps` with Base64URL `(created_at, id)` cursor pagination default `50`/max `200`, RFC 9457 `application/problem+json` errors, non-destructive unregister, and zero automatic public exposure).
- Single-admin CLI authentication bootstrap (`python -m hub.cli admin bootstrap --username ...` & `rotate-password`, interactive `getpass`, Argon2id, no default credentials, no public setup endpoint) and server-side cookie/CSRF session auth (`HttpOnly=true`, `SameSite=Lax`, `Secure=true` in prod, 12h absolute / 30m idle timeout, password rotation revokes all sessions).
- Audit event foundation (`audit_events` persisted for CLI and API administrative actions; append-only via API).
- Automated tests (pytest suite covering migrations, manifest/Compose validation, registry persistence, auth/CSRF/session expiration, CLI bootstrap/rotation, authorization, pagination/RFC 9457 errors, and audit events).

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
- Owner approval to begin Milestone 1.
- Python 3.12 virtual environment and pinned project dependencies in `/home/lovshik_ubuntu/Lovshik_Hub`.
- All M1 implementation details are resolved; no M1 design blockers remain.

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
  - **Management Dashboard Foundation (`ADR-003`):** Native Linux Node.js LTS + React + TypeScript + Vite SPA consuming cookie/CSRF-authenticated `/api/v1` endpoints for login, app registry, overrides, and audit logs.
- **Dependencies:**
  - M1 complete and passing all 10 acceptance criteria.
  - Native Linux Node.js LTS + `npm`, `sops`, and `age` installed in WSL2.
  - Post-M1 details resolved: `IMP-ARC-03`, `IMP-SEC-04`.
- **Acceptance Criteria:**
  - Role enforcement blocks `viewer`/`operator` from admin-only endpoints with RFC 9457 `403 Forbidden`.
  - Operator overrides cannot weaken Hub-enforced security restrictions.
  - Secrets are encrypted via `SOPS + age` and never returned in plaintext via API or logs.
  - Vite frontend authenticates using `HttpOnly`/`SameSite=Lax` session cookies + `X-CSRF-Token` and displays registered apps and audit logs.

---

## M3: Restricted Execution Agent, Docker Compose Lifecycle & Caddy `*.localhost` Ingress

- **Deliverables:**
  - **Restricted Deployment Execution Agent (`SEC-04`, Mandatory Rules 4–7):** Separate local process communicating over a **local-only Unix socket with restrictive permissions**, accepting **validated structured operations only** (zero arbitrary shell execution), holding exclusive Docker boundary access.
  - **Docker Lifecycle & Inspection (`SYS-02`, `SYS-05`, `ADR-008`):** Docker Compose CLI lifecycle operations (`deploy`, `start`, `stop`, `restart`, explicit `rollback`), Docker SDK runtime inspection, Git checkout and OCI image source support, deployment-time `docker compose config` validation, isolated `<app_id>_internal` networks, and `hub_ingress` attachment.
  - **State Machine, Provenance & Safeguards (`LC-01`, `LC-02`, `LC-03`):** Desired/actual state reconciliation, `FAILED` halt on failed health checks (explicit operator rollback only), immutable deployment provenance (source revision/digest, manifest version, config snapshot), and distinct non-destructive `Unregister` vs. explicitly confirmed, separately authorized/audited `Purge`.
  - **Caddy Local Ingress (`ADR-005`, `SYS-03`, `SYS-04`):** Generate validated Caddyfile snippets and reload Caddy locally for `*.localhost` routing (only when explicitly enabled and healthy).
- **Dependencies:**
  - M2 complete.
  - Native Docker Engine + Compose v2 (`ADR-001`) and Caddy (`ADR-005`) installed inside WSL2.
  - Post-M1 details resolved: `IMP-SYS-01`–`IMP-SYS-05`, `IMP-SEC-03`, `IMP-LC-01`–`IMP-LC-03`, `IMP-ARC-02`.
- **Acceptance Criteria:**
  - A standalone sample app in an independent Git repository deploys end-to-end via the Unix socket execution agent, routes via `<app>.localhost` through Caddy, and records deployment provenance.
  - Hub API process has no direct Docker socket access; arbitrary shell inputs are impossible by design.
  - Failed health checks halt in `FAILED` state without automatic rollback; `Unregister` preserves volumes and never implicitly triggers `Purge`, while `Purge` requires explicit confirmation and separate authorization/auditing.

---

## M4: Observability, SSE Live Log Streaming & Resource Guardrails

- **Deliverables:**
  - **Docker SDK Telemetry (`SYS-02`):** Container health, CPU/memory, and host disk usage surfaced via `/api/v1/system/status` and dashboard views.
  - **Log Streaming (`API-01`):** Historical logs (`GET /logs`) and live **Server-Sent Events (`text/event-stream`)** log streaming (`GET /logs/stream`) relayed safely from the execution agent.
  - **WSL2 Resource Guardrails:** Default/max CPU and memory cgroup enforcement per stack protecting the 7.6 GiB WSL2 host.
- **Dependencies:**
  - M3 complete; `IMP-API-03` resolved.
- **Acceptance Criteria:**
  - Dashboard renders live SSE container and deployment logs without polling loops.
  - Resource limits prevent single-app runaway memory consumption.

---

## M5: `Restic` Local Two-Layer Backup & Restore Automation

- **Deliverables:**
  - **Two-Layer Restic Backups (`BKP-01`, `BKP-02`, `ADR-010`):**
    - Layer 1: Hub SQLite consistent snapshot, `config/`, and SOPS-encrypted config secrets.
    - Layer 2: App volume backups + container-scoped structured `pre_backup_hook` execution (`docker exec`, `shell=False`) via the execution agent (zero arbitrary host commands).
  - **Local Repository & Scheduling:** Initial Restic repository in `data/`, automated backup scheduling, retention policies, and audited restore workflow with confirmation safeguards.
- **Dependencies:**
  - M3 complete (`M4` recommended); `restic` installed in WSL2; `IMP-BKP-01`, `IMP-BKP-02` resolved.
- **Acceptance Criteria:**
  - Automated scheduled backups produce encrypted incremental Restic snapshots locally without corrupting SQLite or active app DBs, and manifest backup hooks never execute host shell commands.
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
  - **Production Caddy & HTTPS (`ADR-005`, `SEC-06`):** Public domain ACME TLS for routed apps; Hub admin interface bound/restricted strictly to **private VPN / SSH access** (`ufw`/`nftables` + Caddy rules; `Secure=true` cookies mandatory).
  - **Offsite Backups (`BKP-02`):** Restic S3-compatible offsite backup target configured alongside local snapshots.
  - **Migration Drill & Cutover:** Restoring Hub backup + app backups onto the dedicated Linux server without modifying application code or manifests.
- **Dependencies:**
  - M5–M6 verified in WSL2; dedicated Ubuntu Linux server provisioned; VPN/SSH admin access configured; `IMP-SEC-05` resolved.
- **Acceptance Criteria:**
  - Hub and onboarded applications run under `systemd` + native Docker Engine on the dedicated server with valid HTTPS and zero public admin exposure.
  - Offsite S3-compatible Restic backup and restore verification succeeds on the production server.
