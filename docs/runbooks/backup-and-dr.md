# Backup & Disaster Recovery Runbook (M5)

This runbook covers installing native `restic`, managing `0600` password custody, offline key escrow, routine backup/check/drill operations, Layer 2 live volume restores, and offline Layer 1 control-plane disaster recovery.

> [!NOTE]
> Milestone M5 supports **local filesystem Restic repositories only**. Offsite S3-compatible object storage backends are deferred to Milestone M7.

---

## 1. Install Native `restic` (Ubuntu 24.04 / WSL2)

Install the native `apt` package (`0.16.4-2ubuntu0.24.04.3` or newer). **Do not use the Snap package (`0.14.0`)**, which has confinement and version differences that interfere with `hub-agent` execution.

```bash
sudo apt update && sudo apt install -y restic
restic version
```

Expected output starts with `restic 0.16.4`.

---

## 2. Password Custody (`0600`)

The Restic repository password file **must** be a regular file with mode `0600`, owned by the `hub-agent` user, non-empty, free of symlinks, and stored **strictly outside** the Git repository, `config/`, `data/restic-repo/`, `data/backups/`, and `agent_runtime_dir`.

- **WSL2 / Development:** `~/.lovshik-hub/restic/password`
- **Production (`systemd`):** `/etc/lovshik-hub/restic/password` (owned by `hub-agent`)

Create it securely:

```bash
mkdir -p ~/.lovshik-hub/restic
chmod 700 ~/.lovshik-hub/restic
openssl rand -base64 32 > ~/.lovshik-hub/restic/password
chmod 600 ~/.lovshik-hub/restic/password
```

Never pass the password via CLI arguments or commit it to Git. `hub-agent` passes only `RESTIC_PASSWORD_FILE` via subprocess environment.

---

## 3. Separate Offline Key Escrow Checklist

Layer 1 backups **explicitly exclude** private keys and password files (`keys.txt`, `*.agekey`, `*.key`, `*.pem`, `.env`, `git-keys/`, `restic-repo/`, `backups/staging/`, `caddy/staging/`, `*.sock`).

Store these **separately offline** (password manager + encrypted USB / hardware vault):

- [ ] `age` private key (`~/.lovshik-hub/age/keys.txt` or `/etc/lovshik-hub/age/keys.txt`)
- [ ] Restic repository password file (`~/.lovshik-hub/restic/password` or `/etc/lovshik-hub/restic/password`)
- [ ] Git SSH deploy keys (`~/.lovshik-hub/git-keys/` or `/etc/lovshik-hub/git-keys/`)
- [ ] Admin credentials / bootstrap notes

> [!WARNING]
> Losing the Restic password permanently renders every snapshot unreadable. Losing the `age` private key permanently renders all `config/secrets/*.enc.yaml` files undecryptable.

---

## 4. Initialize the Local Restic Repository

Initialization is explicit and idempotent (never auto-initialized on boot):

```bash
python -m hub.cli backup init --confirm-init
```

Or open **`/backups`** in the Hub UI and click **Initialize Repository** when `restic_available`, `password_custody_ok`, and `!repo_initialized` are shown.

---

## 5. M5 `HUB_*` Configuration Settings

| Variable | Default (dev / prod) | Notes |
| --- | --- | --- |
| `HUB_BACKUP_BACKEND` | `local` | Local only in M5 (S3 reserved for M7). |
| `HUB_RESTIC_REPOSITORY` | `<repo>/data/restic-repo` | Must be a local filesystem path (no remote schemes). |
| `HUB_RESTIC_PASSWORD_FILE` | `~/.lovshik-hub/restic/password` / `/etc/lovshik-hub/restic/password` | Must be `0600` regular file outside forbidden roots. |
| `HUB_BACKUP_STAGING_DIR` | `<repo>/data/backups/staging` | Layer 1 SQLite snapshot staging (`0700`/`0600` dev, `0750`/`0640` prod). |
| `HUB_BACKUP_RESTORE_DRILL_DIR` | `<repo>/data/backups/restore-drills` | Target dir for Layer 1 drills and `stage-<id>` offline cutovers. |
| `HUB_BACKUP_HELPER_IMAGE` | `busybox:1.36` | Hardened ephemeral container image (`network_mode=none`, `read_only`, `cap_drop=ALL`). |
| `HUB_BACKUP_HOOK_TIMEOUT_MAX_S` | `120` | Range `10..300`. |
| `HUB_BACKUP_HOOK_OUTPUT_MAX_BYTES` | `65536` | Range `4096..262144` (scrubbed with `LineLogRedactor`). |
| `HUB_BACKUP_SCHEDULER_ENABLED` | `false` | Enables in-process UTC schedule polling (`AuditActorType.SYSTEM` / `backup-scheduler`). |
| `HUB_BACKUP_SCHEDULER_POLL_S` | `30` | Range `5..300`. |
| `HUB_BACKUP_CMD_TIMEOUT_S` | `1800` | Range `60..7200`. |
| `HUB_BACKUP_MIN_FREE_BYTES` | `1073741824` (1 GiB) | Minimum free space before starting backup jobs. |

---

## 6. Backup Semantics, Hooks, Retention & Checks

