"""Tests for CLI-only single-admin bootstrap and password rotation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import logging
import subprocess
import sys

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from hub.audit.exceptions import AuditPersistenceError
from hub.auth import verify_password
from hub.cli.main import build_parser, main as cli_main
from hub.config.settings import Settings
from hub.db import OrmSession
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome, Session, User


def _prompt_sequence(values: list[str]):
    it = iter(values)
    return lambda _prompt: next(it)


def test_cli_bootstrap_success_argon2id_and_cli_audit_metadata(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    pw = "SuperSecurePassword!2026"
    stdout = io.StringIO()
    stderr = io.StringIO()

    code = cli_main(
        ["admin", "bootstrap", "--username", "admin"],
        settings=prod_settings,
        prompt_fn=_prompt_sequence([pw, pw]),
        stdout=stdout,
        stderr=stderr,
    )
    assert code == 0
    assert stderr.getvalue() == ""
    assert "Bootstrapped admin user 'admin'." in stdout.getvalue()
    assert pw not in stdout.getvalue()
    assert pw not in caplog.text

    with auth_session_factory() as db:
        users = db.scalars(select(User)).all()
        assert len(users) == 1
        user = users[0]
        assert user.username == "admin"
        assert user.role == "admin"
        assert user.is_active is True
        assert user.password_hash.startswith("$argon2id$")
        assert user.password_hash != pw
        assert verify_password(pw, user.password_hash) is True

        events = db.scalars(select(AuditEvent)).all()
        assert len(events) == 1
        ev = events[0]
        assert ev.action == "auth.admin.bootstrapped"
        assert ev.actor_type == AuditActorType.CLI.value
        assert ev.actor_id == "local-cli"
        assert ev.target_type == "user"
        assert ev.target_id == user.id
        assert ev.outcome == AuditOutcome.SUCCESS.value
        assert ev.source_ip is None
        assert ev.request_id is None
        assert pw not in ev.details_json
        assert json.loads(ev.details_json) == {"role": "admin", "username": "admin"}


def test_cli_bootstrap_refuses_when_admin_exists_and_directs_to_rotate(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
) -> None:
    pw1 = "FirstAdminPassword#123"
    pw2 = "SecondAdminPassword#456"
    assert (
        cli_main(
            ["admin", "bootstrap", "--username", "admin"],
            settings=prod_settings,
            prompt_fn=_prompt_sequence([pw1, pw1]),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )

    err = io.StringIO()
    code = cli_main(
        ["admin", "bootstrap", "--username", "admin2"],
        settings=prod_settings,
        prompt_fn=_prompt_sequence([pw2, pw2]),
        stdout=io.StringIO(),
        stderr=err,
    )
    assert code != 0
    assert "rotate-password" in err.getvalue()
    assert pw2 not in err.getvalue()

    with auth_session_factory() as db:
        users = db.scalars(select(User)).all()
        assert len(users) == 1
        assert users[0].username == "admin"
        assert verify_password(pw1, users[0].password_hash) is True


def test_cli_bootstrap_rejects_mismatch_short_password_and_password_flag(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
) -> None:
    # Mismatched password confirmation
    err_mismatch = io.StringIO()
    assert (
        cli_main(
            ["admin", "bootstrap", "--username", "admin"],
            settings=prod_settings,
            prompt_fn=_prompt_sequence(["ValidPass12345", "DifferentPass123"]),
            stdout=io.StringIO(),
            stderr=err_mismatch,
        )
        != 0
    )
    assert "does not match" in err_mismatch.getvalue()

    # Short password rejected without leaking value
    short_pw = "too-short"
    err_short = io.StringIO()
    assert (
        cli_main(
            ["admin", "bootstrap", "--username", "admin"],
            settings=prod_settings,
            prompt_fn=_prompt_sequence([short_pw, short_pw]),
            stdout=io.StringIO(),
            stderr=err_short,
        )
        != 0
    )
    assert "at least 12" in err_short.getvalue()
    assert short_pw not in err_short.getvalue()

    with auth_session_factory() as db:
        assert db.scalars(select(User)).all() == []

    # Plaintext --password CLI flag is forbidden by parser and subprocess invocation
    parser = build_parser()
    with pytest.raises(SystemExit) as exc_sys:
        parser.parse_args(["admin", "bootstrap", "--username", "admin", "--password", "secret123456"])
    assert exc_sys.value.code != 0

    proc = subprocess.run(
        [sys.executable, "-m", "hub.cli", "admin", "bootstrap", "--username", "admin", "--password", "secret123456"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0


def test_cli_rotate_password_updates_hash_revokes_all_sessions_and_audits_atomically(
    prod_settings: Settings,
    auth_session_factory: sessionmaker[OrmSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_pw = "OriginalAdminPass!2026"
    new_pw = "RotatedAdminPass!2026"

    assert (
        cli_main(
            ["admin", "bootstrap", "--username", "admin"],
            settings=prod_settings,
            prompt_fn=_prompt_sequence([old_pw, old_pw]),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )

    # Seed two active sessions and one already-revoked session
    now = datetime.now(timezone.utc)
    with auth_session_factory() as db:
        user = db.scalars(select(User)).one()
        orig_updated_at = user.updated_at
        s1 = Session(
            user_id=user.id,
            token_hash="1" * 64,
            csrf_token_hash="a" * 64,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(hours=12),
        )
        s2 = Session(
            user_id=user.id,
            token_hash="2" * 64,
            csrf_token_hash="b" * 64,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(hours=12),
        )
        s_old_revoked = Session(
            user_id=user.id,
            token_hash="3" * 64,
            csrf_token_hash="c" * 64,
            created_at=now - timedelta(hours=2),
            last_seen_at=now - timedelta(hours=2),
            expires_at=now + timedelta(hours=10),
            revoked_at=now - timedelta(hours=1),
        )
        db.add_all([s1, s2, s_old_revoked])
        db.commit()
        user_id = user.id

    # Unknown admin fails cleanly
    err_unknown = io.StringIO()
    assert (
        cli_main(
            ["admin", "rotate-password", "--username", "nobody"],
            settings=prod_settings,
            prompt_fn=_prompt_sequence([new_pw, new_pw]),
            stdout=io.StringIO(),
            stderr=err_unknown,
        )
        != 0
    )
    assert "not found" in err_unknown.getvalue().lower()

    # If audit recording fails mid-transaction, password update & session revocation roll back
    with monkeypatch.context() as mp:
        mp.setattr(
            "hub.auth.service.record_event",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AuditPersistenceError("audit failed")),
        )
        err_atomic = io.StringIO()
        assert (
            cli_main(
                ["admin", "rotate-password", "--username", "admin"],
                settings=prod_settings,
                prompt_fn=_prompt_sequence([new_pw, new_pw]),
                stdout=io.StringIO(),
                stderr=err_atomic,
            )
            != 0
        )
    with auth_session_factory() as db:
        user_after_fail = db.get(User, user_id)
        assert user_after_fail is not None
        assert verify_password(old_pw, user_after_fail.password_hash) is True
        active_after_fail = db.scalars(
            select(Session).where(Session.user_id == user_id, Session.revoked_at.is_(None))
        ).all()
        assert len(active_after_fail) == 2

    # Valid rotation succeeds atomically
    out = io.StringIO()
    err = io.StringIO()
    code = cli_main(
        ["admin", "rotate-password", "--username", "admin"],
        settings=prod_settings,
        prompt_fn=_prompt_sequence([new_pw, new_pw]),
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert err.getvalue() == ""
    assert "revoked 2 session(s)" in out.getvalue()
    assert new_pw not in out.getvalue()

    with auth_session_factory() as db:
        user = db.get(User, user_id)
        assert user is not None
        assert verify_password(new_pw, user.password_hash) is True
        assert verify_password(old_pw, user.password_hash) is False
        assert user.updated_at >= orig_updated_at

        sessions = db.scalars(select(Session).where(Session.user_id == user_id)).all()
        assert all(s.revoked_at is not None for s in sessions)

        events = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "auth.admin.password_rotated")
        ).all()
        assert len(events) == 1
        ev = events[0]
        assert ev.actor_type == AuditActorType.CLI.value
        assert ev.actor_id == "local-cli"
        assert ev.source_ip is None
        assert ev.request_id is None
        assert new_pw not in ev.details_json
        assert json.loads(ev.details_json) == {"revoked_sessions": 2, "username": "admin"}
