# ADR-003: React, TypeScript, and Vite for Management Dashboard

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub needs an operator-facing management dashboard to register applications, trigger deployments and rollbacks, inspect desired vs. actual state, stream logs, and manage domains, secrets, and backups.

## Decision

Build the Lovshik Hub Management Dashboard as a **React + TypeScript + Vite** single-page application (SPA).

## Consequences

### Positive
- **Strong Typing:** TypeScript pairs cleanly with FastAPI's OpenAPI specification, enabling typed API clients and catching contract drift early.
- **Simple Deployment:** Vite compiles to static assets (`dist/`) that can be served directly by Caddy or FastAPI with zero Node.js runtime dependency in production.
- **Fast Local DX:** Vite provides rapid hot-module replacement during development.

### Negative / Trade-offs
- Requires installing **native Linux Node.js LTS and npm** inside WSL2 Ubuntu 24.04 (must not rely on the Windows host `npm` currently appearing via `/mnt/c/...` WSL interop).
- Frontend must remain strictly decoupled from Docker internals and communicate solely with the FastAPI control plane API.

## Alternatives Considered
- **Server-Rendered Templates (Jinja2/HTMX):** Rejected for rich interactive state views (live log streams, multi-app status dashboards, manifest editors).
- **Next.js (SSR):** Rejected as unnecessary operational complexity for an internal control-plane UI.
