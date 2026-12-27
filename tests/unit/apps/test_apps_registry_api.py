"""Comprehensive tests for M1 T6 `/api/v1/apps` registration and registry endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import subprocess
import urllib.request
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from hub.api.errors import PROBLEM_MEDIA_TYPE, ErrorCode
from hub.app import create_app
from hub.audit.exceptions import AuditCleanupError, AuditPersistenceError
from hub.apps.service import register_app, unregister_app, update_app_metadata
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import OrmSession
from hub.db.models import App, AppActualState, AppDesiredState, AuditEvent, AuditOutcome, User
from hub.schemas.apps import AppUpdateRequest


def _git_manifest(
    app_id: str = "akira",
    *,
    name: str = "Akira",
    description: str | None = "AI assistant service",
    subdomain: str | None = None,
) -> str:
    desc_line = f"  description: {description}\n" if description is not None else ""
    routing_block = (
        f"routing:\n  enabled: false\n  subdomain: {subdomain}\n"
        if subdomain is not None
        else ""
    )
    return (
        'schema_version: "1.0"\n'
        "app:\n"
        f"  id: {app_id}\n"
        f"  name: {name}\n"
        f"{desc_line}"
        "  source:\n"
        "    type: git\n"
        f"    repository_url: https://github.com/example/{app_id}.git\n"
        "    default_ref: main\n"
        "runtime:\n"
        "  compose_file: compose.yaml\n"
        "  entrypoint_service: api\n"
        "  internal_port: 8000\n"
        f"{routing_block}"
        "healthcheck:\n"
        "  path: /health\n"
        "  interval_seconds: 15\n"
        "  timeout_seconds: 5\n"
        "  retries: 3\n"
        "  start_period_seconds: 20\n"
    )


def _oci_manifest(app_id: str = "tymora", *, subdomain: str | None = "tymora") -> str:
    digest = "sha256:" + ("0123456789abcdef" * 4)
    routing_block = (
        f"routing:\n  enabled: false\n  subdomain: {subdomain}\n"
        if subdomain is not None
        else ""
    )
    return (
        'schema_version: "1.0"\n'
        "app:\n"
        f"  id: {app_id}\n"
        "  name: Tymora\n"
        "  source:\n"
        "    type: oci\n"
        "    image: ghcr.io/example/tymora\n"
        f"    digest: {digest}\n"
        "runtime:\n"
        "  compose_file: compose.yaml\n"
        "  entrypoint_service: web\n"
        "  internal_port: 8080\n"
        f"{routing_block}"
        "healthcheck:\n"
        "  path: /healthz\n"
        "  interval_seconds: 15\n"
        "  timeout_seconds: 5\n"
        "  retries: 3\n"
        "  start_period_seconds: 10\n"
    )


NAMED_VOLUME_COMPOSE = """
services:
  api:
    image: ghcr.io/example/akira:1.0
    volumes:
      - akira_data:/app/data
volumes:
  akira_data: {}
"""

OCI_VOLUMELESS_COMPOSE = """
services:
  web:
    image: ghcr.io/example/tymora:1.0
"""

RELATIVE_BIND_COMPOSE = """
services:
  api:
    image: ghcr.io/example/akira:1.0
    volumes:
      - ./data:/app/data
