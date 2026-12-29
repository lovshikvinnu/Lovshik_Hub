# Lovshik Hub v1.0.0 — User & Operator Manual

This manual covers day-to-day operation of **Lovshik Hub `v1.0.0`**: architecture mental model, local WSL2 startup/shutdown, every dashboard screen and tab, onboarding a new Dockerized app, verified CLI commands, common troubleshooting fixes, and links to specialized operational runbooks.

> **Version note:** This guide matches `v1.0.0` (Alembic revision `0004_m5_backups_and_restore`). Production hosts run `hub-agent.service`, `hub-api.service`, and `hub-caddy.service` over Unix domain sockets with zero exposed control-plane TCP ports.

---

## 1. Quick Overview & Mental Model

Lovshik Hub is a **single-admin, self-hosted control plane** for running Docker Compose applications on a Linux host (WSL2 during development, dedicated Ubuntu 24.04 server in production). It separates the web-facing control plane (`hub-api`) from the privileged execution plane (`hub-agent`):

- `hub-api` serves the REST API and (optionally) the built SPA, stores metadata in SQLite (WAL mode), and enforces authentication, CSRF, and policy gates. It **never** touches the Docker socket, `sops`, `age` private keys, or Restic passwords directly.
- `hub-agent` owns Docker, Git clone/checkout, Caddy snippet sync/reload, `SOPS + age` encryption/decryption, and Restic local/S3 backups. It listens strictly on a Unix domain socket (`AF_UNIX`) and authenticates callers with `SO_PEERCRED`.
- `hub-caddy` terminates TLS and proxies enabled public routes to app containers on the shared `hub_ingress` Docker network (and in production serves `frontend/dist` and proxies `/api/*` over `/run/lovshik-hub-web/hub-api.sock`).

### What Lovshik Hub Manages vs. What Stays in Your App Repo

| Managed by **Lovshik Hub** | Stays in the **App's Independent Git Repo** |
| :--- | :--- |
| Git clone/checkout (or OCI digest pinning) & deployment revisions | Application source code, `Dockerfile`, dependencies, and tests |
| Runtime policy injection (memory/CPU/PIDs ceilings, logging rotation, restart policy) | `compose.yaml` (services, internal networks, named volumes, build context) |
| Encrypted secrets (`SOPS + age`) stored outside the app repo | `hub-app.yaml` manifest (`schema_version: "1.0"`) |
| Caddy reverse-proxy snippets, TLS routing, and Tier-2 host port approvals | Non-secret default env vars & `required_secrets` names |
| Layer 1 (control plane) & Layer 2 (volume + optional hook) Restic backups/restores | App-internal business logic and database schema migrations |
| Health polling, host/app telemetry, live/historical logs, and append-only audit logs | Optional web UI — **apps do not need a web UI** (any Dockerized service, worker, bot, or API works) |

---

## 2. Starting & Stopping Lovshik Hub Locally (WSL2)

All commands below run from the repository root inside **Ubuntu 24.04 on WSL2** using the `.venv` Python 3.12 virtualenv.

### One-Time Bootstrap

1. **Install Python dependencies & run database migrations:**
   ```bash
   .venv/bin/pip install -e ".[agent]"
   .venv/bin/alembic upgrade head
   ```
2. **Create the initial admin account:**
   ```bash
   .venv/bin/python -m hub.cli admin bootstrap --username admin
   ```
3. **Install frontend dependencies & build the static SPA bundle:**
   ```bash
   cd frontend
   npm install
   npm run build
   cd ..
   ```
4. **Optional (secrets & backups):** Ensure your `age` private key (`0600`) and Restic password file (`0600`) exist **outside** the repository tree (for example under `~/.lovshik-hub/age/keys.txt` and `~/.lovshik-hub/restic/password`). See [`docs/runbooks/wsl2-local-ingress.md`](runbooks/wsl2-local-ingress.md) and [`docs/runbooks/backup-and-dr.md`](runbooks/backup-and-dr.md) for setup details.

### Daily Startup (Development Mode)

Open separate terminals (or run in tmux/background) for each component you need:

