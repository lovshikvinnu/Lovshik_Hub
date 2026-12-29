# Lovshik Hub

`release v1.0.0` · `python 3.12` · `react 18 / ts` · `alembic 0004` · `single-admin`

Lovshik Hub is a self-hosted, single-admin private-cloud control plane for independent Docker Compose applications. It develops cleanly on WSL2 Ubuntu 24.04 and deploys to a hardened dedicated Linux server — the hub owns infrastructure (TLS ingress, secrets custody, runtime guardrails, telemetry, and backups) while each app owns its own Git repository, business logic, and data.

## Architecture

```mermaid
flowchart LR
    VPN["Private VPN / Tailscale<br/>:8443"] --> Caddy["hub-caddy (caddy:2-alpine)<br/>hub_ingress · admin unix socket<br/>frontend/dist (:ro)"]
    PUB["Public Internet<br/>:80 / :443 (ACME TLS)"] --> Caddy

    Caddy -->|"&lt;app&gt;.&lt;domain&gt;"| App["Managed App (hub-&lt;app&gt;)<br/>&lt;app&gt;_internal isolated bridge"]

    Caddy -->|"/api/* &amp; SSE logs<br/>/run/lovshik-hub-web/hub-api.sock<br/>(0660 hub-api:hub-web, zero-TCP)"| API["hub-api (FastAPI)<br/>SQLite WAL · no docker group"]
    API -->|"/run/lovshik-hub/agent.sock<br/>(0660 hub-agent:hub-ipc, SO_PEERCRED)"| Agent["hub-agent<br/>Docker / Compose v2 · SOPS + age"]
    Agent -->|"restic local repo"| LocalRepo["/var/lib/lovshik-hub/restic-repo"]
    LocalRepo -.->|"restic copy<br/>(--copy-chunker-params)"| S3["Optional S3 Offsite Repo"]
```

## Capabilities & Security Guarantees

| Area | Guarantee |
| :--- | :--- |
| **Plane separation** | `hub-api` never touches Docker, `sops`, `age` keys, or Restic passwords; all privileged operations cross `/run/lovshik-hub/agent.sock` with `SO_PEERCRED` UID verification. |
| **Zero-TCP control plane** | In production, `hub-api.service` binds solely to `/run/lovshik-hub-web/hub-api.sock` (`AF_UNIX`, `0660`, `hub-api:hub-web`), `hub-caddy` runs with `cap_drop: [ALL]` + `admin unix//tmp/caddy-admin.sock`, and `DOCKER-USER` / `nftables` restrict `:8443` to the VPN interface. |
| **Auth & audit trail** | Single-admin Argon2id passwords, `HttpOnly` + `SameSite=Lax` cookies (`HUB_COOKIE_SECURE=true` default), in-memory `X-CSRF-Token` (zero web storage), and append-only SQLite audit logs. |
| **Static & runtime gates** | `hub-app.yaml` + `compose.yaml` static validation rejects `privileged`, `network_mode`, `cap_add`, host ports `80`/`443`, anonymous volumes, literal secrets, and undeclared ports; post-merge policy enforces Tier-1 guardrails. |
| **3-tier config precedence** | Manifest defaults (`T3`) → operator overrides (`T2`, sparse & versioned) → hub safety ceilings (`T1`: `HUB_MAX_MEMORY_MB`, `HUB_MAX_CPUS`, `HUB_MAX_PIDS_LIMIT`). |
| **Write-only secrets** | `SOPS + age` encryption handled exclusively by `hub-agent` using a `0600` key outside the repository; plaintext values are never returned by the API or persisted in browser storage. |
| **Observability & logs** | Cgroup v2 host/container metrics, restart-loop and OOM detection, redacted historical logs, and unbuffered SSE live log streaming (`flush_interval -1` in `Caddyfile.prod`). |
| **2-layer backups & DR** | Local Restic primary + optional S3-compatible offsite replication (`restic copy` with `--copy-chunker-params`), `0600` S3 credentials custody, Tier-1 allowlisted `pre_backup_hook` SHA-256 approvals, restore drills, and offline CLI Layer 1 recovery (`restore-control-plane`). |
| **Readiness verification** | `python -m hub.cli system check-prod --strict` checks settings, principals/sockets, `0600`/`0640` custody metadata, stray secrets, SQLite WAL + Alembic head, TCP `8000`/`2019` exposure, firewall status, and live `hub-agent` health via `AgentClient`. |

## Local Quickstart (WSL2 / Ubuntu 24.04)

Requires native Docker Engine (`docker.io`), Compose v2 (`docker-compose-v2`), Python 3.12 (`.venv`), and Node.js LTS.