"""


def _csrf_headers(csrf_token: str, request_id: str = "req-t6-test") -> dict[str, str]:
    return {"X-CSRF-Token": csrf_token, "X-Request-ID": request_id}


def test_register_git_and_oci_apps_persists_cleanly_without_side_effects(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
    projects_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, csrf = admin_client

    def _forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("Registration must never invoke subprocess, shell, or network!")

    monkeypatch.setattr(subprocess, "Popen", _forbid)
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(os, "system", _forbid)
    monkeypatch.setattr(socket, "create_connection", _forbid)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid)

    git_manifest = _git_manifest("akira", subdomain="akira")
    r_git = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf, "req-git-1"),
        json={"manifest_yaml": git_manifest, "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r_git.status_code == 201
    git_body = r_git.json()
    assert git_body["app_id"] == "akira"
    assert git_body["name"] == "Akira"
    assert git_body["description"] == "AI assistant service"
    assert git_body["source_type"] == "git"
    assert git_body["source_url"] == "https://github.com/example/akira.git"
    assert git_body["source_ref"] == "main"
    assert git_body["manifest_version"] == "1.0"
    assert git_body["subdomain"] == "akira"
    assert git_body["routing_enabled"] is False
    assert git_body["desired_state"] == "registered"
    assert git_body["actual_state"] == "registered"
    assert "manifest_yaml" not in git_body
    assert "compose_yaml" not in git_body
    assert str(projects_root) not in r_git.text

    # Projects root remains untouched (candidate dir was NOT created automatically).
    assert not (projects_root / "akira").exists()

    oci_manifest = _oci_manifest("tymora", subdomain="tymora")
    r_oci = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf, "req-oci-1"),
        json={"manifest_yaml": oci_manifest, "compose_yaml": OCI_VOLUMELESS_COMPOSE},
    )
    assert r_oci.status_code == 201
    oci_body = r_oci.json()
    assert oci_body["source_type"] == "oci"
    assert oci_body["source_url"] == "ghcr.io/example/tymora"
    assert oci_body["source_ref"].startswith("sha256:")
    assert oci_body["routing_enabled"] is False

    with apps_session_factory() as db:
        stored_git = db.scalars(select(App).where(App.app_id == "akira")).one()
        assert stored_git.manifest_yaml == git_manifest
        assert stored_git.compose_yaml == NAMED_VOLUME_COMPOSE
        assert stored_git.routing_enabled is False
        assert stored_git.desired_state == AppDesiredState.REGISTERED.value
        assert stored_git.actual_state == AppActualState.REGISTERED.value

        audits = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "app.register")
        ).all()
        assert len(audits) == 2
        assert all(ev.outcome == AuditOutcome.SUCCESS.value for ev in audits)


def test_register_relative_bind_mount_requires_existing_trusted_candidate_dir(
    admin_client: tuple[TestClient, str],
    projects_root: Path,
) -> None:
    client, csrf = admin_client

    # Absent <projects_root>/fieldsense rejects relative bind mount with 422 COMPOSE_SECURITY_VIOLATION.
    r_missing = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={
            "manifest_yaml": _git_manifest("fieldsense"),
            "compose_yaml": RELATIVE_BIND_COMPOSE,
        },
    )
    assert r_missing.status_code == 422
    assert r_missing.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_missing.json()["code"] == ErrorCode.COMPOSE_SECURITY_VIOLATION.value
    assert str(projects_root) not in r_missing.text

    # Existing trusted <projects_root>/fieldsense with ./data allows registration.
    app_dir = projects_root / "fieldsense"
    app_dir.mkdir()
    (app_dir / "data").mkdir()
    r_ok = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={
            "manifest_yaml": _git_manifest("fieldsense"),
            "compose_yaml": RELATIVE_BIND_COMPOSE,
        },
    )
    assert r_ok.status_code == 201


def test_register_validation_failures_unknown_fields_and_secret_non_disclosure(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client
    secret_val = "TOP_SECRET_PASSWORD_123456"

    # Unknown API field (e.g. caller-supplied project_dir) -> 422 INVALID_REQUEST
    r_unknown = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={
            "manifest_yaml": _git_manifest("akira"),
            "compose_yaml": NAMED_VOLUME_COMPOSE,
            "project_dir": "/etc",
        },
    )
    assert r_unknown.status_code == 422
    assert r_unknown.json()["code"] == ErrorCode.INVALID_REQUEST.value

    # Invalid manifest with literal secret -> 422 MANIFEST_VALIDATION_FAILED without leaking secret
    bad_manifest = _git_manifest("akira") + f"env:\n  defaults:\n    DB_PASSWORD: {secret_val}\n"
    r_manifest = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": bad_manifest, "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r_manifest.status_code == 422
    assert r_manifest.json()["code"] == ErrorCode.MANIFEST_VALIDATION_FAILED.value
    assert secret_val not in r_manifest.text

    # Unsupported schema version -> 422 UNSUPPORTED_SCHEMA_VERSION
    r_ver = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={
            "manifest_yaml": _git_manifest("akira").replace('"1.0"', '"2.0"'),
            "compose_yaml": NAMED_VOLUME_COMPOSE,
        },
    )
    assert r_ver.status_code == 422
    assert r_ver.json()["code"] == ErrorCode.UNSUPPORTED_SCHEMA_VERSION.value

    # Compose security violation -> 422 COMPOSE_SECURITY_VIOLATION
    r_compose = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={
            "manifest_yaml": _git_manifest("akira"),
            "compose_yaml": "services:\n  api:\n    privileged: true\n",
        },
    )
    assert r_compose.status_code == 422
    assert r_compose.json()["code"] == ErrorCode.COMPOSE_SECURITY_VIOLATION.value

    with apps_session_factory() as db:
        assert db.scalars(select(App)).all() == []
        fail_audits = db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "app.register",
                AuditEvent.outcome == AuditOutcome.FAILURE.value,
            )
        ).all()
        assert len(fail_audits) == 3
        assert all(secret_val not in ev.details_json for ev in fail_audits)


def test_register_duplicate_app_id_subdomain_and_db_race(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client
    r1 = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": _git_manifest("akira", subdomain="shared"), "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r1.status_code == 201

    # Duplicate active app_id -> 409 DUPLICATE_APP_ID
    r_dup_id = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": _git_manifest("akira", subdomain="other"), "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r_dup_id.status_code == 409
    assert r_dup_id.json()["code"] == ErrorCode.DUPLICATE_APP_ID.value

    # Duplicate active subdomain -> 409 DUPLICATE_APP_ID
    r_dup_sub = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": _git_manifest("otherapp", subdomain="shared"), "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r_dup_sub.status_code == 409
    assert r_dup_sub.json()["code"] == ErrorCode.DUPLICATE_APP_ID.value

    # Simulate a genuine concurrent SQLite uniqueness race after pre-check passed:
    # insert competing row on a separate session right when the App ORM row is added.
    orig_add = OrmSession.add
    race_injected = False

    def _race_add(session_self: OrmSession, instance: object, *args: object, **kwargs: object) -> None:
        nonlocal race_injected
        if not race_injected and isinstance(instance, App) and instance.app_id == "raceapp":
            race_injected = True
            with apps_session_factory() as other_db:
                now = datetime.now(timezone.utc)
                orig_add(
                    other_db,
                    App(
                        app_id="raceapp",
                        name="Competing Race App",
                        description=None,
                        source_type="git",
                        source_url="https://github.com/example/raceapp.git",
                        source_ref="main",
                        manifest_version="1.0",
                        manifest_yaml="schema_version: '1.0'",
                        compose_yaml="services: {}",
                        subdomain="raceapp",
                        routing_enabled=False,
                        desired_state=AppDesiredState.REGISTERED.value,
                        actual_state=AppActualState.REGISTERED.value,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                other_db.commit()
        orig_add(session_self, instance, *args, **kwargs)

    with patch.object(OrmSession, "add", autospec=True, side_effect=_race_add):
        r_race = client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf),
            json={"manifest_yaml": _git_manifest("raceapp", subdomain="raceapp"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        )
    assert r_race.status_code == 409
    assert r_race.json()["code"] == ErrorCode.DUPLICATE_APP_ID.value
    assert "UNIQUE constraint" not in r_race.text

    with apps_session_factory() as db:
        assert len(db.scalars(select(App)).all()) == 2


def test_list_get_and_cursor_pagination_stable_ordering(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client

    # Seed 5 active apps and 1 unregistered app; force identical timestamps on 3 apps to test tie-breaking.
    for slug in ("app-a", "app-b", "app-c", "app-d", "app-e", "app-gone"):
        resp = client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf),
            json={"manifest_yaml": _git_manifest(slug), "compose_yaml": NAMED_VOLUME_COMPOSE},
        )
        assert resp.status_code == 201

    del_resp = client.delete("/api/v1/apps/app-gone", headers=_csrf_headers(csrf))
    assert del_resp.status_code == 204

    same_ts = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)
    with apps_session_factory() as db:
        for slug in ("app-a", "app-b", "app-c"):
            row = db.scalars(select(App).where(App.app_id == slug)).one()
            row.created_at = same_ts
        db.commit()

    # Traverse all active apps with limit=2 across pages without gaps or duplicates.
    seen_ids: list[str] = []
    cursor: str | None = None
    while True:
        params = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = client.get("/api/v1/apps", params=params)
        assert page.status_code == 200
        body = page.json()
        assert body["pagination"]["limit"] == 2
        seen_ids.extend(item["app_id"] for item in body["items"])
        cursor = body["pagination"]["next_cursor"]
        if not body["pagination"]["has_more"]:
            assert cursor is None
            break

    assert len(seen_ids) == 5
    assert set(seen_ids) == {"app-a", "app-b", "app-c", "app-d", "app-e"}
    assert "app-gone" not in seen_ids

    # Default limit=50 and max limit=200 work; invalid limits and cursors -> 400.
    r_default = client.get("/api/v1/apps")
    assert r_default.status_code == 200
    assert r_default.json()["pagination"]["limit"] == 50
    assert r_default.json()["pagination"]["has_more"] is False

    assert client.get("/api/v1/apps", params={"limit": 200}).status_code == 200
    for bad_limit in (0, -1, 201, "abc"):
        r_bad_lim = client.get("/api/v1/apps", params={"limit": bad_limit})
        assert r_bad_lim.status_code == 400
        assert r_bad_lim.json()["code"] == ErrorCode.INVALID_REQUEST.value

    r_bad_cur = client.get("/api/v1/apps", params={"cursor": "tampered!!"})
    assert r_bad_cur.status_code == 400
    assert r_bad_cur.json()["code"] == ErrorCode.INVALID_CURSOR.value

    # Detail retrieval active vs missing/unregistered.
    r_detail = client.get("/api/v1/apps/app-a")
    assert r_detail.status_code == 200
    assert r_detail.json()["app_id"] == "app-a"
    assert "manifest_yaml" not in r_detail.json()

    assert client.get("/api/v1/apps/does-not-exist").status_code == 404
    assert client.get("/api/v1/apps/app-gone").status_code == 404


def test_patch_metadata_updates_allowed_fields_only_and_is_atomic(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client
    orig_manifest = _git_manifest("akira", name="Akira", description="Original desc", subdomain="akira")
    assert (
        client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf),
            json={"manifest_yaml": orig_manifest, "compose_yaml": NAMED_VOLUME_COMPOSE},
        ).status_code
        == 201
    )

    # Valid update of name and description.
    r_patch = client.patch(
        "/api/v1/apps/akira",
        headers=_csrf_headers(csrf, "req-patch-1"),
        json={"name": "Akira Hub App", "description": "Updated desc"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["name"] == "Akira Hub App"
    assert r_patch.json()["description"] == "Updated desc"

    # Explicit null description clears description; manifest_yaml remains immutable snapshot.
    r_clear = client.patch(
        "/api/v1/apps/akira",
        headers=_csrf_headers(csrf, "req-patch-2"),
        json={"description": None},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["description"] is None

    with apps_session_factory() as db:
        row = db.scalars(select(App).where(App.app_id == "akira")).one()
        assert row.manifest_yaml == orig_manifest
        assert row.compose_yaml == NAMED_VOLUME_COMPOSE
        audits = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "app.update")
        ).all()
        assert len(audits) == 2

    # Reject empty body, null name, unknown fields, and immutable fields.
    for bad_payload in (
        {},
        {"name": None},
        {"name": "   "},
        {"unknown_field": "x"},
        {"app_id": "other"},
        {"manifest_yaml": orig_manifest},
        {"compose_yaml": NAMED_VOLUME_COMPOSE},
        {"routing_enabled": True},
        {"desired_state": "running"},
        {"subdomain": "other"},
    ):
        r_bad = client.patch(
            "/api/v1/apps/akira",
            headers=_csrf_headers(csrf),
            json=bad_payload,
        )
        assert r_bad.status_code == 422

    # Missing app -> 404 RESOURCE_NOT_FOUND
    r_missing = client.patch(
        "/api/v1/apps/missing-app",
        headers=_csrf_headers(csrf),
        json={"name": "Nope"},
    )
    assert r_missing.status_code == 404
    assert r_missing.json()["code"] == ErrorCode.RESOURCE_NOT_FOUND.value


def test_unregister_non_destructive_state_guard_reregister_and_audit_atomicity(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client
    assert (
        client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf),
            json={"manifest_yaml": _git_manifest("akira", subdomain="akira"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        ).status_code
        == 201
    )

    # Active runtime state (e.g., running_healthy) must fail unregister with 409 STATE_OR_LOCK_CONFLICT.
    with apps_session_factory() as db:
        row = db.scalars(select(App).where(App.app_id == "akira")).one()
        row.actual_state = AppActualState.RUNNING_HEALTHY.value
        db.commit()

    r_conflict = client.delete("/api/v1/apps/akira", headers=_csrf_headers(csrf))
    assert r_conflict.status_code == 409
    assert r_conflict.json()["code"] == ErrorCode.STATE_OR_LOCK_CONFLICT.value

    # Atomic rollback test: if audit staging/commit fails during unregister in stopped state, app remains active.
    with apps_session_factory() as db:
        row = db.scalars(select(App).where(App.app_id == "akira")).one()
        row.actual_state = AppActualState.STOPPED.value
        db.commit()

    client_raise = TestClient(client.app, base_url="https://testserver", raise_server_exceptions=False)
    for k, v in client.cookies.items():
        client_raise.cookies.set(k, v)
    with patch("hub.apps.service.record_event", side_effect=AuditPersistenceError("audit failed")):
        r_err = client_raise.delete("/api/v1/apps/akira", headers=_csrf_headers(csrf))
    assert r_err.status_code == 500
    assert "audit failed" not in r_err.text
    assert client.get("/api/v1/apps/akira").status_code == 200

    # Successful unregister returns 204 No Content and hides app while preserving historical row.
    r_del = client.delete("/api/v1/apps/akira", headers=_csrf_headers(csrf, "req-del-1"))
    assert r_del.status_code == 204
    assert r_del.content == b""

    assert client.get("/api/v1/apps/akira").status_code == 404
    assert client.delete("/api/v1/apps/akira", headers=_csrf_headers(csrf)).status_code == 404

    with apps_session_factory() as db:
        hist = db.scalars(select(App).where(App.app_id == "akira")).one()
        first_pk = hist.id
        assert hist.unregistered_at is not None
        assert hist.desired_state == AppDesiredState.UNREGISTERED.value
        assert hist.actual_state == AppActualState.UNREGISTERED.value
        assert hist.routing_enabled is False

    # Re-registering same app_id/subdomain succeeds with a new surrogate UUID row.
    r_re = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": _git_manifest("akira", subdomain="akira"), "compose_yaml": NAMED_VOLUME_COMPOSE},
    )
    assert r_re.status_code == 201
    with apps_session_factory() as db:
        rows = db.scalars(select(App).where(App.app_id == "akira")).all()
        assert len(rows) == 2
        active = [r for r in rows if r.unregistered_at is None]
        assert len(active) == 1
        assert active[0].id != first_pk


def test_apps_endpoints_require_auth_csrf_and_admin_role(
    apps_settings: Settings,
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    with apps_session_factory() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    app = create_app(apps_settings, session_factory=apps_session_factory)
    anon = TestClient(app, base_url="https://testserver")

    # Unauthenticated access rejected on all endpoints.
    for method, url in (
        ("GET", "/api/v1/apps"),
        ("POST", "/api/v1/apps"),
        ("GET", "/api/v1/apps/akira"),
        ("PATCH", "/api/v1/apps/akira"),
        ("DELETE", "/api/v1/apps/akira"),
    ):
        resp = anon.request(method, url)
        assert resp.status_code == 401
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert resp.json()["code"] == ErrorCode.AUTH_REQUIRED.value

    # Authenticate, then verify missing/invalid CSRF fails with 403 CSRF_VALIDATION_FAILED.
    login_resp = anon.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "AdminPassword!2026"},
    )
    assert login_resp.status_code == 200

    for method, url, payload in (
        ("POST", "/api/v1/apps", {"manifest_yaml": _git_manifest(), "compose_yaml": NAMED_VOLUME_COMPOSE}),
        ("PATCH", "/api/v1/apps/akira", {"name": "New"}),
        ("DELETE", "/api/v1/apps/akira", None),
    ):
        no_csrf = anon.request(method, url, json=payload)
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == ErrorCode.CSRF_VALIDATION_FAILED.value

        bad_csrf = anon.request(method, url, json=payload, headers={"X-CSRF-Token": "wrong-token"})
        assert bad_csrf.status_code == 403
        assert bad_csrf.json()["code"] == ErrorCode.CSRF_VALIDATION_FAILED.value

    # Non-active admin session rejected.
    with apps_session_factory() as db:
        admin = db.scalars(select(User).where(User.username == "admin")).one()
        admin.is_active = False
        db.commit()

    deactivated = anon.get("/api/v1/apps")
    assert deactivated.status_code == 401
    assert deactivated.json()["code"] == ErrorCode.AUTH_REQUIRED.value


def test_integrity_error_classification_for_app_id_subdomain_and_unrelated_constraints(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client

    # 1. Active app_id uniqueness race via real SQLite partial unique index uq_apps_active_app_id
    #    (distinct subdomains ensure only uq_apps_active_app_id triggers).
    orig_add = OrmSession.add
    id_race_injected = False

    def _id_race_add(session_self: OrmSession, instance: object, *args: object, **kwargs: object) -> None:
        nonlocal id_race_injected
        if not id_race_injected and isinstance(instance, App) and instance.app_id == "raced-id-app":
            id_race_injected = True
            with apps_session_factory() as other_db:
                now = datetime.now(timezone.utc)
                orig_add(
                    other_db,
                    App(
                        app_id="raced-id-app",
                        name="Competing App ID",
                        description=None,
                        source_type="git",
                        source_url="https://github.com/example/raced-id-app.git",
                        source_ref="main",
                        manifest_version="1.0",
                        manifest_yaml="schema_version: '1.0'",
                        compose_yaml="services: {}",
                        subdomain="other-free-sub",
                        routing_enabled=False,
                        desired_state=AppDesiredState.REGISTERED.value,
                        actual_state=AppActualState.REGISTERED.value,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                other_db.commit()
        orig_add(session_self, instance, *args, **kwargs)

    with patch.object(OrmSession, "add", autospec=True, side_effect=_id_race_add):
        r_id_race = client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf, "req-id-race"),
            json={"manifest_yaml": _git_manifest("raced-id-app", subdomain="raced-id-sub"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        )
    assert r_id_race.status_code == 409
    assert r_id_race.json()["code"] == ErrorCode.DUPLICATE_APP_ID.value

    # 2. Active subdomain uniqueness race via real SQLite partial unique index uq_apps_active_subdomain.
    assert (
        client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf),
            json={"manifest_yaml": _git_manifest("first-app", subdomain="taken-sub"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        ).status_code
        == 201
    )

    sub_race_injected = False

    def _sub_race_add(session_self: OrmSession, instance: object, *args: object, **kwargs: object) -> None:
        nonlocal sub_race_injected
        if not sub_race_injected and isinstance(instance, App) and instance.app_id == "second-app":
            sub_race_injected = True
            with apps_session_factory() as other_db:
                now = datetime.now(timezone.utc)
                orig_add(
                    other_db,
                    App(
                        app_id="third-app",
                        name="Competing Subdomain App",
                        description=None,
                        source_type="git",
                        source_url="https://github.com/example/third-app.git",
                        source_ref="main",
                        manifest_version="1.0",
                        manifest_yaml="schema_version: '1.0'",
                        compose_yaml="services: {}",
                        subdomain="race-sub",
                        routing_enabled=False,
                        desired_state=AppDesiredState.REGISTERED.value,
                        actual_state=AppActualState.REGISTERED.value,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                other_db.commit()
        orig_add(session_self, instance, *args, **kwargs)

    with patch.object(OrmSession, "add", autospec=True, side_effect=_sub_race_add):
        r_sub_race = client.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf, "req-sub-race"),
            json={"manifest_yaml": _git_manifest("second-app", subdomain="race-sub"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        )
    assert r_sub_race.status_code == 409
    assert r_sub_race.json()["code"] == ErrorCode.DUPLICATE_APP_ID.value

    # 3. Unrelated IntegrityError (e.g. CHECK constraint failure) must NOT return 409 DUPLICATE_APP_ID.
    client_raise = TestClient(client.app, base_url="https://testserver", raise_server_exceptions=False)
    for k, v in client.cookies.items():
        client_raise.cookies.set(k, v)

    with patch(
        "hub.apps.service.record_event",
        side_effect=IntegrityError("INSERT", {}, Exception("CHECK constraint failed: ck_apps_routing_disabled_m1")),
    ):
        r_unrelated = client_raise.post(
            "/api/v1/apps",
            headers=_csrf_headers(csrf, "req-check-fail"),
            json={"manifest_yaml": _git_manifest("fourth-app", subdomain="fourth-sub"), "compose_yaml": NAMED_VOLUME_COMPOSE},
        )
    assert r_unrelated.status_code == 500
    assert r_unrelated.json()["code"] == ErrorCode.INTERNAL_ERROR.value
    assert "CHECK constraint" not in r_unrelated.text
    assert "ck_apps_routing_disabled_m1" not in r_unrelated.text

    with apps_session_factory() as db:
        assert db.scalars(select(App).where(App.app_id == "fourth-app")).first() is None
        id_fail_ev = db.scalars(select(AuditEvent).where(AuditEvent.request_id == "req-id-race")).one()
        assert '"duplicate_app_id"' in id_fail_ev.details_json
        sub_fail_ev = db.scalars(select(AuditEvent).where(AuditEvent.request_id == "req-sub-race")).one()
        assert '"duplicate_subdomain"' in sub_fail_ev.details_json
        fail_ev = db.scalars(
            select(AuditEvent).where(
                AuditEvent.request_id == "req-check-fail",
                AuditEvent.action == "app.register",
                AuditEvent.outcome == AuditOutcome.FAILURE.value,
            )
        ).one()
        assert fail_ev.target_id == "fourth-app"


def test_unexpected_mutation_failures_rollback_before_audit_and_preserve_exceptions(
    apps_settings: Settings,
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    with apps_session_factory() as db:
        admin = bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    # Seed one registered app for update and unregister unexpected-failure checks.
    with apps_session_factory() as db:
        register_app(
            db,
            manifest_yaml=_git_manifest("akira", subdomain="akira"),
            compose_yaml=NAMED_VOLUME_COMPOSE,
            settings=apps_settings,
            actor_user=admin,
            request_id="req-seed",
            source_ip="127.0.0.1",
            audit_session_factory=apps_session_factory,
        )

    from hub.audit import service as audit_service_mod

    # Verify rollback strictly precedes record_failure_event for register, update, and unregister.
    for action_name, op in (
        (
            "app.register",
            lambda session: register_app(
                session,
                manifest_yaml=_git_manifest("newapp", subdomain="newsub"),
                compose_yaml=NAMED_VOLUME_COMPOSE,
                settings=apps_settings,
                actor_user=admin,
                request_id="req-unexp-reg",
                source_ip="127.0.0.1",
                audit_session_factory=apps_session_factory,
            ),
        ),
        (
            "app.update",
            lambda session: update_app_metadata(
                session,
                app_id="akira",
                payload=AppUpdateRequest(name="Should Roll Back"),
                actor_user=admin,
                request_id="req-unexp-upd",
                source_ip="127.0.0.1",
                audit_session_factory=apps_session_factory,
            ),
        ),
        (
            "app.unregister",
            lambda session: unregister_app(
                session,
                app_id="akira",
                actor_user=admin,
                request_id="req-unexp-del",
                source_ip="127.0.0.1",
                audit_session_factory=apps_session_factory,
            ),
        ),
    ):
        call_order: list[str] = []
        with apps_session_factory() as db:
            orig_rollback = db.rollback
            orig_record_failure = audit_service_mod.record_failure_event

            def _tracked_rollback() -> None:
                call_order.append("rollback")
                orig_rollback()

            def _tracked_failure_audit(*args: object, **kwargs: object) -> AuditEvent:
                call_order.append("record_failure_event")
                return orig_record_failure(*args, **kwargs)  # type: ignore[arg-type]

            with (
                patch.object(db, "rollback", side_effect=_tracked_rollback),
                patch("hub.apps.service.record_failure_event", side_effect=_tracked_failure_audit),
                patch("hub.apps.service.record_event", side_effect=OperationalError("SELECT 1", {}, Exception("disk io error"))),
            ):
                with pytest.raises(OperationalError) as exc_info:
                    op(db)
            assert "disk io error" in str(exc_info.value)
            assert call_order[:2] == ["rollback", "record_failure_event"], f"{action_name}: {call_order}"
            # Bare re-raise preserves the original traceback frames through the mock call site.
            tb_names = [frame.name for frame in exc_info.traceback]
            assert "_record_unexpected_mutation_failure" not in tb_names

    # Verify DB state remained clean and 3 unexpected_failure audit events were persisted.
    with apps_session_factory() as db:
        assert db.scalars(select(App).where(App.app_id == "newapp")).first() is None
        akira = db.scalars(select(App).where(App.app_id == "akira")).one()
        assert akira.name == "Akira"
        assert akira.unregistered_at is None
        unexp_events = db.scalars(
            select(AuditEvent).where(AuditEvent.request_id.in_(["req-unexp-reg", "req-unexp-upd", "req-unexp-del"]))
        ).all()
        assert len(unexp_events) == 3

    # AuditCleanupError: preserves primary error and does not retry record_failure_event.
    with apps_session_factory() as db:
        with (
            patch("hub.apps.service.record_event", side_effect=RuntimeError("boom-primary")),
            patch(
                "hub.apps.service.record_failure_event",
                side_effect=AuditCleanupError("committed but close failed", event=object()),  # type: ignore[arg-type]
            ) as mock_fail_audit,
        ):
            with pytest.raises(RuntimeError, match="boom-primary"):
                update_app_metadata(
                    db,
                    app_id="akira",
                    payload=AppUpdateRequest(name="No Retry"),
                    actor_user=admin,
                    request_id="req-cleanup-err",
                    source_ip="127.0.0.1",
                    audit_session_factory=apps_session_factory,
                )
        assert mock_fail_audit.call_count == 1

    # AuditPersistenceError: never silently suppressed.
    with apps_session_factory() as db:
        with (
            patch("hub.apps.service.record_event", side_effect=RuntimeError("boom-primary")),
            patch(
                "hub.apps.service.record_failure_event",
                side_effect=AuditPersistenceError("audit db unreachable"),
            ),
        ):
            with pytest.raises(AuditPersistenceError, match="audit db unreachable"):
                unregister_app(
                    db,
                    app_id="akira",
                    actor_user=admin,
                    request_id="req-persist-err",
                    source_ip="127.0.0.1",
                    audit_session_factory=apps_session_factory,
                )


def test_request_schema_validation_errors_are_rejected_without_db_or_audit_writes(
    admin_client: tuple[TestClient, str],
    apps_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf = admin_client
    with apps_session_factory() as db:
        before_audits = len(db.scalars(select(AuditEvent)).all())

    r_post_bad = client.post(
        "/api/v1/apps",
        headers=_csrf_headers(csrf),
        json={"manifest_yaml": _git_manifest("akira")},
    )
    assert r_post_bad.status_code == 422
    assert r_post_bad.json()["code"] == ErrorCode.INVALID_REQUEST.value

    r_patch_bad = client.patch(
        "/api/v1/apps/akira",
        headers=_csrf_headers(csrf),
        json={"unexpected": "value"},
    )
    assert r_patch_bad.status_code == 422
    assert r_patch_bad.json()["code"] == ErrorCode.INVALID_REQUEST.value

    with apps_session_factory() as db:
        assert db.scalars(select(App)).all() == []
        assert len(db.scalars(select(AuditEvent)).all()) == before_audits
