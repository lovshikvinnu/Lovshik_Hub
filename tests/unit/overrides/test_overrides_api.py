"""Unit tests for M3 /overrides API, validation, clamping, history, and deploy integration."""

from __future__ import annotations

import json
from pathlib import Path
import time

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models import AuditEvent, Deployment, DeploymentStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"

APP_MANIFEST = """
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
  resources:
    memory_mb: 256
    cpus: 0.5
env:
  defaults:
    LOG_LEVEL: info
    FEATURE_FLAG: "off"
  required_secrets:
    - name: DB_PASSWORD
      description: database password
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

NO_SECRET_MANIFEST = """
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
  resources:
    memory_mb: 256
    cpus: 0.5
env:
  defaults:
    LOG_LEVEL: info
    FEATURE_FLAG: "off"
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

APP_COMPOSE = """
services:
  web:
    image: alpine:3.20
"""


class _FakeAgentClient:
    def __init__(self) -> None:
        self.deploy_calls: list[object] = []

    def ping(self, **_kwargs: object) -> dict[str, object]:
        return {"docker_reachable": True, "compose_available": True, "caddy_reachable": False}

    def deploy_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        self.deploy_calls.append(params)
        return {
            "source_revision": "a" * 40,
            "override_sha256": "b" * 64,
            "override_yaml": "services: {}",
            "image_tags": {"web": "lovshik-hub/akira/web:abcdef123456"},
            "log_tail": "ok",
        }


def _make_env(tmp_path: Path, *, manifest_yaml: str = APP_MANIFEST, **setting_overrides: object):
    db_file = tmp_path / "overrides.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        cookie_secure=False,
        max_memory_mb=2048,
        max_cpus=2.0,
        deploy_health_timeout_max_s=120,
        **setting_overrides,  # type: ignore[arg-type]
    )
    app = create_app(settings, session_factory=sf)
    agent = _FakeAgentClient()
    app.state.agent_client = agent
    return app, sf, settings, engine, agent, manifest_yaml


def _login_and_register(client: TestClient, manifest_yaml: str) -> str:
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    reg = client.post(
        "/api/v1/apps",
        headers={"X-CSRF-Token": csrf},
        json={"manifest_yaml": manifest_yaml, "compose_yaml": APP_COMPOSE},
    )
    assert reg.status_code == 201
    return csrf


def test_overrides_auth_and_csrf_enforced(tmp_path: Path) -> None:
    app, _sf, _settings, engine, _agent, manifest = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/apps/akira/overrides").status_code == 401
            assert client.put("/api/v1/apps/akira/overrides", json={}).status_code == 401

            csrf = _login_and_register(client, manifest)
            res_no_csrf = client.put(
                "/api/v1/apps/akira/overrides",
                json={"overrides": {"resources": {"memory_mb": 512}}, "reason": "test"},
            )
            assert res_no_csrf.status_code == 403
            assert res_no_csrf.json()["code"] == "CSRF_VALIDATION_FAILED"

            del_no_csrf = client.delete("/api/v1/apps/akira/overrides")
            assert del_no_csrf.status_code == 403
            assert csrf
    finally:
        reset_session_factory()
        engine.dispose()


