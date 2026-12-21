"""Tests for login, logout, /me, sessions, CSRF, cookies, access control, and audit atomicity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
import json
import logging
from unittest.mock import patch

from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from hub.api.errors import PROBLEM_MEDIA_TYPE, ErrorCode
from hub.app import create_app
from hub.audit.exceptions import AuditCleanupError, AuditPersistenceError
from hub.auth import hash_token
from hub.auth.service import bootstrap_admin
from hub.cli.main import main as cli_main
from hub.config.settings import Settings
from hub.db import OrmSession
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome, Session, User


def _seed_admin(
    session_factory: sessionmaker[OrmSession],
    *,
    username: str = "admin",
    password: str = "AdminPassword!2026",
    is_active: bool = True,
) -> User:
    with session_factory() as db:
        user = bootstrap_admin(db, username=username, password=password)
        user.is_active = is_active
        db.commit()
        return user


def _parse_set_cookie(response_headers, cookie_name: str):
    raw_cookies = response_headers.get_list("set-cookie")
    for raw in raw_cookies:
        parsed = SimpleCookie()
        parsed.load(raw)
        if cookie_name in parsed:
            return raw, parsed[cookie_name]
    raise AssertionError(f"Set-Cookie for {cookie_name!r} not found in {raw_cookies}")


def test_login_success_unknown_wrong_password_and_inactive_behavior(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    password = "CorrectPassword!2026"
    admin = _seed_admin(auth_session_factory, username="admin", password=password)

    app = create_app(prod_settings, session_factory=auth_session_factory)
    client = TestClient(app, base_url="https://testserver")

    # 1. Unknown username -> generic 401 AUTH_INVALID_CREDENTIALS
    r_unknown = client.post(
        "/api/v1/auth/login",
        json={"username": "nonexistent", "password": password},
    )
    # 2. Wrong password -> identical generic 401 AUTH_INVALID_CREDENTIALS
    r_wrong = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "WrongPassword!2026"},
    )
    for resp in (r_unknown, r_wrong):
        assert resp.status_code == 401
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        body = resp.json()
        assert body["code"] == ErrorCode.AUTH_INVALID_CREDENTIALS.value
        assert body["detail"] == "Invalid username or password."
        assert prod_settings.cookie_name not in resp.cookies

    assert r_unknown.json()["detail"] == r_wrong.json()["detail"]
    assert r_unknown.json()["code"] == r_wrong.json()["code"]

    # Failed logins created zero sessions and persisted anonymous failure audit events cleanly
    with auth_session_factory() as db:
        assert db.scalars(select(Session)).all() == []
        fail_events = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "auth.login.failed")
        ).all()
        assert len(fail_events) == 2
        for ev in fail_events:
            assert ev.actor_type == AuditActorType.ANONYMOUS.value
            assert ev.actor_id is None
            assert ev.target_type == "user"
            assert ev.target_id == "authentication"
            assert ev.outcome == AuditOutcome.FAILURE.value
            assert "nonexistent" not in ev.details_json
            assert password not in ev.details_json
            assert "WrongPassword" not in ev.details_json

    # 3. Successful login issues opaque session cookie (HttpOnly, SameSite=Lax, Secure) + one-time CSRF token
    r_ok = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": password},
        headers={"X-Forwarded-For": "203.0.113.99", "User-Agent": "pytest-agent/1.0"},
    )
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    csrf_token = body_ok["csrf_token"]
    assert isinstance(csrf_token, str) and len(csrf_token) >= 32
    assert body_ok["user"]["username"] == "admin"
    assert "password" not in json.dumps(body_ok)
    assert "password_hash" not in json.dumps(body_ok)
    assert "token_hash" not in json.dumps(body_ok)

    raw_cookie_hdr, morsel = _parse_set_cookie(r_ok.headers, prod_settings.cookie_name)
    raw_session_token = morsel.value
    assert raw_session_token != csrf_token
    assert raw_session_token not in r_ok.text
    assert bool(morsel["httponly"]) is True
    assert str(morsel["samesite"]).lower() == "lax"
    assert "secure" in raw_cookie_hdr.lower()
    assert morsel["path"] == "/"

    with auth_session_factory() as db:
        sess = db.scalars(select(Session)).one()
        assert sess.user_id == admin.id
        assert sess.token_hash == hash_token(raw_session_token)
        assert sess.token_hash != raw_session_token
        assert sess.csrf_token_hash == hash_token(csrf_token)
        assert sess.csrf_token_hash != csrf_token
        # Never trusts X-Forwarded-For; records ASGI peer address
        assert sess.ip_address != "203.0.113.99"
        assert sess.expires_at == sess.created_at + timedelta(hours=12)

        login_events = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "auth.login.success")
        ).all()
        assert len(login_events) == 1
        assert login_events[0].actor_id == admin.id
        assert login_events[0].actor_type == AuditActorType.ADMIN.value
        assert login_events[0].source_ip != "203.0.113.99"

    # Tokens and passwords never appear in logs
    assert raw_session_token not in caplog.text
    assert csrf_token not in caplog.text
    assert password not in caplog.text

    # 4. Inactive account cannot log in and returns identical generic invalid-credentials response
    with auth_session_factory() as db:
        u = db.get(User, admin.id)
        assert u is not None
        u.is_active = False
        db.commit()

    r_inactive = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": password},
    )
    assert r_inactive.status_code == 401
    assert r_inactive.json()["code"] == ErrorCode.AUTH_INVALID_CREDENTIALS.value
    assert r_inactive.json()["detail"] == "Invalid username or password."


def test_session_validation_expirations_activity_and_invalidation(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
) -> None:
    password = "SessionTestPass!2026"
    admin = _seed_admin(auth_session_factory, password=password)
    app = create_app(prod_settings, session_factory=auth_session_factory)
    client = TestClient(app, base_url="https://testserver")

    # Missing cookie -> 401 AUTH_REQUIRED
    r_missing = client.get("/api/v1/auth/me")
    assert r_missing.status_code == 401
    assert r_missing.json()["code"] == ErrorCode.AUTH_REQUIRED.value

    # Invalid cookie -> 401 AUTH_REQUIRED
    client.cookies.set(prod_settings.cookie_name, "forged-token-value")
    r_invalid = client.get("/api/v1/auth/me")
    assert r_invalid.status_code == 401
    assert r_invalid.json()["code"] == ErrorCode.AUTH_REQUIRED.value
    client.cookies.clear()

    # Valid login + GET /api/v1/auth/me returns safe user + session metadata without CSRF
    login_resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert login_resp.status_code == 200
    csrf_token = login_resp.json()["csrf_token"]

    with auth_session_factory() as db:
        sess = db.scalars(select(Session)).one()
        sess_id = sess.id
        orig_expires_at = sess.expires_at
        # Backdate last_seen_at within idle timeout (10m ago) so /me moves it forward
        sess.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        db.commit()
        old_last_seen = sess.last_seen_at

    me_resp = client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    me_body = me_resp.json()
    assert me_body["user"]["username"] == "admin"
    assert me_body["session"]["id"] == sess_id
    assert "csrf_token" not in me_body
    assert "password_hash" not in json.dumps(me_body)
    assert "token_hash" not in json.dumps(me_body)

    # Activity updates last_seen_at without extending expires_at
    with auth_session_factory() as db:
        sess = db.get(Session, sess_id)
        assert sess is not None
        assert sess.last_seen_at > old_last_seen
        assert sess.expires_at == orig_expires_at

    # Idle expiration (30 minutes) enforced
    with auth_session_factory() as db:
        sess = db.get(Session, sess_id)
        assert sess is not None
        sess.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=31)
        db.commit()
    assert client.get("/api/v1/auth/me").status_code == 401

    # Reset last_seen_at recent, then enforce absolute expiration (12 hours)
    with auth_session_factory() as db:
        sess = db.get(Session, sess_id)
        assert sess is not None
        sess.last_seen_at = datetime.now(timezone.utc)
        sess.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert client.get("/api/v1/auth/me").status_code == 401

    # Restore expiration, then inactive user invalidates existing session
    with auth_session_factory() as db:
        sess = db.get(Session, sess_id)
        u = db.get(User, admin.id)
        assert sess is not None and u is not None
        sess.expires_at = datetime.now(timezone.utc) + timedelta(hours=10)
        u.is_active = False
        db.commit()
    assert client.get("/api/v1/auth/me").status_code == 401

    # Reactivate user, verify /me works, then revoked session is rejected
    with auth_session_factory() as db:
        u = db.get(User, admin.id)
        assert u is not None
        u.is_active = True
        db.commit()
    assert client.get("/api/v1/auth/me").status_code == 200

    logout_resp = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert logout_resp.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_csrf_protection_logout_and_protected_mutations(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    password = "CsrfTestPassword!2026"
    _seed_admin(auth_session_factory, password=password)

    app = create_app(prod_settings, session_factory=auth_session_factory)
    protected_test_router = APIRouter(prefix="/api/v1/test-protected")

    @protected_test_router.post("/mutate")
    def mutate_endpoint() -> dict[str, bool]:
        return {"ok": True}

    @protected_test_router.put("/mutate")
    def put_endpoint() -> dict[str, bool]:
        return {"ok": True}

    @protected_test_router.patch("/mutate")
    def patch_endpoint() -> dict[str, bool]:
        return {"ok": True}

    @protected_test_router.delete("/mutate")
    def delete_endpoint() -> dict[str, bool]:
        return {"ok": True}

    @protected_test_router.get("/read")
    @protected_test_router.head("/read")
    def read_endpoint() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(protected_test_router)
    client = TestClient(app, base_url="https://testserver")

    # Login itself is CSRF-exempt
    login_resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert login_resp.status_code == 200
    csrf_token = login_resp.json()["csrf_token"]

    # GET and HEAD do not require CSRF
    assert client.get("/api/v1/test-protected/read").status_code == 200
    assert client.head("/api/v1/test-protected/read").status_code == 200

    # Query/body CSRF parameters are NOT accepted; missing or wrong header -> 403 CSRF_VALIDATION_FAILED
    bad_csrf = "wrong-csrf-token-value"
    r_no_hdr = client.post(f"/api/v1/test-protected/mutate?csrf_token={csrf_token}")
    assert r_no_hdr.status_code == 403
    assert r_no_hdr.json()["code"] == ErrorCode.CSRF_VALIDATION_FAILED.value

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        r_bad = client.request(method, "/api/v1/test-protected/mutate", headers={"X-CSRF-Token": bad_csrf})
        assert r_bad.status_code == 403
        assert r_bad.json()["code"] == ErrorCode.CSRF_VALIDATION_FAILED.value
    assert bad_csrf not in caplog.text

    # Logout without CSRF fails with 403 and keeps session active
    r_logout_no_csrf = client.post("/api/v1/auth/logout")
    assert r_logout_no_csrf.status_code == 403
    assert r_logout_no_csrf.json()["code"] == ErrorCode.CSRF_VALIDATION_FAILED.value
    assert client.get("/api/v1/auth/me").status_code == 200

    # Valid CSRF uses constant-time comparison and allows POST/PUT/PATCH/DELETE
    with patch("hub.auth.tokens.hmac.compare_digest", return_value=True) as mock_cmp:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            ok_mut = client.request(method, "/api/v1/test-protected/mutate", headers={"X-CSRF-Token": csrf_token})
            assert ok_mut.status_code == 200
        assert mock_cmp.call_count == 4

    # Logout with valid CSRF revokes session atomically with auth.logout audit and clears cookie
    r_logout = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert r_logout.status_code == 200
    assert r_logout.json() == {"status": "logged_out"}
    raw_del_hdr, del_morsel = _parse_set_cookie(r_logout.headers, prod_settings.cookie_name)
    assert del_morsel.value == ""
    assert bool(del_morsel["httponly"]) is True
    assert str(del_morsel["samesite"]).lower() == "lax"
    assert "secure" in raw_del_hdr.lower()
    assert del_morsel["path"] == "/"

    with auth_session_factory() as db:
        sess = db.scalars(select(Session)).one()
        assert sess.revoked_at is not None
        logout_events = db.scalars(select(AuditEvent).where(AuditEvent.action == "auth.logout")).all()
        assert len(logout_events) == 1
        assert logout_events[0].target_id == sess.id


def test_default_deny_access_control_method_and_trailing_slash_variants(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
) -> None:
    password = "AccessControlPass!2026"
    _seed_admin(auth_session_factory, password=password)
    app = create_app(prod_settings, session_factory=auth_session_factory)

    @app.get("/api/v1/unwrapped-future-endpoint")
    def unwrapped_route(request: Request) -> dict[str, str]:
        return {"user": request.state.auth.user.username}

    client = TestClient(app, base_url="https://testserver")

    # Public health endpoint
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json() == {"status": "ok"}

    # Unauthenticated requests to any /api/v1/* route, method variant, or trailing slash return 401
    for method, path in (
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/auth/me/"),
        ("GET", "/api/v1/auth/login"),
        ("PUT", "/api/v1/auth/login"),
        ("DELETE", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/login/"),
        ("GET", "/api/v1/unwrapped-future-endpoint"),
        ("GET", "/api/v1/apps"),
        ("POST", "/api/v1/apps"),
    ):
        resp = client.request(method, path)
        assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"
        assert resp.json()["code"] == ErrorCode.AUTH_REQUIRED.value

    # Authenticated admin accesses protected endpoint
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": password}).status_code == 200
    r_protected = client.get("/api/v1/unwrapped-future-endpoint")
    assert r_protected.status_code == 200
    assert r_protected.json() == {"user": "admin"}


def test_development_insecure_cookie_and_production_cookie_policy(
    dev_insecure_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
) -> None:
    # Production refuses insecure cookie configuration
    with pytest.raises(ValueError, match="HUB_COOKIE_SECURE=false"):
        Settings.from_env({"HUB_ENV": "production", "HUB_COOKIE_SECURE": "false"})

    # Development allows explicit non-default HUB_COOKIE_SECURE=false
    password = "DevCookiePassword!2026"
    _seed_admin(auth_session_factory, password=password)
    app = create_app(dev_insecure_settings, session_factory=auth_session_factory)
    client = TestClient(app, base_url="http://localhost")

    r_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert r_login.status_code == 200
    raw_hdr, morsel = _parse_set_cookie(r_login.headers, dev_insecure_settings.cookie_name)
    assert bool(morsel["httponly"]) is True
    assert str(morsel["samesite"]).lower() == "lax"
    assert "secure" not in raw_hdr.lower()


def test_audit_atomicity_and_distinct_audit_error_handling_on_login_logout(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    password = "AuditAtomicityPass!2026"
    _seed_admin(auth_session_factory, password=password)
    app = create_app(prod_settings, session_factory=auth_session_factory)
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

    # 1. If record_event fails on login, session is NOT persisted (atomic rollback)
    with monkeypatch.context() as mp:
        mp.setattr(
            "hub.auth.service.record_event",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AuditPersistenceError("audit down")),
        )
        r_err = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
        assert r_err.status_code == 500
        assert r_err.json()["code"] == ErrorCode.INTERNAL_ERROR.value
    with auth_session_factory() as db:
        assert db.scalars(select(Session)).all() == []

    # 2. If record_failure_event raises AuditPersistenceError, login fails honestly with 500 (not 401)
    with monkeypatch.context() as mp:
        mp.setattr(
            "hub.auth.service.record_failure_event",
            lambda **_kwargs: (_ for _ in ()).throw(AuditPersistenceError("audit db unreachable")),
        )
        r_fail_audit = client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"})
        assert r_fail_audit.status_code == 500
        assert r_fail_audit.json()["code"] == ErrorCode.INTERNAL_ERROR.value

    # 3. If record_failure_event raises AuditCleanupError (event committed, close failed),
    # login still rejects with 401 AUTH_INVALID_CREDENTIALS cleanly
    def _raise_cleanup(**kwargs):
        raise AuditCleanupError(
            "Audit event committed, but failed to close audit session.",
            event=AuditEvent(
                actor_type=AuditActorType.ANONYMOUS.value,
                actor_id=None,
                action="auth.login.failed",
                target_type="user",
                target_id="authentication",
                outcome=AuditOutcome.FAILURE.value,
            ),
        )

    with monkeypatch.context() as mp:
        mp.setattr("hub.auth.service.record_failure_event", _raise_cleanup)
        r_cleanup = client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"})
        assert r_cleanup.status_code == 401
        assert r_cleanup.json()["code"] == ErrorCode.AUTH_INVALID_CREDENTIALS.value

    # 4. If record_event fails during logout, session revocation rolls back atomically
    r_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert r_login.status_code == 200
    csrf = r_login.json()["csrf_token"]
    with monkeypatch.context() as mp:
        mp.setattr(
            "hub.auth.service.record_event",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AuditPersistenceError("logout audit failed")),
        )
        r_logout_fail = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert r_logout_fail.status_code == 500
    with auth_session_factory() as db:
        sess = db.scalars(select(Session)).one()
        assert sess.revoked_at is None


def test_password_rotation_invalidates_active_http_sessions_and_lifespan_starts(
    prod_settings: Settings,
) -> None:
    import io

    old_pw = "InitialHttpPass!2026"
    new_pw = "RotatedHttpPass!2026"
    assert (
        cli_main(
            ["admin", "bootstrap", "--username", "admin"],
            settings=prod_settings,
            prompt_fn=lambda _p: old_pw,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )

    with TestClient(create_app(prod_settings), base_url="https://testserver") as client:
        assert client.get("/health").status_code == 200
        # RequestIDMiddleware wraps ApiV1AuthMiddleware cleanly
        r_unauth = client.get("/api/v1/auth/me", headers={"X-Request-ID": "req_t4_check"})
        assert r_unauth.status_code == 401
        assert r_unauth.headers["X-Request-ID"] == "req_t4_check"
        assert r_unauth.json()["request_id"] == "req_t4_check"

        # Log in two separate clients
        c1 = TestClient(client.app, base_url="https://testserver")
        c2 = TestClient(client.app, base_url="https://testserver")
        assert c1.post("/api/v1/auth/login", json={"username": "admin", "password": old_pw}).status_code == 200
        assert c2.post("/api/v1/auth/login", json={"username": "admin", "password": old_pw}).status_code == 200
        assert c1.get("/api/v1/auth/me").status_code == 200
        assert c2.get("/api/v1/auth/me").status_code == 200

        # Rotate password via CLI -> every active session immediately returns 401 AUTH_REQUIRED
        assert (
            cli_main(
                ["admin", "rotate-password", "--username", "admin"],
                settings=prod_settings,
                prompt_fn=lambda _p: new_pw,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            == 0
        )
        assert c1.get("/api/v1/auth/me").status_code == 401
        assert c2.get("/api/v1/auth/me").status_code == 401
        assert c1.post("/api/v1/auth/login", json={"username": "admin", "password": old_pw}).status_code == 401
        assert c1.post("/api/v1/auth/login", json={"username": "admin", "password": new_pw}).status_code == 200
