# Lovshik Hub — Application Lifecycle Architecture

> **Document Status:** Milestone 0 (Reviewed & Updated Baseline — `LC-01`, `LC-02`, `LC-03`, `SYS-02` ACCEPTED)  
> **Last Updated:** 2026-12-19  
> **Implementation Note:** Docker lifecycle execution is **excluded from M1** and scheduled for M3 (`implementation-roadmap.md`). M1 tracks initial `REGISTERED` state and non-destructive unregistration only.

---

## 1. Desired State vs. Actual State

Lovshik Hub tracks two distinct state dimensions per registered application in SQLite (`ADR-004 — ACCEPTED`):

1. **Desired State (`desired_state`):** Authoritative operator intent persisted in Hub metadata (`registered`, `running`, `stopped`). Updated only by explicit operator or authorized API actions.
2. **Actual State (`actual_state`):** Observed runtime state reported from Docker SDK inspection (`SYS-02 — ACCEPTED`) and healthcheck verification (`REGISTERED`, `DEPLOYING`, `RUNNING_HEALTHY`, `DEGRADED`, `STOPPED`, `FAILED`, `UNKNOWN`).

### Reconciliation Principle
- Background inspection (M3+) compares `desired_state` against `actual_state`.
- Hub never silently mutates `desired_state` on container failure; unexpected crashes transition `actual_state` to `DEGRADED` or `FAILED` and emit audit events.

---

## 2. Lifecycle State Machine (`actual_state`)

```text
                    +------------------+
         register   |                  |  unregister (non-destructive)
      ------------->|    REGISTERED    |-----------------------------> [Unregistered]
                    |                  |
                    +--------+---------+
                             | deploy / start (M3+)
                             v
                    +------------------+
                    |    DEPLOYING     |<--------------------+
                    | (Compose CLI)    |                     | explicit redeploy /
                    +---+----------+---+                     | explicit rollback
                        |          |                         |
       healthcheck OK   |          | build/startup/health    |
                        v          | failure (LC-01)         |
            +-----------+------+   |   +------------------+  |
            | RUNNING_HEALTHY  |   +-->|      FAILED      |--+
            +---+----------+---+       +--------+---------+
                |          |                    ^
   health fail  |          | stop               | fatal runtime crash
                v          v                    |
      +---------+---+  +---+--------------+     |
      |  DEGRADED   |  |     STOPPED      |-----+
      +-------------+  +---+--------------+
                |          ^      |
                +----------+      | unregister (preserves data) /
                   stop           | explicit purge (separate confirmation)
                                  v
                           [Unregistered / Purged]
```

### State Definitions

| State | Meaning | Routed via Caddy? |
| :--- | :--- | :--- |
| `REGISTERED` | Manifest validated and stored in Hub DB; no containers running; **never publicly exposed**. | **No** |
| `DEPLOYING` | Execution agent pulls/builds source, resolves config precedence + `SOPS` secrets, runs `docker compose`, awaits healthchecks. | Only if prior healthy release stays active or after readiness |
| `RUNNING_HEALTHY` | Required containers running and passing healthchecks. | Only if routing is explicitly enabled (`routing.enabled`) |
| `DEGRADED` | Containers running, but healthchecks failing or a service is unhealthy. | Configurable (`503` or warning) |
| `STOPPED` | Containers stopped via `docker compose down`/`stop`; persistent volumes preserved (`LC-03`). | **No** |
| `FAILED` | Build, startup, or healthcheck failed (`LC-01`). Deployment halted; requires explicit operator action. | **No** (unless prior release kept untouched on pre-cutover failure) |
| `UNKNOWN` | Execution agent or Docker daemon unreachable during inspection. | Preserved until reconciled |

---

## 3. Allowed Transitions & Unregister vs. Purge Safeguards (`LC-03 — ACCEPTED`)

| From State | Action / Event | To State | Preconditions / Guardrails |
| :--- | :--- | :--- | :--- |
| *(none)* | `register` | `REGISTERED` | Static `hub-app.yaml` + `compose.yaml` check passes; unique `app.id`; audit event recorded. |
| `REGISTERED` | `deploy` | `DEPLOYING` | Required `SOPS` secrets present; source ref or OCI digest specified; per-app lock acquired (M3+). |
| `REGISTERED` | `unregister` | *(removed)* | Non-destructive removal of Hub registration record only; audit event recorded. |
| `DEPLOYING` | `healthcheck_pass` | `RUNNING_HEALTHY` | Healthchecks pass; if routing enabled, Caddy snippet validated & reloaded (`SYS-03`). |
| `DEPLOYING` | `deploy_error` / `healthcheck_timeout` | `FAILED` | Deployment halts in `FAILED` (`LC-01`); logs captured; audit event recorded. |
| `RUNNING_HEALTHY` | `healthcheck_fail` | `DEGRADED` | Consecutive health failures exceed threshold. |
| `RUNNING_HEALTHY` | `deploy` / `rollback` | `DEPLOYING` | Per-app lifecycle lock acquired. |
| `RUNNING_HEALTHY` | `stop` | `STOPPED` | `desired_state` set to `stopped`; Caddy snippet removed/disabled and reloaded. |
| `DEGRADED` | `healthcheck_pass` | `RUNNING_HEALTHY` | Recovery observed via Docker SDK inspection. |
| `DEGRADED` | `stop` / `rollback` | `STOPPED` / `DEPLOYING` | Explicit operator action. |
| `STOPPED` | `start` / `deploy` | `DEPLOYING` | Secrets and stack configuration verified. |
| `STOPPED` | `unregister` | *(removed)* | Non-destructive: removes Hub registration & Caddy route; **persistent volumes preserved (`LC-03`)**. |
| `STOPPED` | `purge` | *(removed)* | Separate destructive operation (`M3+`): requires explicit confirmation, separate admin authorization, and separate audit event. |
| `FAILED` | `deploy` / `rollback` | `DEPLOYING` | **Explicit operator action required (`LC-01`)**; no automatic rollback. |
| `FAILED` | `stop` | `STOPPED` | Stops failed containers while preserving persistent volumes. |

