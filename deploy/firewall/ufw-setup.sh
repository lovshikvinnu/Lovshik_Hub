#!/usr/bin/env bash
# Configure UFW host rules and DOCKER-USER forward-chain rules for Lovshik Hub.
# Docker bypasses UFW INPUT via NAT/FORWARD; the DOCKER-USER block is mandatory
# to keep the Hub Admin port and internal app ports unreachable from WAN_IFACE.
set -euo pipefail

# Defaults to dry-run (no root required); pass --apply as root to mutate firewall rules.
DRY_RUN=1
if [[ "$#" -gt 1 ]]; then
    echo "ERROR: Usage: $0 [--dry-run|--apply]" >&2
    exit 1
elif [[ "$#" -eq 1 ]]; then
    case "$1" in
        --apply)
            DRY_RUN=0
            ;;
        --dry-run)
            DRY_RUN=1
            ;;
        *)
            echo "ERROR: Unknown argument '$1'. Usage: $0 [--dry-run|--apply]" >&2
            exit 1
            ;;
    esac
fi

if [[ "$DRY_RUN" -eq 0 && "$(id -u)" -ne 0 ]]; then
    echo "ERROR: ufw-setup.sh --apply must be run as root." >&2
    exit 1
fi

WAN_IFACE="${WAN_IFACE:-eth0}"
VPN_IFACE="${VPN_IFACE:-tailscale0}"
SSH_PORT="${SSH_PORT:-22}"
HUB_ADMIN_PORT="${HUB_ADMIN_PORT:-8443}"
ALLOW_VPN_UDP_PORT="${ALLOW_VPN_UDP_PORT:-}"
AFTER_RULES="${AFTER_RULES:-/etc/ufw/after.rules}"

validate_iface() {
    local val="$1" label="$2"
    if [[ ! "$val" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,14}$ ]]; then
        echo "ERROR: Invalid $label interface name: '$val'." >&2
        exit 1
    fi
}

validate_port() {
    local val="$1" label="$2"
    if [[ ! "$val" =~ ^[0-9]+$ ]] || (( val < 1 || val > 65535 )); then
        echo "ERROR: Invalid $label port: '$val'." >&2
        exit 1
    fi
}

validate_iface "$WAN_IFACE" "WAN_IFACE"
validate_iface "$VPN_IFACE" "VPN_IFACE"
validate_port "$SSH_PORT" "SSH_PORT"
validate_port "$HUB_ADMIN_PORT" "HUB_ADMIN_PORT"
if [[ -n "$ALLOW_VPN_UDP_PORT" ]]; then
    validate_port "$ALLOW_VPN_UDP_PORT" "ALLOW_VPN_UDP_PORT"
fi

run_cmd() {
    if [[ "$DRY_RUN" == "1" ]]; then
        echo "[DRY-RUN] $*"
    else
        "$@"
    fi
}

DOCKER_USER_BEGIN="# BEGIN LOVSHIK HUB DOCKER-USER"
DOCKER_USER_END="# END LOVSHIK HUB DOCKER-USER"

read -r -d '' DOCKER_USER_BLOCK <<EOF || true
${DOCKER_USER_BEGIN}
*filter
:DOCKER-USER - [0:0]
-F DOCKER-USER
-A DOCKER-USER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A DOCKER-USER -i lo -j RETURN
-A DOCKER-USER -i ${VPN_IFACE} -p tcp -m conntrack --ctorigdstport ${HUB_ADMIN_PORT} -j RETURN
-A DOCKER-USER -i ${WAN_IFACE} -p tcp -m conntrack --ctorigdstport 80 -j RETURN
-A DOCKER-USER -i ${WAN_IFACE} -p tcp -m conntrack --ctorigdstport 443 -j RETURN
-A DOCKER-USER ! -i ${VPN_IFACE} -p tcp -m conntrack --ctorigdstport ${HUB_ADMIN_PORT} -j DROP
-A DOCKER-USER -i ${WAN_IFACE} -m conntrack --ctstate NEW -j DROP
-A DOCKER-USER -j RETURN
COMMIT
${DOCKER_USER_END}
EOF

# Host INPUT/ROUTED UFW baseline.
run_cmd ufw default deny incoming
run_cmd ufw default allow outgoing
run_cmd ufw default deny routed

run_cmd ufw limit "${SSH_PORT}/tcp" comment "Lovshik Hub SSH"
if [[ -n "$ALLOW_VPN_UDP_PORT" ]]; then
    run_cmd ufw allow in on "${WAN_IFACE}" to any port "${ALLOW_VPN_UDP_PORT}" proto udp comment "Lovshik Hub VPN UDP"
fi
run_cmd ufw allow in on "${WAN_IFACE}" to any port 80 proto tcp comment "Lovshik Hub public HTTP ACME"
run_cmd ufw allow in on "${WAN_IFACE}" to any port 443 proto tcp comment "Lovshik Hub public HTTPS ingress"
run_cmd ufw allow in on "${VPN_IFACE}" to any port "${HUB_ADMIN_PORT}" proto tcp comment "Lovshik Hub Admin UI/API (VPN only)"
run_cmd ufw deny in on "${WAN_IFACE}" to any port "${HUB_ADMIN_PORT}" proto tcp comment "Block Hub Admin on WAN"

# Idempotently install or replace DOCKER-USER block in /etc/ufw/after.rules.
if [[ "$DRY_RUN" == "1" ]]; then
    echo "[DRY-RUN] Would update ${AFTER_RULES} with:"
    echo "${DOCKER_USER_BLOCK}"
else
    if [[ ! -f "$AFTER_RULES" ]]; then
        echo "ERROR: ${AFTER_RULES} not found. Is UFW installed?" >&2
        exit 1
    fi
    tmp_file="$(mktemp)"
    trap 'rm -f "$tmp_file"' EXIT
    awk -v start="$DOCKER_USER_BEGIN" -v end="$DOCKER_USER_END" '
        $0 == start { skip = 1; next }
        $0 == end { skip = 0; next }
        !skip { print }
    ' "$AFTER_RULES" > "$tmp_file"
    printf '\n%s\n' "$DOCKER_USER_BLOCK" >> "$tmp_file"
    chmod --reference="$AFTER_RULES" "$tmp_file"
    mv "$tmp_file" "$AFTER_RULES"
    trap - EXIT
fi

run_cmd ufw --force enable
run_cmd ufw reload
echo "UFW and DOCKER-USER rules configured (WAN=${WAN_IFACE}, VPN=${VPN_IFACE}, ADMIN_PORT=${HUB_ADMIN_PORT})."
