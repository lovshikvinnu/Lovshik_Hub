"""Unit tests for M2 routes API, authoritative sync, collisions, and unregister cleanup."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from hub.agent.client import AgentClientError, AgentUnavailableError
from hub.agent.protocol import AgentErrorCode
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    OrmSession,
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models import (
    App,
    AppActualState,
    AuditEvent,
    Deployment,
    DeploymentAction,
    DeploymentStatus,
    Route,
    RouteSyncStatus,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _manifest(app_id: str, *, subdomain: str | None = None) -> str:
    routing = f"routing:\n  enabled: false\n  subdomain: {subdomain}\n" if subdomain else ""
    return (
        'schema_version: "1.0"\n'
        "app:\n"
        f"  id: {app_id}\n"
        f"  name: {app_id}\n"
        "  source:\n"
        "    type: git\n"
        f"    repository_url: https://github.com/example/{app_id}.git\n"
        "    default_ref: main\n"
        "runtime:\n"
        "  compose_file: compose.yaml\n"
        "  entrypoint_service: web\n"
        "  internal_port: 8000\n"
        f"{routing}"
        "healthcheck:\n"
        "  path: /health\n"
        "  interval_seconds: 15\n"
        "  timeout_seconds: 5\n"
        "  retries: 3\n"
        "  start_period_seconds: 10\n"
    )


SIMPLE_COMPOSE = "services:\n  web:\n    image: alpine:3.20\n"


class _FakeRouteAgent:
    def __init__(self) -> None:
        self.call_order: list[str] = []
        self.caddy_error: Exception | None = None
        self.last_deploy_routing: bool | None = None

    def inspect_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        return {"apps": [{"app_id": getattr(params, "app_id", "akira"), "derived_actual_state": "running_healthy", "containers": []}]}

    def deploy_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        self.call_order.append(f"deploy:{params.app_id}:{params.effective_config.routing_enabled}")  # type: ignore[attr-defined]
        self.last_deploy_routing = params.effective_config.routing_enabled  # type: ignore[attr-defined]
        return {"derived_actual_state": "running_healthy"}

    def sync_caddy_route(self, params: object, **_kwargs: object) -> dict[str, object]:
        self.call_order.append(f"caddy:{params.app_id}:{params.action}")  # type: ignore[attr-defined]
        if self.caddy_error is not None:
            raise self.caddy_error
        return {
            "app_id": params.app_id,  # type: ignore[attr-defined]
            "action": params.action,  # type: ignore[attr-defined]
            "hostname": f"{params.subdomain or params.app_id}.localhost",  # type: ignore[attr-defined]
            "snippet_sha256": "f" * 64,
            "synced": True,
        }


def _seed_running_healthy(sf: sessionmaker[OrmSession], app_id: str) -> str:
    now = datetime.now(timezone.utc)
    with sf() as db:
        user = db.scalars(select(App).where(App.app_id == app_id)).one()
        admin_id = db.execute(select(App.id)).first()
        del admin_id
        from hub.db.models import User

        admin = db.scalars(select(User)).one()
        dep = Deployment(
            app_row_id=user.id,
            app_id=user.app_id,
            action=DeploymentAction.DEPLOY.value,
            status=DeploymentStatus.SUCCEEDED.value,
            trigger_actor_id=admin.id,
            source_type=user.source_type,
            source_url=user.source_url,
            source_ref=user.source_ref,
            source_revision="a" * 40,
            manifest_version="1.0",
            manifest_sha256="b" * 64,
            compose_sha256="c" * 64,
            image_tags_json=json.dumps({"web": f"lovshik-hub/{app_id}/web:111111111111"}),
            created_at=now,
            started_at=now,
            finished_at=now,
        )
        db.add(dep)
        db.flush()
        user.actual_state = AppActualState.RUNNING_HEALTHY.value
        user.active_deployment_id = dep.id
        db.commit()
        return user.id


@pytest.fixture
def routes_env(tmp_path: Path):
    reset_session_factory()
    db_file = tmp_path / "routes.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    settings = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
        }
    )
    fake_agent = _FakeRouteAgent()
    app = create_app(settings, session_factory=sf)
    app.state.agent_client = fake_agent

    with TestClient(app, base_url="https://testserver") as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "AdminPassword!2026"},
        )
        assert login.status_code == 200
        yield client, login.json()["csrf_token"], sf, fake_agent

    engine.dispose()
    reset_session_factory()


def test_routes_auth_lazy_init_enable_disable_collision_sync_and_unregister(routes_env) -> None:
    client, csrf, sf, fake_agent = routes_env
    hdrs = {"X-CSRF-Token": csrf}

    # Unauthenticated rejected (401)
    anon = TestClient(client.app, base_url="https://testserver")
    assert anon.get("/api/v1/routes").status_code == 401
    assert anon.put("/api/v1/apps/akira/route", json={"enabled": True}).status_code == 401

    # Register apps -> register_app MUST NOT create any routes row
    assert client.post("/api/v1/apps", headers=hdrs, json={"manifest_yaml": _manifest("akira", subdomain="akira"), "compose_yaml": SIMPLE_COMPOSE}).status_code == 201
    assert client.post("/api/v1/apps", headers=hdrs, json={"manifest_yaml": _manifest("tymora"), "compose_yaml": SIMPLE_COMPOSE}).status_code == 201
    with sf() as db:
        assert db.scalars(select(Route)).all() == []

    # Missing CSRF -> 403
    assert client.put("/api/v1/apps/akira/route", json={"enabled": True}).status_code == 403

    # Enabling while registered (not running_healthy) -> 409
    assert client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True}).status_code == 409

    # Reserved subdomain -> 422
    akira_row_id = _seed_running_healthy(sf, "akira")
    _seed_running_healthy(sf, "tymora")
    assert client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True, "subdomain": "hub"}).status_code == 422

    # Caddy validation failure leaves enabled=False and sync_status=error
    fake_agent.caddy_error = AgentClientError(code=AgentErrorCode.CADDY_VALIDATE_FAILED, phase="caddy", detail="bad config")
    r_fail = client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True})
    assert r_fail.status_code == 500
    with sf() as db:
        rr = db.scalars(select(Route).where(Route.app_row_id == akira_row_id)).one()
        assert rr.enabled is False and rr.sync_status == RouteSyncStatus.ERROR.value
        assert db.get(App, akira_row_id).routing_enabled is False  # type: ignore[union-attr]
    fake_agent.caddy_error = None

    # Enable akira route: attaches hub_ingress BEFORE caddy upsert, syncs apps.routing_enabled
    fake_agent.call_order.clear()
    r_on = client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True})
    assert r_on.status_code == 200
    assert fake_agent.call_order == ["deploy:akira:True", "caddy:akira:upsert"]
    assert r_on.json()["hostname"] == "akira.localhost"
    assert r_on.json()["sync_status"] == "synced"
    assert client.get("/api/v1/apps/akira").json()["routing_enabled"] is True

    # Collision on active hostname/subdomain -> 409 DUPLICATE_APP_ID
    r_dup = client.put("/api/v1/apps/tymora/route", headers=hdrs, json={"enabled": True, "subdomain": "akira"})
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "DUPLICATE_APP_ID"

    # GET /routes with pagination + filters
    r_list = client.get("/api/v1/routes", params={"enabled": "true", "sync_status": "synced", "limit": 10})
    assert r_list.status_code == 200
    assert len(r_list.json()["items"]) == 1

    # POST /routes/sync reconciles enabled routes
    r_sync = client.post("/api/v1/routes/sync", headers=hdrs)
    assert r_sync.status_code == 200
    assert r_sync.json()["synced_count"] == 1
    assert r_sync.json()["error_count"] == 0

    # Disable route -> removes caddy snippet and detaches hub_ingress
    fake_agent.call_order.clear()
    r_off = client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": False})
    assert r_off.status_code == 200
    assert fake_agent.call_order[0] == "caddy:akira:remove"
    assert r_off.json()["enabled"] is False
    assert r_off.json()["sync_status"] == "removed"
    assert client.get("/api/v1/apps/akira").json()["routing_enabled"] is False

    # Re-enable, stop, then unregister while Caddy is offline -> 204, route marked disabled/error
    assert client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True}).status_code == 200
    with sf() as db:
        a = db.get(App, akira_row_id)
        assert a is not None
        a.actual_state = AppActualState.STOPPED.value
        db.commit()
    fake_agent.caddy_error = AgentUnavailableError(code=AgentErrorCode.CADDY_UNREACHABLE, detail="caddy offline")
    r_del = client.delete("/api/v1/apps/akira", headers=hdrs)
    assert r_del.status_code == 204
    with sf() as db:
        rr = db.scalars(select(Route).where(Route.app_row_id == akira_row_id)).one()
        assert rr.enabled is False
        assert rr.sync_status == RouteSyncStatus.ERROR.value
        a = db.get(App, akira_row_id)
        assert a is not None and a.routing_enabled is False and a.unregistered_at is not None
        actions = {ev.action for ev in db.scalars(select(AuditEvent)).all()}
        assert {"route.updated", "route.sync", "app.unregister"} <= actions


def test_production_non_localhost_suffix_emits_acme_tls_mode(tmp_path: Path) -> None:
    reset_session_factory()
    db_file = tmp_path / "prod_routes.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    settings = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
            "HUB_INGRESS_DOMAIN_SUFFIX": "apps.example.invalid",
        }
    )

    captured_tls_modes: list[str] = []

    class _ProdRouteAgent(_FakeRouteAgent):
        def sync_caddy_route(self, params: object, **_kwargs: object) -> dict[str, object]:
            captured_tls_modes.append(str(getattr(params, "tls_mode")))
            return super().sync_caddy_route(params, **_kwargs)

    app = create_app(settings, session_factory=sf)
    app.state.agent_client = _ProdRouteAgent()

    try:
        with TestClient(app, base_url="https://testserver") as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "AdminPassword!2026"},
            )
            assert login.status_code == 200
            hdrs = {"X-CSRF-Token": login.json()["csrf_token"]}
            assert client.post(
                "/api/v1/apps",
                headers=hdrs,
                json={"manifest_yaml": _manifest("akira", subdomain="akira"), "compose_yaml": SIMPLE_COMPOSE},
            ).status_code == 201
            _seed_running_healthy(sf, "akira")

            resp = client.put("/api/v1/apps/akira/route", headers=hdrs, json={"enabled": True})
            assert resp.status_code == 200
            assert resp.json()["hostname"] == "akira.apps.example.invalid"
            assert resp.json()["tls_mode"] == "acme"
            assert captured_tls_modes == ["acme"]
    finally:
        engine.dispose()
        reset_session_factory()
