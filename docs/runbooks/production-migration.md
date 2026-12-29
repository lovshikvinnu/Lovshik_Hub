# Production Migration & Cutover Runbook (WSL2 → Dedicated Ubuntu 24.04 Server)

This runbook defines the **zero-rebuild cutover** procedure for moving Lovshik Hub and its managed applications from a WSL2 development host to a dedicated Ubuntu 24.04 LTS Linux mini-server running hardened `systemd` services, a zero-TCP Unix socket (`hub-api.sock`), VPN-only Admin access, and S3-compatible offsite Restic backups.

> [!IMPORTANT]
> All placeholder domains and IPs below follow RFC 2606 / RFC 5737 / RFC 6598 (`apps.example.invalid`, `hub.internal.example.invalid`, `203.0.113.10`, `100.64.0.10`). Replace them with your real values only on the target server (never commit real hostnames, IPs, `.env` files, or private keys to Git).

---

## 1. Target Host Prerequisites (Ubuntu 24.04 LTS)

1. Install native OS packages (**do not install Snap `restic`**):
   ```bash
   sudo apt update && sudo apt install -y \
     docker.io docker-compose-v2 restic age git curl ufw jq python3-venv python3-pip
   restic version   # Expected: restic 0.16.4 or newer
   ```
2. Install SHA-256-verified `sops` binary into `/usr/local/bin/sops` (verify against the official release `checksums.txt` before moving it into place):
   ```bash
   # Download sops binary + sops.checksums.txt from the official getsops/sops release
   sha256sum -c --ignore-missing sops.checksums.txt
   sudo install -m 0755 sops /usr/local/bin/sops
   sops --version
   ```
3. Install and join your private VPN (WireGuard or Tailscale). Record the server's VPN interface (`tailscale0` / `wg0`) and VPN IP (`100.64.0.10`).
4. Harden OpenSSH (`/etc/ssh/sshd_config.d/99-lovshik-hardening.conf`):
   - `PermitRootLogin no`
   - `PasswordAuthentication no`
   - `KbdInteractiveAuthentication no`
   - Restrict SSH ingress strictly to the VPN interface/CIDR once VPN access is verified.

---

## 2. Principal, FHS & Firewall Provisioning

1. Clone Lovshik Hub at the release tag (`v1.0.0`) into `/opt/lovshik-hub`:
   ```bash
   sudo git clone https://github.com/example/Lovshik_Hub.git /opt/lovshik-hub
   cd /opt/lovshik-hub
   sudo git checkout v1.0.0
   ```
2. Provision isolated OS accounts (`hub-api`, `hub-agent`), groups (`hub-ipc`, `hub-web`), and FHS directories (`2750` staging, `2770` restore-drills, `0700` DB/keys/restic-repo, `0755` caddy snippets):
   ```bash
   sudo /opt/lovshik-hub/deploy/systemd/provision-users.sh
   ```
   **Record the printed values:**
   - `HUB_WEB_GID` (for `/etc/lovshik-hub/hub-caddy.env`)
   - `HUB_API_UID` (for `/etc/lovshik-hub/hub-agent.env` → `HUB_AGENT_ALLOWED_PEER_UID`)
3. Install runtime socket directories via `tmpfiles.d`:
   ```bash
   sudo install -m 0644 /opt/lovshik-hub/deploy/systemd/lovshik-hub.tmpfiles.conf /etc/tmpfiles.d/lovshik-hub.conf
   sudo systemd-tmpfiles --create /etc/tmpfiles.d/lovshik-hub.conf
   ```
4. Configure host firewall (`DOCKER-USER` rules are mandatory because Docker bypasses UFW `INPUT`):
   - **Option A — UFW (recommended):**
     ```bash
     # 1. Inspect planned rules safely (dry-run default, no changes applied):
     WAN_IFACE=eth0 VPN_IFACE=tailscale0 HUB_ADMIN_PORT=8443 \
       /opt/lovshik-hub/deploy/firewall/ufw-setup.sh
     # 2. Apply after review:
     sudo WAN_IFACE=eth0 VPN_IFACE=tailscale0 HUB_ADMIN_PORT=8443 \
       /opt/lovshik-hub/deploy/firewall/ufw-setup.sh --apply
     ```
   - **Option B — `nftables`:** Copy `deploy/firewall/nftables.conf.example` to `/etc/nftables.conf`, adjust `WAN_IF`/`VPN_IF`/`SSH_PORT`/`ADMIN_PORT`, validate with `sudo nft -c -f /etc/nftables.conf`, and load with `sudo nft -f /etc/nftables.conf` (**do not** add a global `flush ruleset`, which wipes Docker NAT/bridge tables).