1. **Optional — start containerized `hub-caddy` (local `*.localhost` TLS routing):**
   ```bash
   docker compose -f config/caddy/compose.caddy.yaml up -d
   ```
   If Windows already binds host ports `80`/`443`, pass `HUB_CADDY_HTTP_PORT=8080 HUB_CADDY_HTTPS_PORT=8443` before `docker compose ...` and export the same variables for `hub-api`.

2. **Start host-native `hub-agent` (execution plane):**
   ```bash
   HUB_ENV=development \
     .venv/bin/python -m hub.agent
   ```
   If using `SOPS + age`, include:
   ```bash
   HUB_ENV=development \
     HUB_SOPS_AGE_KEY_FILE="$HOME/.lovshik-hub/age/keys.txt" \
     HUB_SOPS_AGE_RECIPIENTS="age1<your-public-recipient>" \
     .venv/bin/python -m hub.agent
   ```
   > **Expected behavior:** `hub.agent` runs **silently in the foreground when healthy** — no continuous heartbeat log spam is normal. It logs warnings/errors or startup/shutdown messages when something occurs. Press `Ctrl+C` to stop it cleanly.

3. **Start host-native `hub-api` (control plane):**

   - **Serving the built SPA directly on `http://127.0.0.1:8000`:**
     ```bash
     HUB_ENV=development \
       HUB_COOKIE_SECURE=false \
       HUB_SERVE_UI=true \
       .venv/bin/uvicorn hub.app:create_app --factory --host 127.0.0.1 --port 8000
     ```
     Include `HUB_SOPS_AGE_KEY_FILE` and `HUB_SOPS_AGE_RECIPIENTS` (and any `HUB_CADDY_*` port overrides) if configured for `hub-agent`.

   - **Optional — Vite frontend dev server with hot reload on `http://127.0.0.1:5173`:**
     Run `hub-api` without `HUB_SERVE_UI=true` (it defaults to `false`), then in a separate terminal:
     ```bash
     cd frontend
     npm run dev
     ```
     Vite listens on `http://127.0.0.1:5173` and proxies `/api` directly to `http://127.0.0.1:8000` so `HttpOnly` + `SameSite=Lax` cookies stay single-origin with no CORS setup.

### Stopping Locally

- Press `Ctrl+C` in the `hub-api`, `hub-agent`, and (if running) Vite terminals.
- Stop local Caddy ingress when done:
  ```bash
  docker compose -f config/caddy/compose.caddy.yaml down
  ```
- Running managed app containers stay up unless you stop them from the dashboard.

### Key Local vs. Production Defaults (`hub/config/settings.py`)

| Env Var | Default | Notes |
| :--- | :--- | :--- |
| `HUB_ENV` | `production` | Always pass `HUB_ENV=development` on WSL2 local runs. |
| `HUB_COOKIE_SECURE` | `true` | Must be `false` for plain-HTTP local dev; forbidden `false` in `production`. |
| `HUB_SERVE_UI` | `false` | Set `true` in dev to serve `frontend/dist` from `hub-api`; keep `false` in production (Caddy serves `frontend/dist`). |
| `HUB_AGENT_SOCKET_PATH` | `/run/lovshik-hub/agent.sock` (prod) | Dev defaults to `$XDG_RUNTIME_DIR/lovshik-hub/agent.sock` (falls back to `data/run/agent.sock`). |
| `HUB_AGENT_ALLOWED_PEER_UID` | `None` (fail-closed in prod) | Dev defaults to `os.getuid()`; **required** in `production`. |
| `HUB_DATABASE_URL` | `sqlite:///data/hub.db` | Must use `sqlite:///` scheme. |
| `HUB_INGRESS_DOMAIN_SUFFIX` | `localhost` | Production uses your public domain suffix (e.g., `apps.example.invalid`). |
| `HUB_ALLOW_WILDCARD_PORT_BIND` | `false` | Forbidden `true` in `development`. |
| `HUB_S3_OFFSITE_ENABLED` | `false` | Requires `HUB_S3_ENDPOINT_URL`, `HUB_S3_BUCKET`, and `HUB_S3_CREDENTIALS_FILE` when `true`. |
| `HUB_S3_ALLOW_INSECURE_HTTP` | `false` | Forbidden `true` in `production`; only allows `http://` S3 in `development`. |
| `HUB_S3_AUTO_COPY` | `false` | When `true`, automatically copies succeeded local backups to S3 after local runs. |

