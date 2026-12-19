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
- **M1 Static Validation Boundary:** At registration time (`M1`), Hub safely parses `hub-app.yaml` (rejecting duplicate YAML keys, unknown fields, invalid IDs/ports/resources, and literal secrets) and statically inspects the referenced `compose.yaml` for prohibited security-sensitive configuration—never executing `docker compose` or requiring Docker during registration.
- **Container-Scoped Backup Hooks (`M5`):** Declared `pre_backup_hook` commands cannot execute arbitrary host commands or shell strings; they execute only as structured, shell-free `docker exec` invocations inside the target app container.
- Applications **never become publicly accessible automatically upon registration**.

## Consequences

### Positive
- Preserves full independence: every application remains runnable locally using standard `compose.yaml` without Lovshik Hub.
- Enforces strict schema and security validation at registration without coupling M1 to Docker runtime execution.
- Keeps Hub free of application-specific business logic or database coupling.

### Negative / Trade-offs
- Requires maintaining a `hub-app.yaml` file alongside `compose.yaml` in each managed application repository.

## Open Implementation Details (Post-M1)
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-02 — M2/M3):** Exact `runtime.ports` host bind IP restriction field when owner approval is granted (`ARC-02`).
- **OPEN IMPLEMENTATION DETAIL (IMP-ARC-03 — M2):** Storage representation and diffing structure for operator overrides in SQLite and `config/`.
