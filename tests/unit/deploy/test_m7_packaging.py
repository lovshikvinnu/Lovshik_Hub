"""Unit tests validating M7-T1 systemd, Caddy prod, firewall, and env templates."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess

import yaml

from hub.config.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[3]
SYSTEMD_DIR = REPO_ROOT / "deploy" / "systemd"
FIREWALL_DIR = REPO_ROOT / "deploy" / "firewall"
CADDY_DIR = REPO_ROOT / "config" / "caddy"


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        assert "=" in line, f"Malformed line in {path.name}: {line!r}"
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def _known_settings_env_vars() -> set[str]:
    settings_src = (REPO_ROOT / "hub" / "config" / "settings.py").read_text(encoding="utf-8")
    return set(re.findall(r"HUB_[A-Z0-9_]+", settings_src))


def test_env_examples_match_settings_fields_and_load_cleanly() -> None:
    known_vars = _known_settings_env_vars()

    api_env = _parse_env_file(SYSTEMD_DIR / "hub-api.env.example")
    agent_env = _parse_env_file(SYSTEMD_DIR / "hub-agent.env.example")
    caddy_env = _parse_env_file(SYSTEMD_DIR / "hub-caddy.env.example")

    assert set(api_env).issubset(known_vars), f"Unknown API vars: {set(api_env) - known_vars}"
    assert set(agent_env).issubset(known_vars), f"Unknown agent vars: {set(agent_env) - known_vars}"

    assert api_env["HUB_ENV"] == "production"
    assert api_env["HUB_SERVE_UI"] == "false"
    assert api_env["HUB_COOKIE_SECURE"] == "true"
    assert api_env["HUB_DATABASE_URL"] == "sqlite:////var/lib/lovshik-hub/db/hub.db"

    assert agent_env["HUB_ENV"] == "production"
    assert agent_env["HUB_AGENT_SOCKET_PATH"] == "/run/lovshik-hub/agent.sock"
    assert agent_env["HUB_ALLOW_WILDCARD_PORT_BIND"] == "false"

    # Both templates must validate cleanly through Settings.from_env().
    api_settings = Settings.from_env(api_env)
    agent_settings = Settings.from_env(agent_env)
    assert api_settings.env == "production"
    assert api_settings.serve_ui is False
    assert api_settings.cookie_secure is True
    assert agent_settings.env == "production"
    assert agent_settings.agent_allowed_peer_uid == 999

    # Caddy env uses placeholder docs IPs and non-real domains.
    assert caddy_env["HUB_ADMIN_PORT"] == "8443"
    assert caddy_env["HUB_PUBLIC_BIND_IP"] == "203.0.113.10"
    assert caddy_env["HUB_VPN_BIND_IP"] == "100.64.0.10"
    assert caddy_env["HUB_ADMIN_ALLOWED_CIDRS"] == "100.64.0.0/10 10.10.0.0/24 127.0.0.1/32"
    assert caddy_env["HUB_WEB_GID"].isdigit()
    assert caddy_env["HUB_WEB_SOCK_DIR"] == "/run/lovshik-hub-web"


def test_systemd_units_and_tmpfiles_enforce_socket_and_privilege_boundaries() -> None:
    tmpfiles = (SYSTEMD_DIR / "lovshik-hub.tmpfiles.conf").read_text(encoding="utf-8")
    assert "d /run/lovshik-hub     0750 hub-agent hub-ipc -" in tmpfiles
    assert "d /run/lovshik-hub-web 0750 hub-api   hub-web -" in tmpfiles

    api_unit = (SYSTEMD_DIR / "hub-api.service").read_text(encoding="utf-8")
    assert "User=hub-api" in api_unit
    assert "Group=hub-web" in api_unit
    assert "SupplementaryGroups=hub-ipc" in api_unit
    assert "UMask=0007" in api_unit
    assert "RuntimeDirectoryPreserve=yes" in api_unit
    assert "--uds /run/lovshik-hub-web/hub-api.sock" in api_unit
    assert "--no-proxy-headers" in api_unit
    assert "--host" not in api_unit
    assert "--port" not in api_unit
    assert "RestrictAddressFamilies=AF_UNIX" in api_unit
    assert "NoNewPrivileges=true" in api_unit
    assert "ProtectSystem=strict" in api_unit
    assert "/var/run/docker.sock" in api_unit  # InaccessiblePaths
    assert "/var/lib/lovshik-hub/caddy" in api_unit  # InaccessiblePaths
    assert "docker" not in re.findall(r"SupplementaryGroups=.*", api_unit)[0]

    agent_unit = (SYSTEMD_DIR / "hub-agent.service").read_text(encoding="utf-8")
    assert "User=hub-agent" in agent_unit
    assert "Group=hub-ipc" in agent_unit
    assert "SupplementaryGroups=docker" in agent_unit
    assert "UMask=0077" in agent_unit
    assert "RuntimeDirectoryPreserve=yes" in agent_unit
    assert "/run/lovshik-hub-web" in re.findall(r"InaccessiblePaths=.*", agent_unit)[0]
    assert "NoNewPrivileges=true" in agent_unit
    assert "ProtectSystem=strict" in agent_unit
    assert "ExecStart=/opt/lovshik-hub/.venv/bin/python -m hub.agent" in agent_unit

    caddy_unit = (SYSTEMD_DIR / "hub-caddy.service").read_text(encoding="utf-8")
    assert "compose.caddy.prod.yaml" in caddy_unit
    assert "unix//tmp/caddy-admin.sock" in caddy_unit
    assert "hub-caddy.env" in caddy_unit


def test_provision_users_and_ufw_scripts_are_executable_and_valid_bash() -> None:
    for script in (SYSTEMD_DIR / "provision-users.sh", FIREWALL_DIR / "ufw-setup.sh"):
        mode = stat.S_IMODE(os.stat(script).st_mode)
        assert mode & stat.S_IXUSR, f"{script.name} must be executable"
        proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"bash -n failed for {script.name}: {proc.stderr}"

    provision_src = (SYSTEMD_DIR / "provision-users.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in provision_src
    assert "hub-ipc" in provision_src and "hub-web" in provision_src
    assert "2750" in provision_src  # staging setgid
    assert "2770" in provision_src  # restore-drills setgid
    for caddy_sub in (
        "/var/lib/lovshik-hub/caddy",
        "/var/lib/lovshik-hub/caddy/snippets",
        "/var/lib/lovshik-hub/caddy/sites-enabled",
        "/var/lib/lovshik-hub/caddy/staging",
    ):
        assert f"ensure_dir {caddy_sub} hub-agent hub-agent 0755" in provision_src
    assert "HUB_WEB_GID" in provision_src and "HUB_API_UID" in provision_src
    assert "id -nG hub-api" in provision_src

    ufw_src = (FIREWALL_DIR / "ufw-setup.sh").read_text(encoding="utf-8")
    assert "--apply" in ufw_src
    assert "DOCKER-USER" in ufw_src
    assert "-F DOCKER-USER" in ufw_src
    assert "! -i ${VPN_IFACE}" in ufw_src
    assert "--ctorigdstport" in ufw_src
    assert "8443" in ufw_src

    dry_proc = subprocess.run(
        [str(FIREWALL_DIR / "ufw-setup.sh")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_proc.returncode == 0, dry_proc.stderr
    assert "[DRY-RUN]" in dry_proc.stdout
    assert "-F DOCKER-USER" in dry_proc.stdout

    nft_src = (FIREWALL_DIR / "nftables.conf.example").read_text(encoding="utf-8")
    assert "ADMIN_PORT = 8443" in nft_src
    assert "meta l4proto tcp ct original proto-dst" in nft_src
    assert "iifname != $VPN_IF tcp dport $ADMIN_PORT drop" in nft_src
    assert "iifname != $VPN_IF meta l4proto tcp ct original proto-dst $ADMIN_PORT drop" in nft_src
    assert "flush ruleset\n" not in nft_src  # must not wipe Docker tables


def test_compose_caddy_prod_and_caddyfile_prod_invariants() -> None:
    compose = yaml.safe_load((CADDY_DIR / "compose.caddy.prod.yaml").read_text(encoding="utf-8"))
    svc = compose["services"]["hub-caddy"]

    ports = svc["ports"]
    assert any(":80:80" in p and "HUB_PUBLIC_BIND_IP" in p for p in ports)
    assert any(":443:443" in p and "HUB_PUBLIC_BIND_IP" in p for p in ports)
    assert any(":8443" in p and "HUB_VPN_BIND_IP" in p for p in ports)

    volumes = svc["volumes"]
    assert any("Caddyfile.prod:/etc/caddy/Caddyfile:ro" in v for v in volumes)
    assert any(":/srv/hub-ui:ro" in v for v in volumes)
    assert any("/run/lovshik-hub-web" in v for v in volumes)
    assert not any("/run/lovshik-hub:" in v for v in volumes)
    assert not any("docker.sock" in v for v in volumes)

    assert any("HUB_WEB_GID" in str(g) for g in svc["group_add"])
    assert "HUB_ADMIN_ALLOWED_CIDRS" in svc["environment"]
    assert "no-new-privileges:true" in svc["security_opt"]
    assert "ALL" in svc["cap_drop"]
    assert "NET_BIND_SERVICE" in svc["cap_add"]
    assert "DAC_OVERRIDE" not in svc["cap_add"]
    assert "DAC_READ_SEARCH" not in svc["cap_add"]
    assert compose["networks"]["hub_ingress"]["external"] is True
    assert compose["networks"]["hub_ingress"]["name"] == "hub_ingress"

    caddyfile = (CADDY_DIR / "Caddyfile.prod").read_text(encoding="utf-8")
    assert "admin unix//tmp/caddy-admin.sock" in caddyfile
    assert "\tlocal_certs" not in caddyfile
    assert "tls internal" not in caddyfile
    assert "@not_vpn not remote_ip {$HUB_ADMIN_ALLOWED_CIDRS}" in caddyfile
    assert "abort @not_vpn" in caddyfile
    assert "route {" in caddyfile
    assert "unix//run/lovshik-hub-web/hub-api.sock" in caddyfile
    assert "/api/v1/apps/*/logs/stream" in caddyfile
    assert "flush_interval -1" in caddyfile
    assert "Strict-Transport-Security" in caddyfile
    assert "X-Frame-Options \"DENY\"" in caddyfile
    assert "X-Content-Type-Options \"nosniff\"" in caddyfile
    assert "Content-Security-Policy" in caddyfile
    assert "header_up -X-Forwarded-For" in caddyfile
    assert "header_up -X-Real-IP" in caddyfile
    assert "import /etc/caddy/sites-enabled/*.caddy" in caddyfile


def test_gitignore_tracks_examples_and_ignores_prod_env() -> None:
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "deploy/systemd/*.env" in gitignore
    assert "!deploy/systemd/*.env.example" in gitignore
    assert "deploy/firewall/nftables.conf" in gitignore
    assert "!deploy/firewall/nftables.conf.example" in gitignore
