"""Unit tests for M3 hash-only deterministic CSRF derivation and /auth/me recovery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.auth.tokens import derive_csrf_token, generate_opaque_token, hash_token
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models import Session, User

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _setup_app(tmp_path: Path):
    db_file = tmp_path / "csrf.db"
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
    )
    app = create_app(settings, session_factory=sf)
    return app, sf, settings, engine


def test_derive_csrf_token_is_deterministic_and_session_scoped() -> None:
    t1 = derive_csrf_token("raw-session-a", "sess-1")
    t1_again = derive_csrf_token("raw-session-a", "sess-1")
    t_diff_id = derive_csrf_token("raw-session-a", "sess-2")
    t_diff_tok = derive_csrf_token("raw-session-b", "sess-1")

    assert t1 == t1_again
    assert t1 != t_diff_id
    assert t1 != t_diff_tok
    assert "=" not in t1


def test_login_and_me_recover_identical_csrf_without_rotation(tmp_path: Path) -> None:
    app, sf, settings, engine = _setup_app(tmp_path)
    try:
        with TestClient(app) as client:
            login_res = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            assert login_res.status_code == 200
            login_csrf = login_res.json()["csrf_token"]
            raw_cookie = client.cookies.get(settings.cookie_name)
            assert raw_cookie is not None

            with sf() as db:
                sess = db.scalars(select(Session)).one()
                assert sess.csrf_token_hash == hash_token(derive_csrf_token(raw_cookie, sess.id))
                assert sess.csrf_token_hash == hash_token(login_csrf)

            me1 = client.get("/api/v1/auth/me")
            me2 = client.get("/api/v1/auth/me")
            assert me1.status_code == 200
            assert me2.status_code == 200
            assert me1.headers.get("Cache-Control") == "no-store"
            assert me2.headers.get("Cache-Control") == "no-store"
            assert me1.json()["csrf_token"] == login_csrf
            assert me2.json()["csrf_token"] == login_csrf
            assert me1.json()["session"]["id"] == me2.json()["session"]["id"]

            # Recovered CSRF token works for state-changing requests; wrong token fails 403
            bad_logout = client.post(
                "/api/v1/auth/logout",
                headers={"X-CSRF-Token": "wrong-token"},
            )
            assert bad_logout.status_code == 403
            assert bad_logout.json()["code"] == "CSRF_VALIDATION_FAILED"

            good_logout = client.post(
                "/api/v1/auth/logout",
                headers={"X-CSRF-Token": me2.json()["csrf_token"]},
            )
            assert good_logout.status_code == 200
    finally:
        reset_session_factory()
        engine.dispose()


def test_me_fails_closed_for_pre_m3_random_csrf_session(tmp_path: Path) -> None:
    app, sf, settings, engine = _setup_app(tmp_path)
    try:
        raw_session = generate_opaque_token()
        legacy_random_csrf = generate_opaque_token()
        now = datetime.now(timezone.utc)
        with sf() as db:
            user = db.scalars(select(User)).one()
            db.add(
                Session(
                    user_id=user.id,
                    token_hash=hash_token(raw_session),
                    csrf_token_hash=hash_token(legacy_random_csrf),
                    created_at=now,
                    last_seen_at=now,
                    expires_at=now + timedelta(hours=1),
                )
            )
            db.commit()

        with TestClient(app) as client:
            client.cookies.set(settings.cookie_name, raw_session)
            resp = client.get("/api/v1/auth/me")
            assert resp.status_code == 401
            assert resp.json()["code"] == "AUTH_REQUIRED"
    finally:
        reset_session_factory()
        engine.dispose()
