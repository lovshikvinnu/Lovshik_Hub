"""Unit tests for write-only /secrets API, redaction, pre-flight, unregister, and purge."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from hub.agent.client import AgentUnavailableError
from hub.agent.protocol import AgentErrorCode
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models import AuditEvent, DeploymentStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"

SECRET_MANIFEST = """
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
env:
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
  id: plain
  name: Plain
  source:
    type: git
    repository_url: https://github.com/example/plain.git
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

SIMPLE_COMPOSE = """
services:
  web:
    image: alpine:3.20
"""


class _FakeSecretAgent:
    def __init__(self) -> None:
        self.sops_available = True
        self.age_key_ready = True
        self.store: dict[str, dict[str, str]] = {}
        self.last_modified: dict[str, str] = {}
        self.raise_unavailable = False
        self.purge_calls: list[object] = []

    def ping(self, **_kwargs: object) -> dict[str, object]:
        return {"docker_reachable": True, "compose_available": True, "caddy_reachable": False}

    def list_secret_keys(self, app_id: str, **_kwargs: object) -> dict[str, object]:
        if self.raise_unavailable:
            raise AgentUnavailableError(
                code=AgentErrorCode.SOPS_UNAVAILABLE,
                detail="SOPS unavailable.",
            )
        app_map = self.store.get(app_id, {})
        return {
            "configured_keys": sorted(app_map.keys()),
            "file_exists": bool(app_map),
            "last_modified_at": self.last_modified.get(app_id),
            "sops_available": self.sops_available,
            "age_key_ready": self.age_key_ready,
        }

    def upsert_secrets(self, params: object, **_kwargs: object) -> dict[str, object]:
        if self.raise_unavailable:
            raise AgentUnavailableError(
                code=AgentErrorCode.SOPS_UNAVAILABLE,
                detail="SOPS unavailable.",
            )
        app_id = getattr(params, "app_id")
        secrets = getattr(params, "secrets")
        merged = {**self.store.get(app_id, {}), **secrets}
        self.store[app_id] = merged
        self.last_modified[app_id] = datetime.now(timezone.utc).isoformat()
        return {
            "configured_keys": sorted(merged.keys()),
            "file_exists": True,
            "last_modified_at": self.last_modified[app_id],
        }

    def delete_secret(self, params: object, **_kwargs: object) -> dict[str, object]:
        app_id = getattr(params, "app_id")
        key_name = getattr(params, "key_name")
        app_map = self.store.get(app_id, {})
        if key_name not in app_map:
            return {
                "configured_keys": sorted(app_map.keys()),
                "file_exists": bool(app_map),
                "last_modified_at": self.last_modified.get(app_id),
                "deleted": False,
            }
        del app_map[key_name]
        if not app_map:
            self.store.pop(app_id, None)
            self.last_modified.pop(app_id, None)
            return {"configured_keys": [], "file_exists": False, "last_modified_at": None, "deleted": True}
        self.last_modified[app_id] = datetime.now(timezone.utc).isoformat()
        return {
            "configured_keys": sorted(app_map.keys()),
            "file_exists": True,
            "last_modified_at": self.last_modified[app_id],
            "deleted": True,
        }

    def deploy_stack(self, _params: object, **_kwargs: object) -> dict[str, object]:
        return {
            "source_revision": "a" * 40,
            "override_sha256": "b" * 64,
            "override_yaml": "services: {}",
            "image_tags": {"web": "lovshik-hub/akira/web:abcdef123456"},
            "log_tail": "ok",
        }

    def stop_stack(self, _params: object, **_kwargs: object) -> dict[str, object]:
        return {"derived_actual_state": "stopped"}

    def sync_caddy_route(self, _params: object, **_kwargs: object) -> dict[str, object]:
        return {"action": "remove", "changed": False}

    def purge_stack(self, params: object, **_kwargs: object) -> dict[str, object]:
        self.purge_calls.append(params)
        remove_secrets = bool(getattr(params, "remove_secrets", False))
        app_id = getattr(params, "app_id")
        removed = False
        if remove_secrets and app_id in self.store:
            self.store.pop(app_id, None)
            removed = True
        return {
            "removed_containers": [],
            "removed_volumes": [],
            "removed_networks": [],
            "removed_images": [],
            "removed_project_dir": False,
            "removed_secrets_file": removed,
        }