---

## 3. Pre-Cutover Snapshot & Key Escrow (WSL2)

1. At least **24 hours before cutover**, lower public DNS TTL for every routed `<app>.apps.example.invalid` record to **`300` seconds**.
2. On WSL2, trigger a **`full` backup** (Layer 1 + all Layer 2 volumes), verify repository integrity (`check` with `read_data_subset="all"`), and run **`mode="drill"`** on Layer 1 and each stateful app.
3. Replicate the local Restic repository to S3 offsite (`POST /api/v1/backups/offsite/sync`) and run `POST /api/v1/backups/offsite/check` — or prepare a checksummed copy of the local `restic-repo/`.
4. Transfer escrowed secrets **strictly out-of-band** (never via Git or inside `restic-repo`) and verify SHA-256 checksums on both ends:
   - `age` private key (`keys.txt`)
   - Local Restic password file (`password`)
   - Optional separate S3 Restic password file (if configured)
   - `0600` S3 credentials file (`credentials.env`)
   - Git SSH deploy keys and `known_hosts`

---

## 4. Target Install (Zero App Rebuilds)

1. Build the Python virtualenv from the committed lockfile and build the production SPA bundle:
   ```bash
   cd /opt/lovshik-hub
   sudo python3 -m venv .venv
   sudo .venv/bin/pip install --require-hashes -r requirements.lock
   cd frontend && sudo npm ci && sudo npm run build
   ```
2. Install escrowed keys with strict `0700` dirs / `0600` files owned by `hub-agent:hub-agent`:
   ```bash
   sudo install -o hub-agent -g hub-agent -m 0600 keys.txt /etc/lovshik-hub/age/keys.txt
   sudo install -o hub-agent -g hub-agent -m 0600 restic-password /etc/lovshik-hub/restic/password
   sudo install -o hub-agent -g hub-agent -m 0600 s3-credentials.env /etc/lovshik-hub/s3/credentials.env
   # Copy Git SSH deploy keys + known_hosts into /etc/lovshik-hub/git-keys/ (0600 hub-agent:hub-agent)
   ```