### Unregister vs. Purge Safeguards (`LC-03 — ACCEPTED`)
1. **Unregister is strictly non-destructive:** `DELETE /api/v1/apps/{app_id}` removes Lovshik Hub management registration and routing metadata **without destroying persistent volumes or application data**. Active/running apps (`RUNNING_HEALTHY`, `DEPLOYING`, `DEGRADED`) must be stopped before unregistering (`409 Conflict` otherwise).
2. **Purge is a separate destructive operation:** `POST /api/v1/apps/{app_id}/purge` (M3+) is completely distinct from unregistration and removes associated Docker containers, networks, and persistent volumes.
3. **Explicit confirmation required:** Purge requests without a valid explicit confirmation payload (e.g., matching `app_id` and confirmation flag/token) MUST be rejected (`422 Unprocessable Entity`, `code: "PURGE_CONFIRMATION_REQUIRED"`).
4. **Separately authorized and audited:** Purge requires `admin` authorization and emits a dedicated `app.purge` audit event recording the actor and destroyed resources.
5. **No implicit chaining:** The API MUST NEVER implicitly invoke `purge` from `unregister`.

### Concurrency Locking
- Only **one** mutating lifecycle operation (`deploy`, `start`, `stop`, `restart`, `rollback`, `purge`) may execute per `app.id` at a time. Concurrent requests receive `409 Conflict` (`code: "STATE_OR_LOCK_CONFLICT"`).

---

## 4. Failure Handling (`LC-01 — ACCEPTED`)

1. **Pre-Flight Failures:** Invalid manifests, missing `SOPS` secrets, disallowed security overrides, or port/domain conflicts fail before stopping any running containers.
2. **Failed Health Checks (`LC-01 — ACCEPTED`):**
   - If health checks fail during deployment, deployment **halts in the `FAILED` state**.
   - **Automatic rollback is NOT performed.** Rollback requires explicit operator action so operators can inspect failure logs and verify database migration safety before reverting.
3. **Agent / Docker Unavailability:**
   - Hub marks `actual_state = UNKNOWN`, refuses mutating lifecycle calls with RFC 9457 `503 Service Unavailable` (`code: "AGENT_UNAVAILABLE"`), and preserves `desired_state`.

---

## 5. Deployment & Rollback Principles (`LC-02 — ACCEPTED`, Mandatory Rule 3)

### 5.1 Mandatory Deployment History Provenance
Every deployment record in SQLite MUST permanently capture:
- `deployment_id`, `app_id`, timestamp, and triggering actor.
- **Source revision** (Git commit SHA) **or OCI image digest**.
- **Manifest version** (`schema_version`) and snapshot/hash of the **relevant deployment configuration** (effective resolved config excluding plaintext secrets).
- Final outcome (`succeeded`, `failed`, `rolled_back`) and captured build/startup log references.

### 5.2 Phase 1 Cutover Model (`LC-02 — ACCEPTED`)
- **Brief downtime is acceptable in Phase 1** during `docker compose` container recreation (`up -d --remove-orphans`).
- **Blue/green zero-downtime deployments are deferred** beyond Phase 1.

### 5.3 Structured Execution Boundary (`SEC-04 — ACCEPTED`, Mandatory Rules 4–7)
- The Hub API never invokes arbitrary shell commands or Docker directly.
- It sends a **validated structured operation** over the local-only Unix socket to the deployment execution agent, which executes `docker compose` CLI with fixed argument templates (`shell=False`).

### 5.4 Open Implementation Details (Post-M1)
- **OPEN IMPLEMENTATION DETAIL (IMP-LC-01 — M3):** Default health-check polling interval and maximum startup wait timeout before transitioning `DEPLOYING -> FAILED` (`LC-01`).
- **OPEN IMPLEMENTATION DETAIL (IMP-LC-02 — M3):** Exact explicit confirmation payload/token schema required for `POST /api/v1/apps/{app_id}/purge` (`LC-03`).
- **OPEN IMPLEMENTATION DETAIL (IMP-LC-03 — M3):** Number of prior local Docker image tags retained per app for explicit operator rollbacks.