def _make_env(tmp_path: Path):
    db_file = tmp_path / "secrets.db"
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
        sops_age_key_file=tmp_path / "keys.txt",
        sops_age_recipients=("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p",),
    )
    app = create_app(settings, session_factory=sf)
    agent = _FakeSecretAgent()
    app.state.agent_client = agent
    return app, sf, engine, agent


def _login_and_register(client: TestClient, manifest_yaml: str = SECRET_MANIFEST) -> str:
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    reg = client.post(
        "/api/v1/apps",
        headers={"X-CSRF-Token": csrf},
        json={"manifest_yaml": manifest_yaml, "compose_yaml": SIMPLE_COMPOSE},
    )
    assert reg.status_code == 201
    return csrf


def test_secrets_auth_csrf_write_only_and_audit(tmp_path: Path) -> None:
    app, sf, engine, _agent = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/apps/akira/secrets").status_code == 401
            assert client.put("/api/v1/apps/akira/secrets", json={}).status_code == 401

            csrf = _login_and_register(client)
            headers = {"X-CSRF-Token": csrf}

            assert client.put("/api/v1/apps/akira/secrets", json={"secrets": {"A": "1"}, "reason": "x"}).status_code == 403
            assert client.delete("/api/v1/apps/akira/secrets/A").status_code == 403

            g0 = client.get("/api/v1/apps/akira/secrets")
            assert g0.status_code == 200
            assert g0.headers.get("Cache-Control") == "no-store"
            assert g0.json()["missing_required"] == ["DB_PASSWORD"]
            assert g0.json()["sops_configured"] is True

            secret_val = "super-sensitive-p@ss$123"
            p1 = client.put(
                "/api/v1/apps/akira/secrets",
                headers=headers,
                json={"secrets": {"DB_PASSWORD": secret_val, "OPT_KEY": "opt-secret-456"}, "reason": "Initial seed"},
            )
            assert p1.status_code == 200
            assert p1.headers.get("Cache-Control") == "no-store"
            body = p1.json()
            assert body["configured_keys"] == ["DB_PASSWORD", "OPT_KEY"]
            assert body["missing_required"] == []
            assert body["extra_keys"] == ["OPT_KEY"]
            assert secret_val not in json.dumps(body)
            assert "opt-secret-456" not in json.dumps(body)

            d1 = client.delete("/api/v1/apps/akira/secrets/OPT_KEY?reason=cleanup", headers=headers)
            assert d1.status_code == 204
            d_noop = client.delete("/api/v1/apps/akira/secrets/OPT_KEY", headers=headers)
            assert d_noop.status_code == 204

            with sf() as db:
                events = list(
                    db.scalars(
                        select(AuditEvent).where(
                            AuditEvent.action.in_(["app.secret.upserted", "app.secret.deleted"])
                        )
                    ).all()
                )
            assert len([e for e in events if e.action == "app.secret.upserted"]) == 1
            assert len([e for e in events if e.action == "app.secret.deleted"]) == 1
            for ev in events:
                assert secret_val not in ev.details_json
                assert "opt-secret-456" not in ev.details_json
    finally:
        reset_session_factory()
        engine.dispose()


def test_secrets_validation_error_redacts_input_values_and_keys(tmp_path: Path) -> None:
    app, _sf, engine, _agent = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = _login_and_register(client)
            headers = {"X-CSRF-Token": csrf}

            # Extra field + secret value in request must NOT leak in 422
            bad_req = client.put(
                "/api/v1/apps/akira/secrets",
                headers=headers,
                json={
                    "secrets": {"sk-SECRET-KEY-XYZ": "SECRET-VALUE-ABC"},
                    "reason": "oops",
                    "unexpected": "LEAK-EXTRA-789",
                },
            )
            assert bad_req.status_code == 422
            assert bad_req.headers.get("Cache-Control") == "no-store"
            text = json.dumps(bad_req.json())
            assert "sk-SECRET-KEY-XYZ" not in text
            assert "SECRET-VALUE-ABC" not in text
            assert "LEAK-EXTRA-789" not in text

            # Non-dict secrets triggers RequestValidationError with redaction
            bad_type = client.put(
                "/api/v1/apps/akira/secrets",
                headers=headers,
                json={"secrets": "SECRET-RAW-STRING-999", "reason": "bad"},
            )
            assert bad_type.status_code == 422
            assert "SECRET-RAW-STRING-999" not in json.dumps(bad_type.json())
    finally:
        reset_session_factory()
        engine.dispose()


