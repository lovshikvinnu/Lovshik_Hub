"""Unit tests for M2 IMP-ARC-02 declared port listing and Tier 2 host port approvals."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _manifest_with_port(app_id: str) -> str:
    return f"""
schema_version: "1.0"
app:
  id: {app_id}
  name: {app_id}
  source:
    type: git
    repository_url: https://github.com/example/{app_id}.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  ports:
    - name: metrics
      service: web
      container_port: 9090
      protocol: tcp
      host_expose_requested: true
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""


COMPOSE_SIMPLE = "services:\n  web:\n    image: alpine:3.20\n"


def _build_client(tmp_path: Path, *, env: str = "production", allow_wildcard: bool = False):
    reset_session_factory()
    db_file = tmp_path / f"ports_{env}_{allow_wildcard}.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()
    projects_root = tmp_path / f"projects_{env}_{allow_wildcard}"
    projects_root.mkdir(exist_ok=True)
    settings = Settings.from_env(
        {
            "HUB_ENV": env,
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
            "HUB_ALLOW_WILDCARD_PORT_BIND": "true" if allow_wildcard else "false",
        }
    )
    app = create_app(settings, session_factory=sf)
    client = TestClient(app, base_url="https://testserver")
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "AdminPassword!2026"},
    )
    assert login.status_code == 200
    return client, login.json()["csrf_token"], engine


def test_port_approvals_imp_arc_02_scopes_overlaps_and_revoke(tmp_path: Path) -> None:
    client, csrf, engine = _build_client(tmp_path, env="production", allow_wildcard=True)
    hdrs = {"X-CSRF-Token": csrf}
    try:
        for app_id in ("alpha", "beta"):
            r = client.post(
                "/api/v1/apps",
                headers=hdrs,
                json={"manifest_yaml": _manifest_with_port(app_id), "compose_yaml": COMPOSE_SIMPLE},
            )
            assert r.status_code == 201

        # Undeclared port_name -> 422
        assert (
            client.put(
                "/api/v1/apps/alpha/ports/unknown/approval",
                headers=hdrs,
                json={"host_port": 19090, "host_bind_ip": "127.0.0.1", "bind_scope": "loopback", "reason": "x"},
            ).status_code
            == 422
        )

        # Forbidden ports (22, 80, 443) -> 422
        for bad_port in (22, 80, 443):
            assert (
                client.put(
                    "/api/v1/apps/alpha/ports/metrics/approval",
                    headers=hdrs,
                    json={"host_port": bad_port, "host_bind_ip": "127.0.0.1", "bind_scope": "loopback", "reason": "x"},
                ).status_code
                == 422
            )

        # Scope / IP mismatches rejected
        for ip, scope in (
            ("192.168.1.5", "loopback"),
            ("8.8.8.8", "lan"),
            ("127.0.0.1", "vpn"),
            ("127.0.0.1", "all_interfaces"),
        ):
            assert (
                client.put(
                    "/api/v1/apps/alpha/ports/metrics/approval",
                    headers=hdrs,
                    json={"host_port": 19090, "host_bind_ip": ip, "bind_scope": scope, "reason": "x"},
                ).status_code
                == 422
            )

        # Valid LAN, VPN, loopback approvals
        r_ok = client.put(
            "/api/v1/apps/alpha/ports/metrics/approval",
            headers=hdrs,
            json={"host_port": 19090, "host_bind_ip": "127.0.0.1", "bind_scope": "loopback", "reason": "metrics"},
        )
        assert r_ok.status_code == 200

        # Cross-app exact & wildcard overlap rejected (409)
        assert (
            client.put(
                "/api/v1/apps/beta/ports/metrics/approval",
                headers=hdrs,
                json={"host_port": 19090, "host_bind_ip": "127.0.0.1", "bind_scope": "loopback", "reason": "dup"},
            ).status_code
            == 409
        )
        assert (
            client.put(
                "/api/v1/apps/beta/ports/metrics/approval",
                headers=hdrs,
                json={"host_port": 19090, "host_bind_ip": "0.0.0.0", "bind_scope": "all_interfaces", "reason": "wild"},
            ).status_code
            == 409
        )

        # GET ports merges approval
        ports = client.get("/api/v1/apps/alpha/ports")
        assert ports.status_code == 200
        assert ports.json()[0]["approval"]["host_port"] == 19090

        # Revoke -> beta can now approve 19090 on VPN 100.64.0.1
        assert client.delete("/api/v1/apps/alpha/ports/metrics/approval", headers=hdrs).status_code == 204
        r_beta = client.put(
            "/api/v1/apps/beta/ports/metrics/approval",
            headers=hdrs,
            json={"host_port": 19090, "host_bind_ip": "100.64.0.1", "bind_scope": "vpn", "reason": "vpn"},
        )
        assert r_beta.status_code == 200
    finally:
        engine.dispose()
        reset_session_factory()


def test_wildcard_port_rejected_when_policy_disables_it(tmp_path: Path) -> None:
    client, csrf, engine = _build_client(tmp_path, env="development", allow_wildcard=False)
    hdrs = {"X-CSRF-Token": csrf}
    try:
        client.post(
            "/api/v1/apps",
            headers=hdrs,
            json={"manifest_yaml": _manifest_with_port("gamma"), "compose_yaml": COMPOSE_SIMPLE},
        )
        r = client.put(
            "/api/v1/apps/gamma/ports/metrics/approval",
            headers=hdrs,
            json={"host_port": 19091, "host_bind_ip": "0.0.0.0", "bind_scope": "all_interfaces", "reason": "no"},
        )
        assert r.status_code == 422
        assert r.json()["code"] == "COMPOSE_SECURITY_VIOLATION"
    finally:
        engine.dispose()
        reset_session_factory()