---

## 3. Dashboard Walkthrough (Every Screen & Tab)

After signing in at `/login`, `/` redirects to `/apps`. Every screen includes a persistent navigation sidebar (`Apps`, `Routes`, `Backups`, `System`, `Audit Logs`) and the **Global Host Telemetry Bar** above `<main>`.

### Global Host Telemetry Bar & `/system` (`SystemStatusPage`)

- **Host Telemetry Bar** surfaces live host resource snapshots (CPU, memory, disk, agent reachability) across all pages so you can spot pressure before triggering deployments or backups.
- **`/system`** displays control-plane health, execution-agent connectivity, Docker/Caddy reachability, memory budget guardrails (`HUB_MAX_MEMORY_MB`, `HUB_DEFAULT_MEMORY_MB`, `HUB_HOST_MEMORY_RESERVE_MB`, `HUB_MEMORY_BUDGET_MODE`), and summary backup status.

### `/apps` — Apps Overview & Registering an App

- Shows KPI cards (`Registered`, `Running Healthy`, `Degraded / Failed`, `Stopped`, `Routed`), search, and state filters.
- Clicking **Register App** opens the registration drawer expecting raw `hub-app.yaml` (`manifest_yaml`) and `compose.yaml` (`compose_yaml`).
- **Important:** Registering an app only validates and stores its manifest/compose metadata in SQLite. It **never** auto-deploys containers, binds host ports, or enables public/local ingress routes.

### `/apps/:appId` — App Detail (All 9 Tabs)

Each app detail view switches tabs via `?tab=<id>`:

1. **`Overview` (`?tab=overview`) — Metadata & Lifecycle**
   - Displays source URL/ref, ingress subdomain, routing state, and timestamps.
   - Lifecycle actions: **Deploy** (optional source ref override), **Start**, **Stop** (confirmation modal), **Restart**, **Unregister** (removes hub metadata only), and **Purge** (destructive modal requiring typing `app_id`, confirming volume destruction, reason, and optional checkboxes for removing images, project directory, and secrets).
2. **`Deployments` (`?tab=deployments`) — History & Rollback**
   - Tracks queued, running, succeeded, and failed deployments with revisions, image tags, logs/errors, and **Rollback** to previous retained revisions (`HUB_RETAINED_IMAGE_TAGS`, default `3`).
3. **`Runtime` (`?tab=runtime`) — Containers & Metrics**
   - Shows per-service container state, health status, restart counts, restart-loop detection (`HUB_RESTART_LOOP_THRESHOLD`, default `3`), and live resource usage against configured memory/CPU/PIDs limits.
4. **`Routes` (`?tab=routes`) — Ingress Routing**
   - Configures the app's subdomain route (mapped to `entrypoint_service` / `internal_port`), enables or disables Caddy ingress, and reflects live sync status. Routes stay disabled at registration until explicitly enabled here or on `/routes`.
5. **`Ports` (`?tab=ports`) — Tier-2 Host Port Approvals**
   - Manages explicit host port bindings declared in `hub-app.yaml` under `runtime.ports[]`.
   - Approval scopes:
     - `loopback` (`127.0.0.1`)
     - `lan` (e.g., `192.168.1.10`)
     - `vpn` (e.g., `100.64.0.1`)
     - `all_interfaces` (`0.0.0.0` — requires `HUB_ALLOW_WILDCARD_PORT_BIND=true`, forbidden in `development`)
   - Changes take effect on the next deploy or restart. Direct host bindings to `80` or `443` are always blocked.
6. **`Overrides` (`?tab=overrides`) — 3-Tier Policy Precedence**
   - Lets you tune non-secret runtime values without editing the app's Git repo:
     - `resources.memory_mb` and `resources.cpus`
     - `logging.max_size` and `logging.max_file`
     - `healthcheck.wait_timeout_s` and `healthcheck.poll_interval_s`
     - `env` (non-secret overrides only; checked for literal secrets)
   - Precedence flows from **hub-app.yaml / Compose defaults** → **operator overrides** → **hub safety ceilings/policies** (`HUB_MAX_MEMORY_MB`, `HUB_MAX_CPUS`, `HUB_MAX_PIDS_LIMIT`). Changes apply on next deploy/restart.
