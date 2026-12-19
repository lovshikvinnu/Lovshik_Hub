# ADR-007: Declarative Manifest Contract (`hub-app.yaml` + `compose.yaml`) for Application Integration

- **Status:** ACCEPTED
- **Date:** 2026-12-19
- **Deciders:** Project Owner
- **Related:** `ADR-006 (Accepted)`, `docs/architecture/application-registration-contract.md`

---

## Context

Because Lovshik Hub and each managed application live in independent Git repositories (`ADR-006`), the Hub needs a standardized, versioned interface to register, validate, build, route, and monitor applications without coupling to application business logic or data.

## Decision

Adopt a **declarative manifest contract** requiring **`hub-app.yaml` alongside `compose.yaml`** (`ARC-01 — ACCEPTED`) for the initial Compose deployment contract:
- Support both **Git repository checkouts and OCI image sources** (`SYS-05 — ACCEPTED`).
- Support explicitly declared **TCP/UDP ports** (`ARC-02 — ACCEPTED`), with host-port exposure requiring **owner-approved configuration**, while keeping Caddy HTTP/HTTPS routing separate.
- Support **validated operator overrides** (`ARC-03 — ACCEPTED`) under strict precedence:
  1. Hub-enforced security restrictions *(non-overridable)*
  2. Owner-approved operator overrides
  3. Application manifest defaults
- Applications **never become publicly accessible automatically upon registration**.

## Consequences

### Positive
- Preserves full independence: every application remains runnable locally using standard `compose.yaml` without Lovshik Hub.
- Enforces strict schema and security validation before any deployment occurs.
- Keeps Hub free of application-specific business logic or database coupling.

### Negative / Trade-offs
- Requires maintaining a `hub-app.yaml` file alongside `compose.yaml` in each managed application repository.

## Open Implementation Details
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-01):** Exact Compose override generation/merging mechanics so Hub injects `hub_ingress`, resource caps, and labels without mutating the repository's `compose.yaml`.
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-02):** Exact YAML/JSON schema fields for `runtime.ports` and owner-approval flags.
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-03):** Storage format and diffing structure for operator overrides in SQLite and `config/`.
