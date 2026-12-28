# WSL2 Local Ingress, Execution Engine & M3 Operator Guide

Concise operator guide for running Lovshik Hub's containerized `hub-caddy`, host-native `hub-agent`, host-native `hub-api`, encrypted `SOPS + age` secrets, and React SPA on Ubuntu 24.04 WSL2.

---

## 1. Prerequisites

- Ubuntu 24.04 on WSL2 with native Docker Engine (`docker.io`) and Compose v2 (`docker-compose-v2`).
- Operator user added to the `docker` group (`newgrp docker` or restart WSL session).
- Linux Node.js LTS + `npm` (for building/running the `frontend/` SPA).
- Python 3.12 virtualenv (`.venv`) with the agent extra installed:
  ```bash
  .venv/bin/pip install -e ".[agent]"
  .venv/bin/alembic upgrade head
  ```
- First-time admin account (if not already bootstrapped):
  ```bash
  .venv/bin/python -m hub.cli admin bootstrap --username <username>
  ```

---

## 2. `SOPS + age` Setup (Encrypted Secrets)

`hub-agent` exclusively owns the `age` private key (`0600`) and performs all `sops` encryption/decryption; `hub-api` never reads `keys.txt` or invokes `sops`.

1. **Install `age`:**
   ```bash
   sudo apt-get update && sudo apt-get install -y age
   ```
2. **Install `sops`** from the official `getsops/sops` GitHub release and verify its SHA-256 checksum against the release's `*.checksums.txt` before placing it at `/usr/local/bin/sops` (`chmod 0755`).
3. **Generate a private `age` key OUTSIDE the repository** (`0700` dir, `0600` file):
   ```bash
   mkdir -p ~/.lovshik-hub/age
   chmod 700 ~/.lovshik-hub/age
   age-keygen -o ~/.lovshik-hub/age/keys.txt
   chmod 600 ~/.lovshik-hub/age/keys.txt
   ```
   > **Security:** Never commit, paste, or share `~/.lovshik-hub/age/keys.txt`. Never place it inside the repo root, `projects/`, `data/agent/`, or `config/secrets/`.
4. **Print only the public recipient (`age1...`):**
   ```bash
   age-keygen -y ~/.lovshik-hub/age/keys.txt
   ```
5. **Export env vars** for `hub-agent` and `hub-api`:
   ```bash
   export HUB_SOPS_AGE_KEY_FILE="$HOME/.lovshik-hub/age/keys.txt"
   export HUB_SOPS_AGE_RECIPIENTS="age1<your-public-recipient>"
   ```

---

## 3. Start `hub-caddy`, `hub-agent`, and `hub-api`

### A. Start containerized `hub-caddy`
```bash
docker compose -f config/caddy/compose.caddy.yaml up -d
```
- Config mounts (`Caddyfile`, `snippets/`, `sites-enabled/`, `staging/`) are all read-only (`:ro`).
- Admin API listens only on `unix//tmp/caddy-admin.sock` (no TCP `2019` exposed).
- Ports bind strictly to loopback `127.0.0.1:80` and `127.0.0.1:443`. If Windows already holds `80`/`443`, override before starting:
  ```bash
  HUB_CADDY_HTTP_PORT=8080 HUB_CADDY_HTTPS_PORT=8443 \
    docker compose -f config/caddy/compose.caddy.yaml up -d
  ```

### B. Start host-native `hub-agent`
```bash
HUB_ENV=development \
  HUB_SOPS_AGE_KEY_FILE="$HOME/.lovshik-hub/age/keys.txt" \
  HUB_SOPS_AGE_RECIPIENTS="age1<your-public-recipient>" \
  .venv/bin/python -m hub.agent
```
- Default dev socket: `$XDG_RUNTIME_DIR/lovshik-hub/agent.sock` (falls back to `data/run/agent.sock` when `XDG_RUNTIME_DIR` is unset or relative).
- Default dev peer UID allowlist: current UID (`os.getuid()`). In production, `HUB_AGENT_ALLOWED_PEER_UID` is mandatory (fail-closed).

### C. Start host-native `hub-api`
For plain-HTTP local development, explicitly set `HUB_COOKIE_SECURE=false` (the default is `true`, and `production` forbids `false`):
```bash
HUB_ENV=development \
  HUB_COOKIE_SECURE=false \
  HUB_SOPS_AGE_KEY_FILE="$HOME/.lovshik-hub/age/keys.txt" \
  HUB_SOPS_AGE_RECIPIENTS="age1<your-public-recipient>" \
  .venv/bin/uvicorn hub.app:create_app --factory --host 127.0.0.1 --port 8000
```
- Use the same `HUB_CADDY_HTTP_PORT` / `HUB_CADDY_HTTPS_PORT` values if overridden above.

---

## 4. Frontend SPA (Dev Server & Built Preview)

### Dev mode (hot reload, single-origin proxy, zero CORS)
```bash
cd frontend
npm install
npm run dev
```
Open `http://127.0.0.1:5173`. Vite proxies `/api` directly to `http://127.0.0.1:8000` so `HttpOnly` + `SameSite=Lax` session cookies stay single-origin with no CORS middleware.

### Built preview served by `hub-api`
```bash
cd frontend && npm run build
cd ..
HUB_ENV=development HUB_COOKIE_SECURE=false HUB_SERVE_UI=true \
  .venv/bin/uvicorn hub.app:create_app --factory --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000`. All `/api/*` paths remain strictly default-deny.

---

## 5. One-Time Windows Browser CA Trust (`*.localhost`)

Once at least one route with `tls internal` is enabled, Caddy generates its local root CA certificate.

> **Security:** Export **only** the public certificate (`root.crt`). **Never** export `root.key`.