7. **`Secrets` (`?tab=secrets`) — Write-Only `SOPS + age` Secrets**
   - Lists key names and status (`Required & Configured`, `Optional / Extra`, `Missing Required`). **Plaintext values are never returned by the API or stored in browser storage.**
   - Submitting key/value pairs encrypts them via `hub-agent` using `sops` + `age` into `HUB_SOPS_SECRETS_DIR`, then immediately wipes input state. Requires a reason for audit logging. If `hub-agent` or the `age` key is unavailable, the tab surfaces a `503` / `AGENT_UNAVAILABLE` warning.
8. **`Logs` (`?tab=logs`) — Historical & Live SSE Streaming**
   - **Historical mode:** tail selector (`100`–`2000` lines), service selector, stream filter (`all` / `stdout` / `stderr`), text filter, and download.
   - **Live mode:** unbuffered Server-Sent Events (`EventSource` with credentials, automatic backoff reconnect, heartbeat tracking, pause/resume, auto-scroll, capped 5,000-line client buffer). In production, `Caddyfile.prod` sets `flush_interval -1` on `/api/v1/apps/*/logs/stream`.
9. **`Backups` (`?tab=backups`) — App Snapshots, Hook Approval & Restore**
   - Triggers **Layer 2** backups for this app, lists app backup/restore history, and manages `pre_backup_hook` approvals pinned by exact `hook_spec_sha256` (changing the hook in Git invalidates approval until re-approved).
   - Supports **Restore** in `drill` (isolated verification directory) or `live` mode (requires typing `backup_id` and `app_id`, overwrite confirmation, reason, and optional `stop_app_first` / `skip_safety_backup` flags).

### Global Pages

- **`/routes` (`RoutesPage`):** Cross-app inventory of all subdomains, target services/ports, TLS mode, enabled state, and quick toggle controls.
- **`/backups` (`BackupsPage`):**
  - **Repository Health card:** local Restic status, **Initialize Repository**, **Backup Layer 1**, **Backup Full**, **Check Integrity** (`none`, `5%`, `10%`, `all`), and **Retention / Prune** (defaults to dry-run; live prune requires explicit confirmation).
  - **Offsite S3 Replication card:** displays status (`Disabled` / `Custody Error` / `Uninitialized` / `Initialized`), masked endpoint host only, `Custody OK (0600)` status, last sync timestamp/counts, and actions (**Initialize Offsite S3**, **Sync Now**, **Check Offsite**).
  - **Backup History, Restores & Schedules:** filters by layer, app ID, status, trigger type, and `repo_backend` (`local` / `s3` badge on each row), plus cron-like backup schedules (`interval_hours`, `daily_utc`, `weekly_utc`) and offline CLI copy snippets for control-plane `stage-*` restores.
- **`/audit-logs` (`AuditLogsPage`):** Read-only, append-only audit log explorer with actor, action, target, IP/request metadata, and cursor pagination. Secrets and credentials are never recorded in audit rows.

---

## 4. Onboarding a New App (Step-by-Step Cheat Sheet)

### Minimal Valid `hub-app.yaml`

```yaml
schema_version: "1.0"
app:
  id: demo-service          # ^[a-z][a-z0-9-]{1,30}[a-z0-9]$; reserved names blocked
  name: Demo Service
  description: Minimal Dockerized HTTP service
  source:
    type: git               # or "oci" with untagged image + sha256:<64 hex> digest
    repository_url: https://github.com/example/demo-service.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 256
    cpus: 0.5
routing:
  enabled: false            # MUST be false at registration
  subdomain: demo
healthcheck:
  path: /health             # must start with "/", no "..", "#", or whitespace
  interval_seconds: 15
  timeout_seconds: 5        # strictly less than interval_seconds
  retries: 3
  start_period_seconds: 10
env:
  defaults:
    LOG_LEVEL: info
  required_secrets:
    - name: APP_API_KEY
      description: Upstream API token
storage:
  - volume: demo_data
    mount_path: /data
    backup: true
backup:
  strategy: volume_only     # "volume_only" | "hook_plus_volume" | "none"
```

### Minimal Valid `compose.yaml`

