"""Unit tests for M2 lifecycle dispatch, worker thread isolation, purge, rollback, and pagination."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time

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
    AppDesiredState,
    AppOperationLock,
    AuditEvent,
    Deployment,
    DeploymentStatus,
    Route,
    RouteSyncStatus,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"

SIMPLE_MANIFEST = """
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    type: git
    repository_url: https://github.com/example/akira.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

SECRET_MANIFEST = SIMPLE_MANIFEST + """
env:
  required_secrets:
    - name: DB_PASSWORD
      description: database password
"""

SIMPLE_COMPOSE = """
services:
  web:
    image: alpine:3.20
"""


class _FakeAgentClient:
    def __init__(self) -> None:
        self.docker_reachable = True
        self.compose_available = True
        self.deploy_error: Exception | None = None
        self.deploy_delay_s: float = 0.0
        self.inspect_state: str = "running_healthy"
        self.deploy_calls: list[object] = []

    def ping(self, **_kwargs: object) -> dict[str, object]:
        if not self.docker_reachable:
            raise AgentUnavailableError(
                code=AgentErrorCode.DOCKER_UNAVAILABLE,
                detail="Agent down",
            )
        return {
            "docker_reachable": self.docker_reachable,
            "compose_available": self.compose_available,
            "caddy_reachable": False,
        }

    def inspect_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        return {
            "apps": [
                {
                    "app_id": getattr(params, "app_id", "akira"),
                    "derived_actual_state": self.inspect_state,
                    "containers": [],
                }
            ]
        }

    def deploy_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        self.deploy_calls.append(params)
        if self.deploy_delay_s > 0:
            time.sleep(self.deploy_delay_s)
        if self.deploy_error is not None:
            raise self.deploy_error
        return {
            "source_revision": "a" * 40,
            "override_sha256": "b" * 64,
            "override_yaml": "services: {}\n",
            "image_tags": {"web": "lovshik-hub/akira/web:abcdef123456"},
            "log_tail": "deployed ok",
        }

    def stop_stack(self, _params: object, **_kwargs: object) -> dict[str, object]:
        return {"derived_actual_state": "stopped"}

    def purge_stack(self, _params: object, **_kwargs: object) -> dict[str, object]:
        return {
            "removed_containers": ["abc123"],
            "removed_volumes": ["akira_data"],
            "removed_networks": ["akira_internal"],
            "removed_images": [],
            "removed_project_dir": False,
            "removed_secrets_file": False,
        }

    def list_secret_keys(self, _app_id: str, **_kwargs: object) -> dict[str, object]:
        return {
            "configured_keys": [],
            "file_exists": False,
            "last_modified_at": None,
            "sops_available": True,
            "age_key_ready": True,
        }


def _wait_for_lock_clear(sf: sessionmaker[OrmSession], app_row_id: str, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sf() as db:
            if db.get(AppOperationLock, app_row_id) is None:
                return
        time.sleep(0.02)
    raise AssertionError("Operation lock was not released before timeout.")


@pytest.fixture
def env_setup(tmp_path: Path):
    reset_session_factory()
    db_file = tmp_path / "m2_dep.db"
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
    fake_agent = _FakeAgentClient()
    app = create_app(settings, session_factory=sf)
    app.state.agent_client = fake_agent

    with TestClient(app, base_url="https://testserver") as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "AdminPassword!2026"},
        )
        assert login.status_code == 200
        csrf = login.json()["csrf_token"]
        yield client, csrf, sf, fake_agent

    engine.dispose()
    reset_session_factory()


def test_lifecycle_auth_csrf_preflight_and_required_secrets(env_setup) -> None:
    client, csrf, sf, fake_agent = env_setup
    hdrs = {"X-CSRF-Token": csrf}

    # Register secret-requiring app
    r_reg = client.post(
        "/api/v1/apps",
        headers=hdrs,
        json={"manifest_yaml": SECRET_MANIFEST, "compose_yaml": SIMPLE_COMPOSE},
    )
    assert r_reg.status_code == 201

    # Missing CSRF -> 403
    assert client.post("/api/v1/apps/akira/deploy").status_code == 403

    # Agent unreachable -> 503 leaves desired_state untouched & zero deployments
    fake_agent.docker_reachable = False
    r_503 = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_503.status_code == 503
    with sf() as db:
        app_row = db.scalars(select(App).where(App.app_id == "akira")).one()
        assert app_row.desired_state == AppDesiredState.REGISTERED.value
        assert db.scalars(select(Deployment)).all() == []

    # required_secrets -> synchronous 422 MANIFEST_VALIDATION_FAILED
    fake_agent.docker_reachable = True
    r_sec = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_sec.status_code == 422
    assert r_sec.json()["code"] == "MANIFEST_VALIDATION_FAILED"


