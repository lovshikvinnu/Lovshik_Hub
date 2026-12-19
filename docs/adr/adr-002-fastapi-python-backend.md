# ADR-002: FastAPI and Python 3.12 for Control Plane Backend

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub requires a backend API and orchestration engine capable of validating application manifests, coordinating asynchronous Docker lifecycle operations, streaming container logs, managing Caddy routes, and exposing typed REST APIs to a web dashboard and automation clients.

The WSL2 Ubuntu 24.04 environment already includes **Python 3.12.3**, `pip 24.0`, and `python3-venv`.

## Decision

Build the Lovshik Hub control plane backend using **FastAPI on Python 3.12**.

## Consequences

### Positive
- **Baseline Alignment:** Python 3.12.3 is already installed and verified in the target WSL2 environment.
- **Schema Validation:** Pydantic v2 (native to FastAPI) provides strict validation for application manifests (`hub-app.yaml`) and API payloads.
- **Async & Streaming Support:** Supports non-blocking HTTP handlers, WebSockets/SSE for live deployment and container log streaming, and auto-generated OpenAPI documentation.
- **Ecosystem:** Mature libraries for Docker integration, SQLite/PostgreSQL (`SQLAlchemy`, `Alembic`), cryptography, and subprocess orchestration.

### Negative / Trade-offs
- Long-running orchestration tasks (container builds, backups) must be carefully offloaded from the event loop to background workers/async tasks with per-app locking so API responsiveness is preserved.

## Alternatives Considered
- **Node.js / TypeScript Backend:** Rejected because native Linux Node.js is not yet installed in WSL2 and Python 3.12 aligns better with infrastructure scripting and the owner's stack preference.
- **Go:** Rejected to optimize initial velocity and leverage existing Python 3.12 tooling.