```yaml
services:
  web:
    build: .
    restart: unless-stopped
    volumes:
      - demo_data:/data
    environment:
      LOG_LEVEL: ${LOG_LEVEL:-info}
      APP_API_KEY: ${APP_API_KEY}

volumes:
  demo_data:
```

> **Note:** For apps without an HTTP UI or health endpoint, `hub-app.yaml` still requires valid `runtime.entrypoint_service`, `runtime.internal_port`, and `healthcheck` fields for the schema; keep `routing.enabled: false` so no ingress route is exposed.

### Security Rules at a Glance (Rejected by Static / Policy Gates)

- **Reserved `app.id` values:** `hub`, `caddy`, `agent`, `system`, `admin`, `api`.
- **Forbidden `app.source`:** OCI sources must use an untagged image plus immutable `sha256:<64 hex>` digest; Git sources allow `https://` or `ssh://` URLs only.
- **Forbidden `routing`:** `routing.enabled: true` is rejected during registration.
- **Forbidden Compose top-level keys:** `include` (only `services`, `networks`, `volumes`, `name` are governed by the static grammar).
- **Forbidden top-level volume options:** `driver`, `driver_opts`, `external`, `name`. Anonymous volumes are prohibited; named volumes must be declared at top level, and relative bind mounts must stay inside the canonical app project dir.
- **Forbidden service fields:** `privileged: true`, `network_mode`, `pid`, `ipc`, `cap_add`, `devices`, `extends`, `volumes_from`.
- **Forbidden `security_opt`:** `seccomp:unconfined`, `apparmor:unconfined`, `label:disable`.
- **Ports:** Host ports `80` and `443` are prohibited. Implicit/random host bindings (bare container port ints) are prohibited. Any published `ports[]` entry must declare `[host_ip:]host_port:container_port[/proto]` and match `hub-app.yaml` `runtime.ports[]`.
- **Secrets:** Literal secret values in `env.defaults` or Compose `environment` are rejected (use `env.required_secrets` and `${VAR_NAME}` pass-through). Keys in `env.defaults` and `env.required_secrets` cannot overlap.
- **Tier-1 `pre_backup_hook` allowlist (`backup.strategy: hook_plus_volume`):** Only `pg_dump`, `pg_dumpall`, `mysqldump`, `mariadb-dump`, `sqlite3`, `mongodump`, and `redis-cli` (bare or `/usr/bin/<name>`), max 16 args, no shell metacharacters (`;`, `|`, `&`, `` ` ``, `$(`, `>`, `<`), no inline credentials (`password=`, `://user:pass@`). `sqlite3` requires exact `[<abs_db_path>, ".backup <abs_target_path>"]` inside a `backup: true` mount; `redis-cli` allows only `SAVE` or `BGSAVE`.

### Standard Onboarding Workflow

```text
Register -> Provision Secrets -> Deploy -> Verify Health -> Enable Route -> Approve Backup Hook
```

1. **Register:** Paste `hub-app.yaml` and `compose.yaml` in **Apps → Register App** (fix any `422` findings returned in the ProblemAlert).
2. **Provision Secrets:** Open **App Detail → Secrets** and save all `required_secrets` (audit reason required).
3. **Deploy:** Open **App Detail → Overview** and click **Deploy**. Watch **Deployments** until it succeeds.
4. **Verify Health:** Check **Runtime** (`running_healthy`) and **Logs** (confirm startup output is clean).
5. **Enable Route (if web-facing):** Open **Routes** and toggle the subdomain route on (or skip for headless workers/bots).
6. **Approve Backup Hook (if using `hook_plus_volume`):** Open **App Detail → Backups**, review the displayed command + SHA-256 digest, and approve it before triggering a Layer 2 backup.

---

## 5. CLI Reference (`python -m hub.cli`)

All commands run with `.venv/bin/python -m hub.cli ...` (or `/opt/lovshik-hub/.venv/bin/python -m hub.cli ...` on production hosts).

| Command | Flags & Defaults | Purpose |
| :--- | :--- | :--- |
| `admin bootstrap` | `--username <username>` (required) | Prompts for password and creates the initial admin account. |
| `admin rotate-password` | `--username <username>` (required) | Rotates the password for an existing admin user. |
| `backup init` | `--confirm-init` | Initializes the local Restic backup repository via `hub-agent` (asks confirmation or proceeds with flag). |
| `backup restore-control-plane` | `--stage-id <stage-id>` (required), `--confirm hub-control-plane` (required), `--i-stopped-hub-api` | Offline Layer 1 control-plane SQLite + config restore from a staged restore directory while `hub-api` is stopped. |
| `system check-prod` | `--json`, `--strict`, `--skip-agent`, `--skip-caddy`, `--skip-s3`, `--env-dir PATH` (default `/etc/lovshik-hub`), `--api-socket-path PATH` (default `/run/lovshik-hub-web/hub-api.sock`) | Read-only production readiness check (settings, OS principals/sockets, `0600`/`0640` custody metadata, stray secrets, SPA build, SQLite WAL & Alembic head, TCP `8000`/`2019` exposure, firewall, and live `hub-agent` probes). Exits `0` on pass/warn, `1` on any `FAIL` (or any `WARN` with `--strict`). Never reads or prints secret values. |

---

## 6. Common Issues & Quick Fixes

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `HUB_AGENT_ALLOWED_PEER_UID must be set when HUB_ENV=production.` | `HUB_ENV=development` was omitted when running `hub.agent` locally (`HUB_ENV` defaults to `production`, which requires an explicit UID allowlist). | Prefix the command with `HUB_ENV=development` on WSL2. In production, set `HUB_AGENT_ALLOWED_PEER_UID` in `/etc/lovshik-hub/hub-agent.env` to `id -u hub-api`. |
| Login returns `200`, but every next request redirects to `/login` (cookie not sticking) | Running on plain HTTP (`http://127.0.0.1:8000` or `:5173`) without `HUB_COOKIE_SECURE=false`. The default is `true`, so browsers drop `Secure` cookies over HTTP. | Export `HUB_COOKIE_SECURE=false` alongside `HUB_ENV=development` for local HTTP. Never disable `HUB_COOKIE_SECURE` in production (use HTTPS over VPN). |
| `503 AGENT_UNAVAILABLE` on Deploy, Secrets, Logs, or Backups | `hub-agent` is not running, socket path mismatch between `hub-api` and `hub-agent`, or `SOPS + age` / Restic key custody check failed (wrong permissions, symlink, or key inside repo root). | Confirm `python -m hub.agent` (or `hub-agent.service`) is running, verify both processes share `HUB_AGENT_SOCKET_PATH` and `HUB_ENV`, and confirm key files are regular `0600` files owned by the agent user outside the repository. |
| `422` validation failure on Register App, Ports, or Overrides | Manifest/Compose violated static policy (e.g., `routing.enabled: true` at registration, `privileged: true`, host port `80`/`443`, undeclared port, literal secret in `env`, missing `healthcheck`, override exceeding `HUB_MAX_MEMORY_MB` / `HUB_MAX_CPUS`, or `all_interfaces` port in dev). | Expand the `ProblemAlert` details list — every error names the exact `field` and rule. Fix the manifest/compose/override value and resubmit. |
| `hub.agent` prints nothing after startup | Normal healthy idle behavior. | Leave it running in that terminal (or use `systemctl status hub-agent.service` in production). Verify reachability from `/system` or `system check-prod`. |

---

## 7. Where to Go Next (Runbook Index)

- **[WSL2 Local Ingress & M3 Operator Guide](runbooks/wsl2-local-ingress.md)** — `SOPS + age` setup, `hub-caddy` loopback ports, Windows root CA trust for `*.localhost`, and local SPA workflows.
- **[Backup, Restore & Disaster Recovery Runbook](runbooks/backup-and-dr.md)** — Restic local repository setup, Layer 1 & Layer 2 backup/restore drills, retention pruning, offline control-plane recovery, and S3-compatible offsite replication (`HUB_S3_*`, `restic copy`, and S3-only DR recovery).
- **[Production Migration & Cutover Runbook](runbooks/production-migration.md)** — Zero-rebuild migration from WSL2 dev to a dedicated Ubuntu 24.04 Linux server (`systemd` units, firewall rules, `hub-api.sock`, `Caddyfile.prod`, `system check-prod --strict`, DNS/ACME cutover, and rollback).
