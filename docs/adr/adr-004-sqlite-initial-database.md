# ADR-004: SQLite as Initial Control Plane Metadata Database

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub needs persistent storage for control plane metadata: registered applications, manifest snapshots, deployment history, desired/actual state tracking, operator accounts/tokens, backup records, and audit logs. This metadata is low-volume and single-node in scope.

In WSL2 Ubuntu 24.04, PostgreSQL is not installed, whereas Python 3.12 includes built-in `sqlite3` (`3.45.1` via `libsqlite3-0`).

## Decision

Use **SQLite** as the initial database for the Lovshik Hub control plane.

## Consequences

### Positive
- **Zero Operational Overhead:** No separate database daemon required to start the Hub; minimal memory footprint within the 7.6 GiB WSL2 limit.
- **Simple Backups & Migration:** Consistent file-based backups (`.backup` API / WAL checkpointing) and straightforward copying when migrating from WSL2 to a dedicated Linux server.
- **Future Portability:** Using an ORM and migration tool (e.g., SQLAlchemy + Alembic) keeps a clean upgrade path to PostgreSQL if concurrency or multi-node requirements grow.

### Negative / Trade-offs
- Requires **WAL mode** (`PRAGMA journal_mode=WAL`) and proper busy timeouts to handle concurrent API reads and background reconciler/deployment writes cleanly.
- Not suitable for multi-host horizontal scaling of the Hub control plane without migrating to PostgreSQL.
- **Scope Boundary:** This decision applies *only* to Lovshik Hub's own metadata database. Managed apps (`Akira`, `Tymora`, `FieldSense`) retain full freedom to run PostgreSQL or their own databases inside their isolated stacks.

## Alternatives Considered
- **PostgreSQL for Hub Metadata Initially:** Deferred; adds unnecessary memory and service-bootstrap overhead during Milestone 1–2 while single-node SQLite meets all control-plane throughput needs.
