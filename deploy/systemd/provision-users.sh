#!/usr/bin/env bash
# Provision isolated system accounts, groups, and FHS directories for Lovshik Hub (production).
# Idempotent and safe to re-run: never overwrites existing env files or key material.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
    echo "ERROR: provision-users.sh must be run as root." >&2
    exit 1
fi

if ! getent group docker >/dev/null 2>&1; then
    echo "ERROR: 'docker' group does not exist. Install and enable Docker Engine first." >&2
    exit 1
fi

ensure_group() {
    local grp="$1"
    if ! getent group "$grp" >/dev/null 2>&1; then
        groupadd --system "$grp"
    fi
}

ensure_dir() {
    local path="$1"
    local owner="$2"
    local group="$3"
    local mode="$4"
    install -d -o "$owner" -g "$group" -m "$mode" "$path"
}

# 1. Shared IPC and web-socket boundary groups.
ensure_group hub-ipc
ensure_group hub-web

# 2. Control-plane user: NEVER allowed in the docker group.
if ! id -u hub-api >/dev/null 2>&1; then
    useradd \
        --system \
        --user-group \
        --groups hub-ipc,hub-web \
        --no-create-home \
        --home-dir /nonexistent \
        --shell /usr/sbin/nologin \
        hub-api
else
    usermod -aG hub-ipc,hub-web hub-api
fi

# Hard security assertion: fail closed if hub-api was pre-added to docker.
if id -nG hub-api | tr ' ' '\n' | grep -qx 'docker'; then
    echo "ERROR: Security violation: 'hub-api' must NOT be a member of the 'docker' group." >&2
    exit 1
fi

# 3. Restricted execution-agent user: docker + hub-ipc only.
if ! id -u hub-agent >/dev/null 2>&1; then
    useradd \
        --system \
        --user-group \
        --groups hub-ipc,docker \
        --no-create-home \
        --home-dir /nonexistent \
        --shell /usr/sbin/nologin \
        hub-agent
else
    usermod -aG hub-ipc,docker hub-agent
fi

# 4. FHS directory layout (never overwrites existing files or repo ownership).
if [[ ! -d /opt/lovshik-hub ]]; then
    ensure_dir /opt/lovshik-hub root hub-ipc 0755
fi

# Standard FHS /etc/<app> traversal mode; child dirs/files enforce 0700/0640 custody.
ensure_dir /etc/lovshik-hub root root 0755
ensure_dir /etc/lovshik-hub/age hub-agent hub-agent 0700
ensure_dir /etc/lovshik-hub/restic hub-agent hub-agent 0700
ensure_dir /etc/lovshik-hub/s3 hub-agent hub-agent 0700
ensure_dir /etc/lovshik-hub/git-keys hub-agent hub-agent 0700
ensure_dir /etc/lovshik-hub/admin-tls root root 0750

ensure_dir /var/lib/lovshik-hub root root 0755
ensure_dir /var/lib/lovshik-hub/db hub-api hub-api 0700
ensure_dir /var/lib/lovshik-hub/backups root hub-ipc 0750
# Setgid so staged Layer-1 snapshots created by hub-api inherit hub-ipc.
ensure_dir /var/lib/lovshik-hub/backups/staging hub-api hub-ipc 2750
# Setgid + group-writable so hub-api (in hub-ipc) can verify and remove drill dirs.
ensure_dir /var/lib/lovshik-hub/backups/restore-drills hub-agent hub-ipc 2770
ensure_dir /var/lib/lovshik-hub/restic-repo hub-agent hub-agent 0700
ensure_dir /var/lib/lovshik-hub/projects hub-agent hub-ipc 0750
ensure_dir /var/lib/lovshik-hub/agent hub-agent hub-agent 0700
ensure_dir /var/lib/lovshik-hub/secrets hub-agent hub-agent 0700

# 0755 so hub-caddy (cap_drop: ALL, no CAP_DAC_OVERRIDE) can traverse/read snippets.
ensure_dir /var/lib/lovshik-hub/caddy hub-agent hub-agent 0755
ensure_dir /var/lib/lovshik-hub/caddy/snippets hub-agent hub-agent 0755
ensure_dir /var/lib/lovshik-hub/caddy/sites-enabled hub-agent hub-agent 0755
ensure_dir /var/lib/lovshik-hub/caddy/staging hub-agent hub-agent 0755

HUB_WEB_GID="$(getent group hub-web | cut -d: -f3)"
HUB_API_UID="$(id -u hub-api)"

echo "Provisioning complete."
echo "Set these resolved IDs in /etc/lovshik-hub/hub-caddy.env and /etc/lovshik-hub/hub-agent.env:"
echo "HUB_WEB_GID=${HUB_WEB_GID}"
echo "HUB_API_UID=${HUB_API_UID}"
