# ADR-009: Control Plane Authentication, Restricted Execution Agent, and Secrets Boundary

- **Status:** ACCEPTED
- **Date:** 2026-12-19
- **Deciders:** Project Owner
- **Related:** `ADR-002 (Accepted)`, `docs/security/security-architecture.md`, `docs/api/api-design.md`

---

## Context

Lovshik Hub manages Docker containers, proxy routes, and application secrets. Exposing raw Docker socket access or arbitrary shell execution directly inside the web-facing FastAPI process creates an unacceptably large blast radius.

## Decision

Adopt a defense-in-depth security architecture with the following controls:
1. **Separated Execution Boundary (`SEC-04 — ACCEPTED`):** Separate the **Hub API** (`FastAPI`) from a **restricted deployment execution agent** (`M3`).
   - Docker access is restricted strictly to the execution boundary.
   - The deployment agent communicates through a **local-only Unix socket with restrictive permissions**.
   - The Hub API must **not** expose arbitrary shell execution, and the deployment agent accepts **validated structured operations only**.
2. **Authentication & Session Model (`SEC-01`, `SEC-02`, `SEC-03 — ACCEPTED`):**
   - Browser authentication uses **server-side session records** with **`HttpOnly=true`, `SameSite=Lax`, and `Secure=true`** (in production) session cookies, **12-hour** absolute lifetime, **30-minute** configurable idle timeout, and **CSRF token protection** on state-changing requests.
   - Passwords are hashed with **Argon2id**; password rotation revokes all existing sessions.
   - **Single local admin bootstrap in M1** via interactive CLI only (no default credentials and no publicly accessible setup endpoint); **multi-user RBAC in M2**.
   - Centralized ForwardAuth/SSO is **deferred**.
3. **API Error & Pagination Conventions (`API-02`, `API-03 — ACCEPTED`):**
   - Collection endpoints use **Base64URL cursor-based pagination** ordered by `(created_at, id)` (`limit` default `50`, max `200`, invalid cursors rejected with `400`).
   - API errors use **RFC 9457 Problem Details** (`application/problem+json`) with canonical `urn:lovshik-hub:problem:<slug>` types and a centralized error code registry.
4. **Secrets Management (`SEC-05 — ACCEPTED`):** Use **`SOPS` + `age`** (`M2`) for encrypted configuration secrets; private `age` keys **must remain outside Git**.
5. **Admin Network Exposure (`SEC-06 — ACCEPTED`):** Admin interface is accessible through **private VPN / SSH access** (and localhost in WSL2 dev)—not exposed to the public internet in the initial release.
6. **Audit Trail:** Every privileged operation must produce an immutable audit event (founded in M1).

## Consequences

### Positive
- Isolates the web/API attack surface from Docker daemon privileges.
- Establishes a concrete, testable M1 authentication, CLI bootstrap, pagination, error, and audit baseline without prematurely building M2–M3 infrastructure.
- Enforces encrypted-at-rest secrets and private key hygiene before real applications are onboarded.

### Negative / Trade-offs
- Requires an explicit local CLI step to bootstrap the first admin account before API login is possible.

## Open Implementation Details (Post-M1)
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-03 — M3):** Unix socket path, OS user/group separation, and IPC message framing between Hub API and execution agent.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-04 — M2):** `age` private key host path and SOPS directory layout under `config/`.
- **OPEN IMPLEMENTATION DETAIL (IMP-SEC-05 — M7):** Dedicated server firewall (`ufw`/`nftables`) and Caddy VPN/SSH bind template.