def test_overrides_lifecycle_versioning_optimistic_lock_reset_and_audit(tmp_path: Path) -> None:
    app, sf, _settings, engine, _agent, manifest = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = _login_and_register(client, manifest)
            headers = {"X-CSRF-Token": csrf}

            # Initial GET shows defaults & manifest values
            g0 = client.get("/api/v1/apps/akira/overrides")
            assert g0.status_code == 200
            b0 = g0.json()
            assert b0["active_version"] is None
            assert b0["effective"]["memory_mb"] == 256.0
            assert b0["effective"]["cpus"] == 0.5
            assert b0["effective"]["env_defaults"] == {"LOG_LEVEL": "info", "FEATURE_FLAG": "off"}
            assert b0["tier1_limits"]["max_memory_mb"] == 2048

            # Idempotent DELETE when nothing active emits no reset audit event
            d0 = client.delete("/api/v1/apps/akira/overrides", headers=headers)
            assert d0.status_code == 204

            # PUT v1 with expected_version=0
            p1 = client.put(
                "/api/v1/apps/akira/overrides",
                headers=headers,
                json={
                    "overrides": {
                        "resources": {"memory_mb": 1024, "cpus": 1.5},
                        "env": {"LOG_LEVEL": "debug", "CUSTOM_NOTE": "non-secret-value"},
                        "logging": {"max_size": "25M", "max_file": 5},
                        "healthcheck": {"wait_timeout_s": 90, "poll_interval_s": 5},
                    },
                    "reason": "Scale up for peak traffic",
                    "expected_version": 0,
                },
            )
            assert p1.status_code == 200
            b1 = p1.json()
            assert b1["active_version"] == 1
            assert b1["active_override"]["overrides"]["logging"]["max_size"] == "25m"
            assert b1["effective"]["memory_mb"] == 1024.0
            assert b1["effective"]["cpus"] == 1.5
            assert b1["effective"]["env_defaults"] == {
                "LOG_LEVEL": "debug",
                "FEATURE_FLAG": "off",
                "CUSTOM_NOTE": "non-secret-value",
            }
            assert b1["effective"]["log_max_size"] == "25m"
            assert b1["effective"]["log_max_file"] == "5"
            assert b1["effective"]["healthcheck"] == {"wait_timeout_s": 90, "poll_interval_s": 5}

            # Stale expected_version -> 409 conflict
            p_conflict = client.put(
                "/api/v1/apps/akira/overrides",
                headers=headers,
                json={
                    "overrides": {"resources": {"memory_mb": 512}},
                    "reason": "Stale write",
                    "expected_version": 0,
                },
            )
            assert p_conflict.status_code == 409
            assert p_conflict.json()["code"] == "STATE_OR_LOCK_CONFLICT"

            # PUT v2 supersedes v1
            p2 = client.put(
                "/api/v1/apps/akira/overrides",
                headers=headers,
                json={
                    "overrides": {"resources": {"memory_mb": 512}},
                    "reason": "Reduce memory",
                    "expected_version": 1,
                },
            )
            assert p2.status_code == 200
            assert p2.json()["active_version"] == 2

            # DELETE resets active override (204)
            d1 = client.delete(
                "/api/v1/apps/akira/overrides?reason=Return+to+defaults",
                headers=headers,
            )
            assert d1.status_code == 204

            # PUT after reset allocates version 3 (never reuses 1 or 2)
            p3 = client.put(
                "/api/v1/apps/akira/overrides",
                headers=headers,
                json={
                    "overrides": {"logging": {"max_file": 2}},
                    "reason": "Re-apply minimal override",
                    "expected_version": 0,
                },
            )
            assert p3.status_code == 200
            assert p3.json()["active_version"] == 3

            # History pagination across v1, v2, v3
            h1 = client.get("/api/v1/apps/akira/overrides/history?limit=2")
            assert h1.status_code == 200
            assert [item["version"] for item in h1.json()["items"]] == [1, 2]
            assert h1.json()["pagination"]["has_more"] is True
            cursor = h1.json()["pagination"]["next_cursor"]

            h2 = client.get(f"/api/v1/apps/akira/overrides/history?limit=2&cursor={cursor}")
            assert h2.status_code == 200
            assert [item["version"] for item in h2.json()["items"]] == [3]
            assert h2.json()["pagination"]["has_more"] is False

            # Audit log contains env_keys ONLY and zero env values
            with sf() as db:
                events = list(
                    db.scalars(
                        select(AuditEvent).where(
                            AuditEvent.action.in_(["app.override.updated", "app.override.reset"])
                        )
                    ).all()
                )
            updated = [e for e in events if e.action == "app.override.updated"]
            resets = [e for e in events if e.action == "app.override.reset"]
            assert len(updated) == 3
            assert len(resets) == 1
            for ev in updated:
                assert "non-secret-value" not in ev.details_json
            v1_details = json.loads(updated[0].details_json)
            assert v1_details["env_keys"] == ["CUSTOM_NOTE", "LOG_LEVEL"]
    finally:
        reset_session_factory()
        engine.dispose()


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"memory_mb": True}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"memory_mb": 512.5}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"memory_mb": 32}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"memory_mb": 4096}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"cpus": True}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"cpus": 0.05}}, "MANIFEST_VALIDATION_FAILED"),
        ({"resources": {"cpus": 3.0}}, "MANIFEST_VALIDATION_FAILED"),
        ({"logging": {"max_size": "51m"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"logging": {"max_size": "0m"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"logging": {"max_size": "10g"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"logging": {"max_file": 11}}, "MANIFEST_VALIDATION_FAILED"),
        ({"logging": {"max_file": True}}, "MANIFEST_VALIDATION_FAILED"),
        ({"healthcheck": {"wait_timeout_s": 5}}, "MANIFEST_VALIDATION_FAILED"),
        ({"healthcheck": {"wait_timeout_s": 999}}, "MANIFEST_VALIDATION_FAILED"),
        ({"healthcheck": {"poll_interval_s": 1}}, "MANIFEST_VALIDATION_FAILED"),
        ({"healthcheck": {"poll_interval_s": 31}}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {"bad-key": "ok"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {"DB_PASSWORD": "x"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {"PATH": "/tmp"}}, "COMPOSE_SECURITY_VIOLATION"),
        ({"env": {"LD_PRELOAD": "/tmp/x.so"}}, "COMPOSE_SECURITY_VIOLATION"),
        ({"env": {"HUB_ENV": "production"}}, "COMPOSE_SECURITY_VIOLATION"),
        ({"env": {"SOPS_AGE_KEY": "abc"}}, "COMPOSE_SECURITY_VIOLATION"),
        ({"env": {"OK_KEY": "line1\nline2"}}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {"OK_KEY": "x" * 4097}}, "MANIFEST_VALIDATION_FAILED"),
        ({"env": {"MY_API_KEY": "super-secret-value-123"}}, "COMPOSE_SECURITY_VIOLATION"),
        ({"env": {"CONN_URL": "postgres://user:super-secret-pass@db/app"}}, "COMPOSE_SECURITY_VIOLATION"),
    ],
)
def test_overrides_validation_rejects_invalid_and_secret_inputs(
    tmp_path: Path,
    overrides: dict[str, object],
    expected_code: str,
) -> None:
    app, _sf, _settings, engine, _agent, manifest = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = _login_and_register(client, manifest)
            resp = client.put(
                "/api/v1/apps/akira/overrides",
                headers={"X-CSRF-Token": csrf},
                json={"overrides": overrides, "reason": "validation test"},
            )
            assert resp.status_code == 422
            body = resp.json()
            assert body["code"] == expected_code
            assert "super-secret-value-123" not in json.dumps(body)
            assert "super-secret-pass" not in json.dumps(body)
    finally:
        reset_session_factory()
        engine.dispose()


def test_overrides_clamped_when_tier1_ceilings_lowered_and_applied_to_deploy(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "clamp.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    high_settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        cookie_secure=False,
        max_memory_mb=4096,
        max_cpus=4.0,
        deploy_health_timeout_max_s=300,
    )
    low_settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        cookie_secure=False,
        max_memory_mb=1024,
        max_cpus=1.0,
        deploy_health_timeout_max_s=60,
    )

    try:
        app_high = create_app(high_settings, session_factory=sf)
        with TestClient(app_high) as client:
            csrf = _login_and_register(client, NO_SECRET_MANIFEST)
            put_res = client.put(
                "/api/v1/apps/akira/overrides",
                headers={"X-CSRF-Token": csrf},
                json={
                    "overrides": {
                        "resources": {"memory_mb": 2048, "cpus": 2.5},
                        "env": {"LOG_LEVEL": "debug"},
                        "logging": {"max_size": "20m", "max_file": 4},
                        "healthcheck": {"wait_timeout_s": 180, "poll_interval_s": 7},
                    },
                    "reason": "Initially under high ceiling",
                },
            )
            assert put_res.status_code == 200
            assert put_res.json()["clamped_fields"] == []

        # Restart with lowered Tier-1 ceilings: must clamp downward without error
        app_low = create_app(low_settings, session_factory=sf)
        agent = _FakeAgentClient()
        app_low.state.agent_client = agent
        with TestClient(app_low) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            csrf = login.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf}

            view = client.get("/api/v1/apps/akira/overrides")
            assert view.status_code == 200
            body = view.json()
            assert body["clamped_fields"] == [
                "healthcheck.wait_timeout_s",
                "resources.cpus",
                "resources.memory_mb",
            ]
            assert body["effective"]["memory_mb"] == 1024.0
            assert body["effective"]["cpus"] == 1.0
            assert body["effective"]["healthcheck"]["wait_timeout_s"] == 60
            assert body["effective"]["healthcheck"]["poll_interval_s"] == 7

            dep_res = client.post("/api/v1/apps/akira/deploy", headers=headers)
            assert dep_res.status_code == 202
            dep_id = dep_res.json()["deployment_id"]

            for _ in range(50):
                d = client.get(f"/api/v1/deployments/{dep_id}")
                if d.json()["status"] in (DeploymentStatus.SUCCEEDED.value, DeploymentStatus.FAILED.value):
                    break
                time.sleep(0.05)

            assert len(agent.deploy_calls) == 1
            sent_params = agent.deploy_calls[0]
            assert sent_params.effective_config.memory_mb == 1024.0  # type: ignore[attr-defined]
            assert sent_params.effective_config.cpus == 1.0  # type: ignore[attr-defined]
            assert sent_params.effective_config.env_defaults["LOG_LEVEL"] == "debug"  # type: ignore[attr-defined]
            assert sent_params.effective_config.log_max_size == "20m"  # type: ignore[attr-defined]
            assert sent_params.effective_config.log_max_file == "4"  # type: ignore[attr-defined]
            assert sent_params.health_wait_timeout_s == 60  # type: ignore[attr-defined]
            assert sent_params.health_poll_interval_s == 7  # type: ignore[attr-defined]

            with sf() as db:
                dep_row = db.get(Deployment, dep_id)
                assert dep_row is not None
                snap = json.loads(dep_row.effective_config_json)
            assert snap["config_override_version"] == 1
            assert snap["clamped_fields"] == [
                "healthcheck.wait_timeout_s",
                "resources.cpus",
                "resources.memory_mb",
            ]

            # Immediately after deploy, pending_redeploy is False
            after_deploy = client.get("/api/v1/apps/akira/overrides").json()
            assert after_deploy["pending_redeploy"] is False

            # Updating override flips pending_redeploy to True without auto-redeploy
            put2 = client.put(
                "/api/v1/apps/akira/overrides",
                headers=headers,
                json={
                    "overrides": {"env": {"LOG_LEVEL": "warn"}},
                    "reason": "Change log level post-deploy",
                },
            )
            assert put2.status_code == 200
            assert put2.json()["pending_redeploy"] is True
            assert len(agent.deploy_calls) == 1
    finally:
        reset_session_factory()
        engine.dispose()
