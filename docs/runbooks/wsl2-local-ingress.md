# WSL2 Local Ingress & M2 Execution Engine Runbook

Concise operator guide for running Lovshik Hub's containerized `hub-caddy`, host-native `hub-agent`, and host-native `hub-api` on Ubuntu 24.04 WSL2.

---

## 1. Prerequisites

- Ubuntu 24.04 on WSL2 with native Docker Engine (`docker.io`) and Compose v2 (`docker-compose-v2`).
- Operator user added to the `docker` group (`newgrp docker` or restart WSL session).
- Python 3.12 virtualenv (`.venv`) with the agent extra installed:
  ```bash
  .venv/bin/pip install -e ".[agent]"
  .venv/bin/alembic upgrade head
  ```
- Optional first-time admin account (if not already bootstrapped):
  ```bash
  .venv/bin/python -m hub.cli admin bootstrap
  ```

---

## 2. Start `hub-caddy`, `hub-agent`, and `hub-api`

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
HUB_ENV=development .venv/bin/python -m hub.agent
```
- Default dev socket: `$XDG_RUNTIME_DIR/lovshik-hub/agent.sock` (falls back to `data/run/agent.sock` when `XDG_RUNTIME_DIR` is unset or relative).
- Default dev peer UID allowlist: current UID (`os.getuid()`). In production, `HUB_AGENT_ALLOWED_PEER_UID` is mandatory (fail-closed).

### C. Start host-native `hub-api`
```bash
HUB_ENV=development .venv/bin/uvicorn hub.app:create_app --factory --host 127.0.0.1 --port 8000
```
- Use the same `HUB_CADDY_HTTP_PORT` / `HUB_CADDY_HTTPS_PORT` values if overridden above.

---

## 3. One-Time Windows Browser CA Trust (`*.localhost`)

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

## 4. Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `503 AGENT_UNAVAILABLE` | `hub-agent` stopped, socket path mismatch, or Docker unreachable | Confirm `python -m hub.agent` is running, verify `HUB_AGENT_SOCKET_PATH` matches on both processes, and check `docker info`. |
| `hub-caddy` fails to bind `80`/`443` | Windows service (IIS/HTTP.sys/other proxy) holds port | Set `HUB_CADDY_HTTP_PORT=8080` and `HUB_CADDY_HTTPS_PORT=8443` for `hub-caddy` and `hub-api`. |
| `CADDY_UNREACHABLE` on route update | `hub-caddy` container absent or exited | Run `docker compose -f config/caddy/compose.caddy.yaml up -d` and inspect `docker logs hub-caddy`. |
| Git SSH checkout rejected (`GIT_FAILED`) | Missing key, symlink, or permissive mode | Place key at `~/.lovshik-hub/git-keys/<app_id>_ed25519` (`chmod 600`) with a regular `known_hosts` file in the same directory. |

---

## 5. Current M2 Boundary (Secrets)

Apps that declare `env.required_secrets` in `hub-app.yaml` fail deployment pre-flight with `422 MANIFEST_VALIDATION_FAILED` (via `NullSecretProvider`). Encrypted secret injection using **SOPS + age** lands in **Milestone 3 (M3)**.
