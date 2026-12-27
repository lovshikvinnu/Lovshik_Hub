# ADR-005: Caddy as Initial Reverse Proxy and TLS Termination Layer

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub hosts multiple independent web applications and its own management dashboard on a single host. It needs host-based routing (`<app>.<domain>`), HTTPS/TLS termination, clean local development domains, and automated Let's Encrypt ACME certificates when migrated to a dedicated public Linux server.

## Decision

Use **Caddy** as the initial reverse proxy and TLS termination layer for Lovshik Hub.

## Consequences

### Positive
- **Automatic HTTPS:** Built-in Let's Encrypt / ZeroSSL ACME support on a public server and built-in local internal CA (`tls internal`) for local development without manual Certbot cron jobs.
- **Dynamic Configuration Options:** Supports both declarative `Caddyfile` snippets and a JSON Admin API (`localhost:2019`) for programmatic route updates as apps are deployed or stopped.
- **Low Footprint:** Single lightweight binary/container with minimal memory overhead.

### Negative / Trade-offs
- Not yet installed in WSL2; will be introduced as a container (or host service) alongside Docker Engine in Milestone 1/3.
- **OPEN DECISION (SYS-03):** Exact route synchronization mechanism (Caddy JSON Admin API vs. generated `Caddyfile` reloads) remains open for design confirmation.
- **OPEN DECISION (ARC-02):** Non-HTTP TCP/UDP services (if required by future IoT/telemetry workloads in FieldSense) cannot be routed by standard HTTP Caddy directives without additional layer-4 tooling or explicit port allowlisting.

## Alternatives Considered
- **Traefik:** Strong Docker-label integration, viable alternative if dynamic label routing is preferred later, but Caddy offers simpler configuration and cleaner static/API semantics initially.
- **Nginx:** Mature, but requires external ACME tooling (Certbot) and manual reload choreography for dynamic routes.

## M2 Implementation Clarification (2026-12-27)
- `hub-caddy` runs as a **Hub-managed container** (`config/caddy/compose.caddy.yaml`, image `caddy:2-alpine`) attached to the shared `hub_ingress` bridge network, exposing loopback-only dev ports `127.0.0.1:${HUB_CADDY_HTTP_PORT:-80}:80` and `127.0.0.1:${HUB_CADDY_HTTPS_PORT:-443}:443`.
- Configuration mounts (`Caddyfile`, `snippets/`, `sites-enabled/`, and `staging/`) are all mounted read-only (`:ro`) using directory mounts for `sites-enabled/` and `staging/` so atomic `os.replace()` inode swaps are immediately visible inside `hub-caddy` during `caddy validate` and `caddy reload`.
- The Caddy Admin API uses a local Unix socket (`admin unix//tmp/caddy-admin.sock`) with no TCP port `2019` exposed.
- Per `SYS-01`, `hub-api` and `hub-agent` remain **host-native / `systemd`-managed** processes (only `hub-caddy` is containerized).
