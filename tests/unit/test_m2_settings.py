"""Unit tests for M2 execution-agent and ingress HUB_* settings."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from hub.config.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_m2_settings_production_and_development_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure os.environ XDG_RUNTIME_DIR is NOT consulted by from_env({...}).
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/should-not-be-used")

    prod = Settings.from_env({})
    assert prod.env == "production"
    assert prod.agent_socket_path == Path("/run/lovshik-hub/agent.sock")
    assert prod.agent_connect_timeout_s == 2.0
    assert prod.agent_allowed_peer_uid is None
    assert prod.agent_runtime_dir == REPO_ROOT / "data" / "agent"
    assert prod.git_keys_dir == Path("/etc/lovshik-hub/git-keys")
    assert prod.caddy_base_config_path == REPO_ROOT / "config" / "caddy" / "Caddyfile"
    assert prod.caddy_snippets_dir == REPO_ROOT / "config" / "caddy"
    assert prod.caddy_http_port == 80
    assert prod.caddy_https_port == 443
    assert prod.ingress_domain_suffix == "localhost"
    assert prod.retained_image_tags == 3
    assert prod.deploy_health_timeout_max_s == 300
    assert prod.lifecycle_max_workers == 4
    assert prod.allow_wildcard_port_bind is False

    # Development without XDG_RUNTIME_DIR in passed environ falls back to <repo_root>/data/run/agent.sock.
    dev_no_xdg = Settings.from_env({"HUB_ENV": "development"})
    assert dev_no_xdg.agent_socket_path == REPO_ROOT / "data" / "run" / "agent.sock"
    assert dev_no_xdg.git_keys_dir == Path("~/.lovshik-hub/git-keys").expanduser()
    assert dev_no_xdg.allow_wildcard_port_bind is False

    # Development with relative XDG_RUNTIME_DIR also falls back to repo_root/data/run/agent.sock.
    dev_rel_xdg = Settings.from_env(
        {"HUB_ENV": "development", "XDG_RUNTIME_DIR": "relative/run"}
    )
    assert dev_rel_xdg.agent_socket_path == REPO_ROOT / "data" / "run" / "agent.sock"

    # Development with absolute XDG_RUNTIME_DIR in passed environ uses it.
    dev_xdg = Settings.from_env(
        {"HUB_ENV": "development", "XDG_RUNTIME_DIR": "/run/user/1000"}
    )
    assert dev_xdg.agent_socket_path == Path("/run/user/1000/lovshik-hub/agent.sock")

    # Direct Settings() construction works with none of those paths existing on disk.
    direct = Settings()
    assert direct.agent_socket_path == Path("/run/lovshik-hub/agent.sock")


def test_agent_socket_path_preserves_symlink_without_realpath(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_run"
    real_dir.mkdir()
    link_dir = tmp_path / "link_run"
    link_dir.symlink_to(real_dir, target_is_directory=True)

    sock_via_link = link_dir / "sub" / ".." / "agent.sock"
    settings = Settings.from_env({"HUB_AGENT_SOCKET_PATH": str(sock_via_link)})

    # Normalized with abspath (removes sub/..), but does NOT dereference link_run -> real_run.
    assert settings.agent_socket_path == link_dir / "agent.sock"
    assert settings.agent_socket_path != real_dir / "agent.sock"


def test_m2_settings_rejects_invalid_values() -> None:
    # URL scheme, empty, NUL in agent_socket_path.
    for bad_sock in ("", "   ", "unix:///run/agent.sock", "http://localhost/sock", "/tmp/a\x00b"):
        with pytest.raises(ValueError, match="HUB_AGENT_SOCKET_PATH"):
            Settings.from_env({"HUB_AGENT_SOCKET_PATH": bad_sock})

    # caddy_http_port == caddy_https_port rejected.
    with pytest.raises(ValueError, match="different"):
        Settings.from_env({"HUB_CADDY_HTTP_PORT": "8443", "HUB_CADDY_HTTPS_PORT": "8443"})

    # Invalid ingress_domain_suffix values rejected; uppercase normalized cleanly.
    valid_suffix = Settings.from_env({"HUB_INGRESS_DOMAIN_SUFFIX": "  Hub.Example.LOCAL  "})
    assert valid_suffix.ingress_domain_suffix == "hub.example.local"

    for bad_suffix in (
        "",
        "   ",
        ".localhost",
        "localhost.",
        "https://hub.local",
        "hub.local/path",
        "bad domain.local",
        "-bad.local",
        "bad-.local",
        "a" * 64 + ".local",
        "a\x00.local",
        ".".join(["a"] * 130),
    ):
        with pytest.raises(ValueError, match="HUB_INGRESS_DOMAIN_SUFFIX"):
            Settings.from_env({"HUB_INGRESS_DOMAIN_SUFFIX": bad_suffix})

    # Out-of-range ints/floats and bool/NaN/inf rejections.
    for bad_timeout in (True, False, math.nan, math.inf, -math.inf, 0.0, -1.0, 30.1, "abc", "nan", "inf"):
        with pytest.raises(ValueError):
            Settings(agent_connect_timeout_s=bad_timeout)  # type: ignore[arg-type]

    for bad_uid in (True, False, -1, "1000.0", "", "root", 1.5):
        with pytest.raises(ValueError):
            Settings(agent_allowed_peer_uid=bad_uid)  # type: ignore[arg-type]

    for kwargs in (
        {"caddy_http_port": 0},
        {"caddy_http_port": 65536},
        {"caddy_http_port": True},
        {"caddy_https_port": False},
        {"retained_image_tags": 0},
        {"retained_image_tags": 11},
        {"deploy_health_timeout_max_s": 9},
        {"deploy_health_timeout_max_s": 1801},
        {"lifecycle_max_workers": 0},
        {"lifecycle_max_workers": 17},
    ):
        with pytest.raises(ValueError):
            Settings(**kwargs)  # type: ignore[arg-type]

    # allow_wildcard_port_bind=True forbidden in development, permitted in production.
    with pytest.raises(ValueError, match="HUB_ALLOW_WILDCARD_PORT_BIND=true"):
        Settings.from_env({"HUB_ENV": "development", "HUB_ALLOW_WILDCARD_PORT_BIND": "true"})

    prod_wildcard = Settings.from_env({"HUB_ENV": "production", "HUB_ALLOW_WILDCARD_PORT_BIND": "true"})
    assert prod_wildcard.allow_wildcard_port_bind is True