- **Layer 1 (Control Plane):** `hub-api` runs an online `sqlite3.Connection.backup()` snapshot into `HUB_BACKUP_STAGING_DIR` (verified via `PRAGMA quick_check`) with a secret-free `manifest.json`, then `hub-agent` backs it up alongside allowlisted `config/caddy/` (excluding `staging/`) and `config/secrets/*.enc.yaml`. Staging directories are deleted immediately in `finally:` and swept on startup.
- **Layer 2 (Application Volumes):** `hub-agent` verifies `lovshik.hub.managed=true` and `lovshik.hub.app_id=<app_id>` labels and `Driver=local`, then streams `tar -cf -` from one hardened ephemeral helper container directly into `restic backup --stdin`.
- **Tier-1 `pre_backup_hook` Allowlist:** Hardcoded executables only (`pg_dump`, `pg_dumpall`, `mysqldump`, `mariadb-dump`, `sqlite3`, `mongodump`, `redis-cli`). Hooks execute via `docker-py` `exec_create`/`exec_start` (`shell=False`, no `privileged`, default container user) and **require explicit admin SHA-256 approval** in **`/apps/:appId?tab=backups`**. Any manifest change triggers **drift detection** and fails closed (`409` + `backup.hook.denied`).
- **Retention & Integrity Checks:** Trigger **Check Integrity** (`none`, `5%`, `10%`, `all`) and **Retention / Prune** (`dry_run=true` by default; destructive prune requires explicit `confirm_prune` + reason and is blocked while any restore job is active).

---

## 7. Routine Restore Drills

Run drills periodically from **`/backups`**:

- **Layer 1 Drill:** Restores snapshot into `HUB_BACKUP_RESTORE_DRILL_DIR/<job_id>`, runs `PRAGMA integrity_check` and validates `manifest.json`, counts `*.enc.yaml`, removes the drill directory in `finally:`, and stamps `restore_verified_at`.
- **Layer 2 Drill:** Streams `restic dump` through `validate_tar_stream` (checking tar-slip, absolute paths, `..`, devices/FIFOs, escaping symlinks/hardlinks, and undeclared volumes) without mutating live volumes.

---

## 8. Layer 2 Live Volume Restore Procedure

1. Navigate to **`/backups`** or **`/apps/:appId?tab=backups`**.
2. Choose a `succeeded` Layer 2 backup and click **Live Restore**.
3. Enter:
   - Exact **Backup ID** (`confirm_backup_id`)
   - Exact **App ID** (`confirm_app_id`)
   - Check **Confirm overwrite** (`confirm_overwrite=true`)
   - Enable **Stop application automatically** if currently running (`stop_app_first=true`)
   - Keep **pre-restore safety backup** enabled (`skip_safety_backup=false`, default)
   - Provide a clear **reason**.
4. Wait for the restore job to finish (`status: succeeded`). Routing is **never** auto-enabled after restore; manually verify data, start the app, and check `/apps/:appId?tab=routes` and `/health`.

---

## 9. Offline Layer 1 Control-Plane Cutover

Live Layer 1 restores are **forbidden online**. Follow this procedure:

1. In **`/backups`**, click **Stage** on a `succeeded` Layer 1 backup (`mode="stage"`).
2. Wait for `status: succeeded` and note the printed command containing `stage-<restore_job_id>`.
3. Stop `hub-api`:
   ```bash
   sudo systemctl stop lovshik-hub-api   # or stop your dev uvicorn process
   ```
4. Run the offline cutover CLI:
   ```bash
   python -m hub.cli backup restore-control-plane \
     --stage-id stage-<restore_job_id> \
     --confirm hub-control-plane \
     --i-stopped-hub-api
   ```
   The CLI validates zero symlinks, runs `PRAGMA integrity_check` on the staged `hub.db` before touching live files, saves `hub.db.pre-restore-<utc_ts>` (plus `-wal`/`-shm`), clears stale sidecars, atomically replaces `hub.db`, restores allowlisted `config/caddy/` (non-staging) and `config/secrets/*.enc.yaml` **without touching `age` keys or the Restic password file**, verifies post-cutover `PRAGMA integrity_check == "ok"`, and prints a JSON summary.
5. Restart `hub-api` and verify `GET /api/v1/system/status` and `/backups`.

---

## 10. Fresh-Host Mini-Server Disaster Recovery Checklist

1. Provision OS, Docker Engine, Compose v2, `sops`, `age`, and native `apt` `restic 0.16.4`.
2. Restore **offline key escrow** files (`0600`): `age` `keys.txt`, Restic password file, and Git SSH deploy keys.
3. Sync/copy your local Restic repository to `HUB_RESTIC_REPOSITORY`.
4. Verify repository status via `restic snapshots` (using `RESTIC_REPOSITORY` + `RESTIC_PASSWORD_FILE`).
5. Restore latest Layer 1 snapshot directly into a `stage-*` folder under `HUB_BACKUP_RESTORE_DRILL_DIR` and run `python -m hub.cli backup restore-control-plane --stage-id stage-<id> --confirm hub-control-plane --i-stopped-hub-api`.
6. Start `hub-agent` and `hub-api`, verify `hub-caddy`, redeploy apps from Git/OCI sources, and perform Layer 2 live restores for each stateful application's volumes.