1. **In WSL2**, copy the public CA cert out of `hub-caddy`:
   ```bash
   docker cp hub-caddy:/data/caddy/pki/authorities/local/root.crt /tmp/lovshik-hub-caddy-root.crt
   ```
2. **In Windows PowerShell**, import it into the current user's Trusted Root store (no Administrator prompt needed):
   ```powershell
   certutil -user -addstore Root \\wsl.localhost\Ubuntu-24.04\tmp\lovshik-hub-caddy-root.crt
   ```
3. **In WSL2**, remove the temporary copy:
   ```bash
   rm -f /tmp/lovshik-hub-caddy-root.crt
   ```
4. **Firefox note:** Firefox uses its own CA store by default; open `about:config` and set `security.enterprise_roots.enabled` to `true` (or import the certificate manually in Privacy & Security → Certificates).

---

## 6. Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `503 AGENT_UNAVAILABLE` (general) | `hub-agent` stopped, socket path mismatch, or Docker unreachable | Confirm `python -m hub.agent` is running, verify `HUB_AGENT_SOCKET_PATH` matches on both processes, and check `docker info`. |
| `503 AGENT_UNAVAILABLE` (secrets / SOPS) | Missing `sops`, missing `keys.txt`, wrong permissions, symlinked key, or key inside forbidden dir | Verify `sops --version` exits 0, `keys.txt` is a regular file with `chmod 600` owned by the agent user outside the repo, and `HUB_SOPS_AGE_RECIPIENTS` is set. |
| `503 AGENT_UNAVAILABLE` on `/logs` or `/logs/stream` | `hub-agent` stopped, stream pool full (`Retry-After: 5`), or fail-closed SOPS decryption error when `<app_id>.enc.yaml` exists | Check `hub-agent` status and `Retry-After` header; if `<app_id>.enc.yaml` exists, verify `age` key custody and decryption before retrying (logs fail closed when secret scrubbing cannot decrypt). |
| `GET /api/v1/system/status` returns `200` with `status: "degraded"` | `hub-agent` unreachable (`agent_reachable: false`), Docker down, or a critical anomaly warning (`OOM_KILLED`, `RESTART_LOOP`, `HOST_MEMORY_PRESSURE`) | Intentional degraded-`200` contract so the UI stays visible. Check `/system` warnings panel and `hub-agent` logs. |
| `404` on UI paths with `HUB_SERVE_UI=true` | `frontend/dist/index.html` has not been built yet | Run `cd frontend && npm run build` and restart `hub-api`. |
| Login cookie not sent over HTTP | `HUB_COOKIE_SECURE` defaulted to `true` | Pass `HUB_COOKIE_SECURE=false` for local plain-HTTP `HUB_ENV=development` runs. |
| `hub-caddy` fails to bind `80`/`443` | Windows service (IIS/HTTP.sys/other proxy) holds port | Set `HUB_CADDY_HTTP_PORT=8080` and `HUB_CADDY_HTTPS_PORT=8443` for `hub-caddy` and `hub-api`. |
| `CADDY_UNREACHABLE` on route update | `hub-caddy` container absent or exited | Run `docker compose -f config/caddy/compose.caddy.yaml up -d` and inspect `docker logs hub-caddy`. |
| Git SSH checkout rejected (`GIT_FAILED`) | Missing key, symlink, or permissive mode | Place key at `~/.lovshik-hub/git-keys/<app_id>_ed25519` (`chmod 600`) with a regular `known_hosts` file in the same directory. |

---

## 7. Secrets Status (M3+)

Apps declaring `env.required_secrets` in `hub-app.yaml` are now fully supported via `hub-agent` + **SOPS + age**. Configure write-only secret values in the **Secrets** tab of `/apps/<app_id>` (or `PUT /api/v1/apps/<app_id>/secrets`) before deploying. Deploy pre-flight checks missing key names via `list_secret_keys` without decrypting values.

---

## 8. M4 Observability, Guardrails & Caddy SSE Streaming

### M4 `HUB_*` Environment Variables (Defaults)

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `HUB_MAX_MEMORY_MB` | `2048` | Tier-1 per-service memory ceiling (lowered from `4096` in M4). Existing higher overrides clamp downward safely. |
| `HUB_DEFAULT_MEMORY_MB` | `512` | Default per-service memory limit when omitted from manifest/override. |
| `HUB_ALLOW_CONTAINER_SWAP` | `false` | When `false`, sets `memswap_limit == mem_limit` to disable swap escape. |
| `HUB_DEFAULT_PIDS_LIMIT` | `256` | Default per-service PIDs limit (`HUB_MAX_PIDS_LIMIT=1024`). |
| `HUB_HOST_MEMORY_RESERVE_MB` | `1536` | Memory reserved for host OS / WSL2 / `hub-caddy` / `hub-agent`. |
| `HUB_MEMORY_BUDGET_MODE` | `warn` | `warn` emits `HOST_MEMORY_PRESSURE` warnings; `enforce` blocks over-budget `deploy`/`start` with `409 STATE_OR_LOCK_CONFLICT`. |
| `HUB_LOG_MAX_CONCURRENT_STREAMS` | `4` | Global `stream_logs` Unix-socket pool cap (isolated from RPC pool; per-app cap is `2`). |

### Caddy Unbuffered SSE (`flush_interval -1`)

When fronting `hub-api` behind Caddy for `/api/v1/apps/*/logs/stream`, configure `flush_interval -1` so SSE frames stream immediately without proxy buffering:

```caddyfile
handle /api/v1/apps/*/logs/stream {
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

The FastAPI endpoint also emits `X-Accel-Buffering: no` and `Cache-Control: no-cache, no-store, no-transform` and authenticates strictly via same-origin `HttpOnly` + `SameSite=Lax` cookies (never query-param tokens).
