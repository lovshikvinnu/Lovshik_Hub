# ADR-006: Independent Git Repositories per Managed Application

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub will host multiple applications (**Akira**, **Tymora**, **FieldSense**, and future services) that are developed independently with distinct release cadences, tech stacks, and lifecycles.

## Decision

Maintain **independent Git repositories** for Lovshik Hub and for each managed application. Applications are never merged into a single monolithic source repository with Lovshik Hub.

## Consequences

### Positive
- **True Loose Coupling:** Each application retains independent commit history, CI workflows, dependency trees, and contributor access controls.
- **Portable Deployability:** Any application can be developed, tested, and launched independently without requiring Lovshik Hub's codebase.
- **Independent Rollbacks:** Deploying or rolling back `Akira` never forces a release or Git revert on `Tymora` or `Lovshik_Hub`.

### Negative / Trade-offs
- Requires a formal **Application Registration Contract** (`ADR-007 — Proposed`) so Lovshik Hub knows how to fetch, build, route, healthcheck, and back up each external repository cleanly.
- Cross-cutting contract changes (e.g., manifest schema upgrades) must be versioned cleanly (`schema_version`) across repositories.

## Alternatives Considered
- **Monorepo (`hub/` + all app source code in one repo):** Rejected because it couples application development cycles to infrastructure changes and violates application independence.
