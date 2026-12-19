# ADR-009: Control Plane Authentication, Restricted Execution Agent, and Secrets Boundary

- **Status:** ACCEPTED
- **Date:** 2026-12-19
- **Deciders:** Project Owner
- **Related:** `ADR-002 (Accepted)`, `docs/security/security-architecture.md`

---

## Context

Lovshik Hub manages Docker containers, proxy routes, and application secrets. Exposing raw Docker socket access or arbitrary shell execution directly inside the web-facing FastAPI process creates an unacceptably large blast radius.

## Decision

Adopt a defense-in-depth security architecture with the following controls:
1. **Separated Execution Boundary (`SEC-04 — ACCEPTED`):** Separate the **Hub API** (`FastAPI`) from a **restricted deployment execution agent**.
   - Docker access is restricted strictly to the execution boundary.
   - The deployment agent communicates through a **local-only Unix socket with restrictive permissions**.
   - The Hub API must **not** expose arbitrary shell execution, and the deployment agent accepts **validated structured operations only**.
2. **Authentication & Session Model (`SEC-01`, `SEC-02`, `SEC-03 — ACCEPTED`):**
   - Browser authentication uses **`HttpOnly`, `Secure`, and `SameSite` session cookies**.
   - **Single local admin bootstrap in M1**; **multi-user RBAC in M2**.
   - Centralized ForwardAuth/SSO is **deferred**.
3. **Secrets Management (`SEC-05 — ACCEPTED`):** Use **`SOPS` + `age`** for encrypted configuration secrets; private `age` keys **must remain outside Git**.
4. **Admin Network Exposure (`SEC-06 — ACCEPTED`):** Admin interface is accessible through **private VPN / SSH access** (and localhost in WSL2 dev)—not exposed to the public internet in the initial release.
5. **Audit Trail:** Every privileged operation must produce an immutable audit event (founded in M1).

## Consequences

### Positive
- Isolates the web/API attack surface from Docker daemon privileges.
- Enforces encrypted-at-rest secrets and private key hygiene before real applications are onboarded.
- Guarantees full auditability of administrative and lifecycle operations from M1 onward.

### Negative / Trade-offs
- Introduces an IPC boundary (local Unix socket) between Hub API and the execution agent starting in M3 (with M1 focused solely on API, DB, registry, single-admin auth, and audit foundation).

## Open Implementation Details
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-01 through IMP-SEC-05):** Exact `SameSite` mode (`Lax`/`Strict`) + CSRF token strategy, M1 admin bootstrap CLI/env contract, Unix socket path and `0660` ownership model, `age` key host path, and server firewall/VPN bind template.
