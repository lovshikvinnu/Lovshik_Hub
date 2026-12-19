# ADR-008: Docker Compose Project-Per-Application Isolation & Lifecycle Model

- **Status:** ACCEPTED
- **Date:** 2026-12-19
- **Deciders:** Project Owner
- **Related:** `ADR-001 (Accepted)`, `ADR-005 (Accepted)`, `docs/architecture/system-architecture.md`, `docs/architecture/application-lifecycle.md`

---

## Context

Running multiple independent applications (**Akira**, **Tymora**, **FieldSense**) on a single Docker Engine host (initially WSL2, later a dedicated Linux server) requires strict runtime isolation, deterministic lifecycle transitions, and predictable Caddy routing.

## Decision

Run each registered application as an **isolated Docker Compose v2 project (`lovshik-app-<app_id>`)** with:
1. **Execution Tooling (`SYS-02 — ACCEPTED`):** Use **Docker Compose CLI** for lifecycle operations (`up`, `down`, `stop`, `restart`) and **Docker SDK** (`docker-py`) for runtime inspection, strictly behind the restricted execution boundary.
2. **Network Segmentation:** Dedicated private internal bridge network (`<app_id>_internal`) per app; only explicitly routed HTTP services attach to `hub_ingress`.
3. **Caddy Configuration (`SYS-03`, `SYS-04 — ACCEPTED`):** Generate **validated Caddyfile configuration snippets** and reload Caddy through its local administrative mechanism, using **`*.localhost`** in local development.
4. **Failure & Cutover Policy (`LC-01`, `LC-02 — ACCEPTED`):**
   - Failed health checks halt deployment in **`FAILED`** state; rollback requires **explicit operator action**.
   - **Brief downtime is acceptable in Phase 1**; blue/green deployments are deferred.
5. **Unregister vs. Purge Safeguards (`LC-03 — ACCEPTED`):**
   - **Unregister** is strictly non-destructive (removes Hub registration metadata only; preserves persistent volumes and app data).
   - **Purge** is a separate destructive operation requiring explicit confirmation, separate authorization, and separate auditing. Unregister never implicitly invokes purge.
6. **Deployment Provenance:** Deployment history records source revision or image digest, manifest version, and relevant deployment configuration.

## Consequences

### Positive
- Strong lateral isolation between application stacks and databases.
- Simple, deterministic failure handling with no surprising automated rollbacks over incompatible DB migrations.
- Protects persistent data from accidental deletion during unregistration.

### Negative / Trade-offs
- Phase 1 container recreation incurs brief service interruption during redeploys (deferred until blue/green phase).

## Open Implementation Details (Post-M1)
- **OPEN IMPLEMENTATION DETAIL (IMP-SYS-02 / IMP-SYS-03 — M3):** Exact Compose subprocess timeout/buffering handling and Caddy snippet reload invocation path.
- **OPEN IMPLEMENTATION DETAIL (IMP-LC-01 / IMP-LC-02 / IMP-LC-03 — M3):** Health-check timeout ceiling, explicit confirmation payload schema for `Purge`, and retained rollback image count.