def test_deploy_failure_no_auto_rollback_lock_release_rollback_stop_purge(env_setup) -> None:
    client, csrf, sf, fake_agent = env_setup
    hdrs = {"X-CSRF-Token": csrf}

    r_reg = client.post(
        "/api/v1/apps",
        headers=hdrs,
        json={"manifest_yaml": SIMPLE_MANIFEST, "compose_yaml": SIMPLE_COMPOSE},
    )
    assert r_reg.status_code == 201
    with sf() as db:
        app_row_id = db.scalars(select(App).where(App.app_id == "akira")).one().id

    # 1. Successful deploy + concurrent lock conflict (409)
    fake_agent.deploy_delay_s = 0.2
    r_dep1 = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_dep1.status_code == 202
    dep1_id = r_dep1.json()["deployment_id"]
    r_conflict = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_conflict.status_code == 409
    _wait_for_lock_clear(sf, app_row_id)
    fake_agent.deploy_delay_s = 0.0

    with sf() as db:
        dep1 = db.get(Deployment, dep1_id)
        assert dep1 is not None and dep1.status == DeploymentStatus.SUCCEEDED.value
        app_row = db.get(App, app_row_id)
        assert app_row is not None and app_row.actual_state == AppActualState.RUNNING_HEALTHY.value

    # 2. Failed deploy (healthcheck timeout): NO auto-rollback, lock STILL released
    fake_agent.deploy_error = AgentClientError(
        code=AgentErrorCode.HEALTHCHECK_TIMEOUT,
        phase="healthcheck",
        detail="timed out",
        details={"log_tail": "boot failed", "source_revision": "c" * 40},
    )
    r_dep2 = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_dep2.status_code == 202
    dep2_id = r_dep2.json()["deployment_id"]
    _wait_for_lock_clear(sf, app_row_id)
    fake_agent.deploy_error = None

    with sf() as db:
        dep2 = db.get(Deployment, dep2_id)
        assert dep2 is not None and dep2.status == DeploymentStatus.FAILED.value
        assert dep2.failure_phase == "healthcheck"
        assert dep2.log_tail == "boot failed"
        app_after_fail = db.get(App, app_row_id)
        assert app_after_fail is not None
        assert app_after_fail.actual_state == AppActualState.FAILED.value
        # Failed deploy must NOT overwrite active_deployment_id.
        assert app_after_fail.active_deployment_id == dep1_id

    # 3. Rollback to failed deployment rejected (409); rollback to succeeded dep1 succeeds
    assert (
        client.post(
            "/api/v1/apps/akira/rollback",
            headers=hdrs,
            json={"target_deployment_id": dep2_id},
        ).status_code
        == 409
    )
    r_rb = client.post(
        "/api/v1/apps/akira/rollback",
        headers=hdrs,
        json={"target_deployment_id": dep1_id},
    )
    assert r_rb.status_code == 202
    rb_id = r_rb.json()["deployment_id"]
    _wait_for_lock_clear(sf, app_row_id)

    detail = client.get(f"/api/v1/deployments/{rb_id}")
    assert detail.status_code == 200
    assert detail.json()["rollback_of_deployment_id"] == dep1_id

    # Cursor pagination on deployments list
    page = client.get("/api/v1/apps/akira/deployments", params={"limit": 2})
    assert page.status_code == 200
    assert len(page.json()["items"]) == 2
    assert page.json()["pagination"]["has_more"] is True

    # Live runtime inspection endpoint
    rt = client.get("/api/v1/apps/akira/runtime")
    assert rt.status_code == 200
    assert rt.json()["actual_state"] == "running_healthy"

    # 4. Purge rejected while running (409) & bad confirmation (422)
    assert (
        client.post(
            "/api/v1/apps/akira/purge",
            headers=hdrs,
            json={"confirm_app_id": "wrong", "confirm_destroy_volumes": True, "reason": "cleanup"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/apps/akira/purge",
            headers=hdrs,
            json={"confirm_app_id": "akira", "confirm_destroy_volumes": True, "reason": "cleanup"},
        ).status_code
        == 409
    )

    # 5. Stop -> Purge atomically disables existing Route row (HQ Condition 2)
    r_stop = client.post("/api/v1/apps/akira/stop", headers=hdrs)
    assert r_stop.status_code == 202
    _wait_for_lock_clear(sf, app_row_id)

    with sf() as db:
        db.add(
            Route(
                app_row_id=app_row_id,
                app_id="akira",
                subdomain="akira",
                hostname="akira.localhost",
                upstream_service="web",
                upstream_host="hub-akira",
                internal_port=8000,
                enabled=True,
                sync_status=RouteSyncStatus.SYNCED.value,
            )
        )
        db.commit()

    r_purge = client.post(
        "/api/v1/apps/akira/purge",
        headers=hdrs,
        json={"confirm_app_id": "akira", "confirm_destroy_volumes": True, "reason": "retire"},
    )
    assert r_purge.status_code == 202
    _wait_for_lock_clear(sf, app_row_id)

    with sf() as db:
        app_row = db.get(App, app_row_id)
        assert app_row is not None
        assert app_row.purged_at is not None
        assert app_row.unregistered_at is not None
        assert app_row.routing_enabled is False
        route_row = db.scalars(select(Route).where(Route.app_row_id == app_row_id)).one()
        assert route_row.enabled is False
        assert route_row.sync_status == RouteSyncStatus.REMOVED.value
        audit_actions = {ev.action for ev in db.scalars(select(AuditEvent)).all()}
        assert "app.deploy" in audit_actions
        assert "app.deploy.succeeded" in audit_actions
        assert "app.deploy.failed" in audit_actions
        assert "app.rollback" in audit_actions
        assert "app.stop.completed" in audit_actions
        assert "app.purge.completed" in audit_actions


def test_start_restart_carry_forward_and_unexpected_worker_exception_and_oci_override(env_setup) -> None:
    client, csrf, sf, fake_agent = env_setup
    hdrs = {"X-CSRF-Token": csrf}

    # Register git app
    assert (
        client.post(
            "/api/v1/apps",
            headers=hdrs,
            json={"manifest_yaml": SIMPLE_MANIFEST, "compose_yaml": SIMPLE_COMPOSE},
        ).status_code
        == 201
    )
    with sf() as db:
        app_row_id = db.scalars(select(App).where(App.app_id == "akira")).one().id
        # Force stopped state with NO prior succeeded deployment -> start returns 409.
        app_row = db.get(App, app_row_id)
        assert app_row is not None
        app_row.actual_state = AppActualState.STOPPED.value
        db.commit()

    assert client.post("/api/v1/apps/akira/start", headers=hdrs).status_code == 409

    # Deploy once to create a succeeded deployment with provenance.
    r_dep = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_dep.status_code == 202
    _wait_for_lock_clear(sf, app_row_id)

    # Restart carries forward prior source_revision & image_tags.
    fake_agent.deploy_calls.clear()
    r_restart = client.post("/api/v1/apps/akira/restart", headers=hdrs)
    assert r_restart.status_code == 202
    _wait_for_lock_clear(sf, app_row_id)
    restart_params = fake_agent.deploy_calls[-1]
    assert restart_params.source.pinned_revision == "a" * 40  # type: ignore[attr-defined]
    assert restart_params.pinned_image_tags == {"web": "lovshik-hub/akira/web:abcdef123456"}  # type: ignore[attr-defined]

    # Stop then start also carries forward prior provenance.
    assert client.post("/api/v1/apps/akira/stop", headers=hdrs).status_code == 202
    _wait_for_lock_clear(sf, app_row_id)
    fake_agent.deploy_calls.clear()
    r_start = client.post("/api/v1/apps/akira/start", headers=hdrs)
    assert r_start.status_code == 202
    _wait_for_lock_clear(sf, app_row_id)
    start_params = fake_agent.deploy_calls[-1]
    assert start_params.source.pinned_revision == "a" * 40  # type: ignore[attr-defined]
    assert start_params.pinned_image_tags == {"web": "lovshik-hub/akira/web:abcdef123456"}  # type: ignore[attr-defined]

    # Unexpected non-AgentClientError exception inside deploy_stack still releases lock & marks failed.
    fake_agent.deploy_error = RuntimeError("unexpected boom")
    r_boom = client.post("/api/v1/apps/akira/deploy", headers=hdrs)
    assert r_boom.status_code == 202
    boom_id = r_boom.json()["deployment_id"]
    _wait_for_lock_clear(sf, app_row_id)
    fake_agent.deploy_error = None
    with sf() as db:
        boom_dep = db.get(Deployment, boom_id)
        assert boom_dep is not None and boom_dep.status == DeploymentStatus.FAILED.value
        assert boom_dep.failure_phase == "agent_error"

    # source_ref override on digest-pinned OCI app returns 422 MANIFEST_VALIDATION_FAILED.
    oci_manifest = f"""
schema_version: "1.0"
app:
  id: tymora
  name: Tymora
  source:
    type: oci
    image: ghcr.io/example/tymora
    digest: sha256:{'0' * 64}
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""
    assert (
        client.post(
            "/api/v1/apps",
            headers=hdrs,
            json={"manifest_yaml": oci_manifest, "compose_yaml": SIMPLE_COMPOSE},
        ).status_code
        == 201
    )
    r_oci_ref = client.post(
        "/api/v1/apps/tymora/deploy",
        headers=hdrs,
        json={"source_ref": "latest"},
    )
    assert r_oci_ref.status_code == 422
    assert r_oci_ref.json()["code"] == "MANIFEST_VALIDATION_FAILED"