def test_secrets_unavailable_returns_503_and_preflight_behavior(tmp_path: Path) -> None:
    app, _sf, engine, agent = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = _login_and_register(client, SECRET_MANIFEST)
            reg_plain = client.post(
                "/api/v1/apps",
                headers={"X-CSRF-Token": csrf},
                json={"manifest_yaml": NO_SECRET_MANIFEST, "compose_yaml": SIMPLE_COMPOSE},
            )
            assert reg_plain.status_code == 201
            headers = {"X-CSRF-Token": csrf}

            # 1. SOPS unavailable -> 503 on /secrets and on deploy of secret-requiring app
            agent.sops_available = False
            assert client.post("/api/v1/apps/akira/deploy", headers=headers).status_code == 503
            agent.raise_unavailable = True
            assert client.get("/api/v1/apps/akira/secrets").status_code == 503
            agent.raise_unavailable = False

            # 2. App with NO required_secrets deploys cleanly even when SOPS is unavailable!
            plain_dep = client.post("/api/v1/apps/plain/deploy", headers=headers)
            assert plain_dep.status_code == 202

            # 3. Missing required secret -> 422 listing key name only
            agent.sops_available = True
            missing_dep = client.post("/api/v1/apps/akira/deploy", headers=headers)
            assert missing_dep.status_code == 422
            assert missing_dep.json()["code"] == "MANIFEST_VALIDATION_FAILED"
            assert "DB_PASSWORD" in missing_dep.json()["detail"]

            # 4. After upsert, deploy proceeds (202)
            assert (
                client.put(
                    "/api/v1/apps/akira/secrets",
                    headers=headers,
                    json={"secrets": {"DB_PASSWORD": "real-value-123"}, "reason": "add"},
                ).status_code
                == 200
            )
            ok_dep = client.post("/api/v1/apps/akira/deploy", headers=headers)
            assert ok_dep.status_code == 202
            dep_id = ok_dep.json()["deployment_id"]
            for _ in range(50):
                st = client.get(f"/api/v1/deployments/{dep_id}").json()["status"]
                if st in (DeploymentStatus.SUCCEEDED.value, DeploymentStatus.FAILED.value):
                    break
                time.sleep(0.05)

            # 5. Stop + purge(remove_secrets=True) forwards flag and removes secret
            client.post("/api/v1/apps/akira/stop", headers=headers)
            time.sleep(0.1)
            purge_res = client.post(
                "/api/v1/apps/akira/purge",
                headers=headers,
                json={
                    "confirm_app_id": "akira",
                    "confirm_destroy_volumes": True,
                    "remove_secrets": True,
                    "reason": "clean teardown",
                },
            )
            assert purge_res.status_code == 202
            time.sleep(0.1)
            assert len(agent.purge_calls) == 1
            assert getattr(agent.purge_calls[0], "remove_secrets") is True
            assert "akira" not in agent.store
    finally:
        reset_session_factory()
        engine.dispose()


def test_unregister_preserves_encrypted_secrets(tmp_path: Path) -> None:
    app, _sf, engine, agent = _make_env(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = _login_and_register(client)
            headers = {"X-CSRF-Token": csrf}
            assert (
                client.put(
                    "/api/v1/apps/akira/secrets",
                    headers=headers,
                    json={"secrets": {"DB_PASSWORD": "keep-me-on-unregister"}, "reason": "seed"},
                ).status_code
                == 200
            )
            assert client.delete("/api/v1/apps/akira", headers=headers).status_code == 204
            assert agent.store["akira"]["DB_PASSWORD"] == "keep-me-on-unregister"
            assert agent.purge_calls == []
    finally:
        reset_session_factory()
        engine.dispose()
