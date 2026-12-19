# Lovshik Hub — Architecture Decision Records (ADR) Index

This directory tracks architectural decisions for **Lovshik Hub**.

- **Accepted:** Formally approved by the project owner (ADR-001–ADR-006 from the initial baseline; ADR-007–ADR-010 approved in the Milestone 0 architecture review).

| ADR | Title | Status | Scope |
| :--- | :--- | :--- | :--- |
| [ADR-001](adr-001-native-docker-in-wsl2.md) | Native Docker Engine Inside WSL2 as Container Runtime | **Accepted** | Execution Runtime |
| [ADR-002](adr-002-fastapi-python-backend.md) | FastAPI and Python 3.12 for Control Plane Backend | **Accepted** | Control Plane API |
| [ADR-003](adr-003-react-typescript-vite-ui.md) | React, TypeScript, and Vite for Management Dashboard | **Accepted** | Management UI |
| [ADR-004](adr-004-sqlite-initial-database.md) | SQLite as Initial Control Plane Metadata Database | **Accepted** | Metadata Persistence |
| [ADR-005](adr-005-caddy-reverse-proxy.md) | Caddy as Initial Reverse Proxy and TLS Termination Layer | **Accepted** | Ingress & TLS |
| [ADR-006](adr-006-independent-git-repositories.md) | Independent Git Repositories per Managed Application | **Accepted** | Repository Strategy |
| [ADR-007](adr-007-declarative-app-manifest.md) | Declarative Manifest Contract (`hub-app.yaml` + `compose.yaml`) for Application Integration | **ACCEPTED** | App Contract |
| [ADR-008](adr-008-compose-project-isolation.md) | Docker Compose Project-Per-Application Isolation & Lifecycle Model | **ACCEPTED** | Isolation & Lifecycle |
| [ADR-009](adr-009-security-rbac-docker-boundary.md) | Control Plane Authentication, Restricted Execution Agent, and Secrets Boundary | **ACCEPTED** | Security |
| [ADR-010](adr-010-backup-restore-migration.md) | Two-Layer Backup (`Restic`), Restore, and Server Migration Strategy | **ACCEPTED** | Backup & Migration |