```bash
# 1. One-time bootstrap
.venv/bin/pip install -e ".[agent]"
.venv/bin/alembic upgrade head
.venv/bin/python -m hub.cli admin bootstrap --username <username>
(cd frontend && npm install && npm run build)

# 2. Optional: start local hub-caddy for *.localhost TLS routing
docker compose -f config/caddy/compose.caddy.yaml up -d

# 3. Start hub-agent (runs silently in the foreground when healthy)
HUB_ENV=development .venv/bin/python -m hub.agent

# 4. Start hub-api (HUB_COOKIE_SECURE=false is required for plain-HTTP local dev only)
HUB_ENV=development HUB_COOKIE_SECURE=false HUB_SERVE_UI=true \
  .venv/bin/uvicorn hub.app:create_app --factory --host 127.0.0.1 --port 8000

# Optional Vite dev server (proxies /api -> 127.0.0.1:8000; omit HUB_SERVE_UI=true above)
(cd frontend && npm run dev)   # http://127.0.0.1:5173
```

See [`docs/runbooks/wsl2-local-ingress.md`](docs/runbooks/wsl2-local-ingress.md) for `SOPS + age` setup, custom Caddy ports (`8080`/`8443`), and Windows CA trust.

## Production Overview

Production hosts run three hardened `systemd` units (`deploy/systemd/hub-agent.service`, `hub-api.service`, `hub-caddy.service`) provisioned via `deploy/systemd/provision-users.sh` and `deploy/systemd/lovshik-hub.tmpfiles.conf`, using `config/caddy/compose.caddy.prod.yaml` and `config/caddy/Caddyfile.prod` behind `deploy/firewall/ufw-setup.sh` (or `nftables.conf.example`).

Install Python dependencies strictly from the hash-locked lockfile (`pip install --require-hashes -r requirements.lock`), keep `0600` keys and S3 credentials under `/etc/lovshik-hub/{age,restic,s3,git-keys}/`, and gate cutover with `sudo /opt/lovshik-hub/.venv/bin/python -m hub.cli system check-prod --strict`.

Follow the full zero-rebuild cutover and rollback procedure in [`docs/runbooks/production-migration.md`](docs/runbooks/production-migration.md).

## Documentation & Runbooks

| Document | Purpose |
| :--- | :--- |
| [`docs/user-manual.md`](docs/user-manual.md) | Complete operator manual: mental model, local startup, every screen & 9 app detail tabs, onboarding cheat sheet, CLI reference, and troubleshooting. |
| [`docs/runbooks/wsl2-local-ingress.md`](docs/runbooks/wsl2-local-ingress.md) | WSL2 `SOPS + age` key setup, local `hub-caddy` routing, and Windows root CA trust for `*.localhost`. |
| [`docs/runbooks/backup-and-dr.md`](docs/runbooks/backup-and-dr.md) | Local Restic setup, Layer 1/Layer 2 backups, restore drills, pruning, offline recovery, and S3-compatible offsite replication (`HUB_S3_*`). |
| [`docs/runbooks/production-migration.md`](docs/runbooks/production-migration.md) | Zero-rebuild WSL2 → Ubuntu 24.04 cutover, firewall/TLS verification, `system check-prod --strict`, and rollback. |
| [`docs/architecture/system-architecture.md`](docs/architecture/system-architecture.md) | System architecture, data flows, and component boundaries. |
| [`docs/security/security-architecture.md`](docs/security/security-architecture.md) | Threat model, privilege isolation, and secret-handling controls. |
| [`docs/api/api-design.md`](docs/api/api-design.md) | Control-plane REST API conventions and RFC 9457 error envelopes. |
| [`docs/adr/README.md`](docs/adr/README.md) | Architecture Decision Records (`ADR-001` through `ADR-010`). |

## Screenshots

Placeholder slots under `docs/assets/` are prepared for real post-`M8` captures (kept commented until screenshots are added).

<!--
![Applications overview](docs/assets/overview.png)
![Application live logs](docs/assets/app-logs.png)
![Backups and offsite S3 replication](docs/assets/backups.png)
-->

## Roadmap Snapshot

- **`v1.0.0` (shipped):** Core control plane, execution agent, `SOPS + age` secrets, ingress routing, observability/SSE logs, 2-layer Restic backups, `systemd` + `Caddyfile.prod` + firewall packaging, S3 offsite replication, and `system check-prod`.
- **`v1.1.0` (`M8`):** Neutral graphite/zinc hairline UI redesign, keyboard-accessible 9-tab bar, mobile navigation drawer, and GitHub homepage documentation.
- **Paused (`M6`):** Onboarding independent application repositories (AKIRA, TYMORA, FIELDSENSE AI) once each repository is ready.
- **Deferred (post-`M8`):** Multi-user RBAC and CI deployment tokens.

## Verification Baseline

- Backend (non-Docker pytest): `754` tests passing on `v1.0.0` (Alembic head `0004_m5_backups_and_restore`).
- Frontend (`vitest run`): `25` tests passing across `4` test files (`tsc --noEmit && vite build` clean).