3. Provision the Admin TLS certificate pair under `/etc/lovshik-hub/admin-tls/` (e.g., `tailscale cert hub.internal.example.invalid` or private-CA cert pair):
   - `/etc/lovshik-hub/admin-tls/fullchain.pem`
   - `/etc/lovshik-hub/admin-tls/privkey.pem`
   - *(Alternative: if operating without a private-CA/Tailscale cert, replace the `tls` line in a local override Caddyfile with `tls internal` and trust Caddy's local root CA on operator devices.)*
4. Populate `0640` env files from the templates in `deploy/systemd/`:
   - `/etc/lovshik-hub/hub-api.env` (`root:hub-api`, `0640`)
   - `/etc/lovshik-hub/hub-agent.env` (`root:hub-agent`, `0640`)
   - `/etc/lovshik-hub/hub-caddy.env` (`root:root`, `0640`)

   Verify these mandatory production settings:
   - `HUB_ENV=production`
   - `HUB_COOKIE_SECURE=true`
   - `HUB_SERVE_UI=false`
   - `HUB_BACKUP_SCHEDULER_ENABLED=false` (keep off until post-cutover drill completes)
   - `HUB_INGRESS_DOMAIN_SUFFIX=apps.example.invalid` (your real public domain)
   - Mini-server RAM guardrails (`HUB_HOST_MEMORY_RESERVE_MB`, `HUB_MAX_MEMORY_MB`)
   - `HUB_AGENT_ALLOWED_PEER_UID=<HUB_API_UID>`
   - `HUB_WEB_GID=<HUB_WEB_GID>`
   - `HUB_PUBLIC_BIND_IP=203.0.113.10`, `HUB_VPN_BIND_IP=100.64.0.10`, `HUB_ADMIN_PORT=8443`
   - `HUB_ADMIN_ALLOWED_CIDRS=100.64.0.0/10 10.10.0.0/24 127.0.0.1/32`
   - `HUB_S3_*` settings (HTTPS endpoint required; `HUB_S3_ALLOW_INSECURE_HTTP=false`)
5. Copy `config/caddy/snippets/_defaults.caddy` to `/var/lib/lovshik-hub/caddy/snippets/_defaults.caddy` (`0644`, `hub-agent:hub-agent`).
6. Transfer the local Restic repository into `/var/lib/lovshik-hub/restic-repo/` (owned by `hub-agent:hub-agent`, `0700`) — or skip if recovering directly from the S3 offsite repository.

---

## 5. Offline Control-Plane Cutover

1. **Freeze writes on WSL2:** stop `hub-api`, stop managed apps, take one final delta backup + offsite sync, and keep WSL2 stopped (cold standby).
2. On the mini-server (with `hub-api.service` stopped), restore the latest Layer 1 snapshot directly into `/var/lib/lovshik-hub/backups/restore-drills/stage-cutover`:
   ```bash
   sudo -u hub-agent env \
     RESTIC_REPOSITORY=/var/lib/lovshik-hub/restic-repo \
     RESTIC_PASSWORD_FILE=/etc/lovshik-hub/restic/password \
     restic restore <LAYER1_SNAPSHOT_ID> \
       --target /var/lib/lovshik-hub/backups/restore-drills/stage-cutover
   ```
   *(If recovering from S3 instead of local repo, set `RESTIC_REPOSITORY=s3:https://s3.example.invalid/<bucket>/<prefix>` and load the `0600` S3 credentials in a root/hub-agent shell without printing them.)*
3. Run the offline cutover CLI as `hub-api` (verifies `PRAGMA integrity_check == "ok"`, keeps existing keys untouched, writes `hub.db` atomically):
   ```bash
   sudo -u hub-api env $(grep -v '^#' /etc/lovshik-hub/hub-api.env | xargs) \
     /opt/lovshik-hub/.venv/bin/python -m hub.cli backup restore-control-plane \
       --stage-id stage-cutover \
       --confirm hub-control-plane \
       --i-stopped-hub-api
   ```
4. Re-verify directory custody modes:
   - `/var/lib/lovshik-hub/db` → `0700 hub-api:hub-api`
   - `/var/lib/lovshik-hub/backups/staging` → `2750 hub-api:hub-ipc`
   - `/var/lib/lovshik-hub/backups/restore-drills` → `2770 hub-agent:hub-ipc`
   - `/var/lib/lovshik-hub/caddy` (and subdirs) → `0755 hub-agent:hub-agent`
5. Create the external ingress network, pin the `caddy:2-alpine` digest (`@sha256:...`) in `config/caddy/compose.caddy.prod.yaml` at deploy time, and install/enable the `systemd` units:
   ```bash
   sudo docker network create hub_ingress
   sudo install -m 0644 /opt/lovshik-hub/deploy/systemd/hub-agent.service /etc/systemd/system/
   sudo install -m 0644 /opt/lovshik-hub/deploy/systemd/hub-api.service /etc/systemd/system/
   sudo install -m 0644 /opt/lovshik-hub/deploy/systemd/hub-caddy.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now hub-agent.service hub-api.service hub-caddy.service
   ```

---

## 6. Pre-Flight Checks & Host Sanity Verification

1. Validate `Caddyfile.prod` inside `hub-caddy` (confirms space-separated `{$HUB_ADMIN_ALLOWED_CIDRS}` parses cleanly on the pinned `caddy:2-alpine` image):
   ```bash
   sudo docker exec hub-caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
   ```
2. Verify `hub-caddy` can connect across the `:ro` `/run/lovshik-hub-web` bind mount to `hub-api.sock`:
   ```bash
   sudo docker exec hub-caddy wget -qO- --header="Host: hub.internal.example.invalid" \
     --no-check-certificate https://127.0.0.1:8443/health || true
   ```
3. Run the read-only production pre-flight checker as `root` (unprivileged runs intentionally report `SKIP` on `0600` custody, firewall status, and `hub-api`-owned SQLite DB):
   ```bash
   sudo env $(grep -v '^#' /etc/lovshik-hub/hub-api.env | xargs) \
     /opt/lovshik-hub/.venv/bin/python -m hub.cli system check-prod --strict
   ```
   Confirm exit code `0` (`overall: pass`, `warn: 0`, `fail: 0`).

---

## 7. Layer 2 Restore & Application Startup

For each stateful application:
1. Deploy the pinned Git/OCI revision with **routing disabled**.
2. Stop the app cleanly.
3. Run `POST /api/v1/backups/{backup_id}/restore` with `mode="live"`, `stop_app_first=true`, exact `confirm_backup_id`, exact `confirm_app_id`, `confirm_overwrite=true`, and a reason.
4. Start the application and confirm `actual_state == "running_healthy"` and internal health smoke tests pass.

---

## 8. DNS, Public ACME & Negative External Exposure Checks

1. Point public `<app>.apps.example.invalid` DNS records to `203.0.113.10`. **Do NOT create a public DNS record for `hub.internal.example.invalid`.**
2. Enable routes per app via **`/apps/:appId?tab=routes`** and confirm valid public ACME TLS certificates are issued.
3. **From an external non-VPN network**, verify negative exposure controls:
   - `hub.internal.example.invalid` does not resolve publicly
   - `https://203.0.113.10:8443` fails/times out
   - `http://203.0.113.10:8000` and `http://203.0.113.10:2019` fail/time out
   - `https://<app>.apps.example.invalid/api/v1/system/status` does **not** reach the Hub API
4. **Over the private VPN**, verify:
   - Login sets `Secure; HttpOnly; SameSite=Lax` cookie
   - SPA serves from `/srv/hub-ui` (`frontend/dist`) and deep links (e.g., `/apps/akira`) return `Cache-Control: no-store`
   - Reloading preserves auth and refreshes CSRF cleanly
   - `/api/v1/apps/<app_id>/logs/stream` streams live events immediately without buffering (`flush_interval -1`)

---

## 9. Post-Cutover Drill, Scheduler & 7-Day Soak

1. Trigger a fresh **Layer 1** backup and run a **`mode="drill"`** restore against it.
2. Initialize (`POST /api/v1/backups/offsite/init`) or sync (`POST /api/v1/backups/offsite/sync`) the S3 offsite repository and run `POST /api/v1/backups/offsite/check` (`read_data_subset="5%"`).
3. Set `HUB_BACKUP_SCHEDULER_ENABLED=true` in `/etc/lovshik-hub/hub-api.env` and restart `hub-api.service`:
   ```bash
   sudo systemctl restart hub-api.service
   ```
4. Re-run `sudo ... python -m hub.cli system check-prod --strict` and confirm exit `0`.
5. Keep the WSL2 host **stopped/cold for 7 days** before decommissioning.

---

## 10. Rollback to WSL2 & Emergency SSH Tunnel

### Rollback Procedure
1. Stop mini-server services:
   ```bash
   sudo systemctl stop hub-caddy.service hub-api.service hub-agent.service
   ```
2. Revert public `<app>.apps.example.invalid` DNS records (`300s` TTL) back to the previous ingress target.
3. If any post-cutover writes occurred on the mini-server, take a final backup + offsite sync before leaving it stopped, and restore that delta snapshot onto WSL2.
4. Restart the cold WSL2 `hub-agent`, `hub-api`, and `hub-caddy` services, verify `/api/v1/system/status`, and confirm app health + routes.

### Emergency Admin Access via SSH Tunnel (Zero TCP Exposure)
If the VPN path is degraded but SSH is reachable, forward the zero-TCP `hub-api.sock` locally over SSH:
```bash
ssh -N -L 127.0.0.1:8000:/run/lovshik-hub-web/hub-api.sock <admin-user>@100.64.0.10
```
Then open `http://127.0.0.1:8000` (or query `/health` / `/api/v1/...`) locally over the encrypted tunnel without ever binding `hub-api` to TCP on the server.
