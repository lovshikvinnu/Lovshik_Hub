"""Tests for AuditWriter, transaction ownership, and DB/ORM immutability."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from unittest.mock import MagicMock, patch
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from hub.api.middleware import _request_id_ctx
from hub.audit import (
    REDACTED_VALUE,
    AuditCleanupError,
    AuditPersistenceError,
    AuditValidationError,
    AuditWriter,
    build_audit_event,
    record_event,
    record_failure_event,
)
from hub.db import AuditImmutabilityError, OrmSession, configure_session_factory
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome, User


def test_build_audit_event_supports_all_actor_types_outcomes_uuid_and_utc() -> None:
    # Anonymous actor (actor_id=None) + failure/denied outcomes
    for outcome in (AuditOutcome.SUCCESS, AuditOutcome.FAILURE, AuditOutcome.DENIED):
        ev = build_audit_event(
            actor_type=AuditActorType.ANONYMOUS,
            actor_id=None,
            action="auth.login",
            target_type="session",
            target_id="anonymous",
            outcome=outcome,
            request_id="req_abc123",
            source_ip="127.0.0.1",
            details={"password": "secret", "attempt": 1},
        )
        assert uuid.UUID(ev.id).version == 4
        assert ev.created_at.tzinfo is timezone.utc
        assert isinstance(ev.created_at, datetime)
        assert ev.actor_type == "anonymous"
        assert ev.actor_id is None
        assert ev.outcome == outcome.value
        assert ev.request_id == "req_abc123"
        assert ev.source_ip == "127.0.0.1"
        assert json.loads(ev.details_json) == {"attempt": 1, "password": REDACTED_VALUE}

    # Every non-anonymous actor type with non-null actor_id
    for actor_type in (a for a in AuditActorType if a is not AuditActorType.ANONYMOUS):
        ev = build_audit_event(
            actor_type=actor_type,
            actor_id=f"{actor_type.value}-1",
            action="system.check",
            target_type="app",
            target_id="akira",
            outcome=AuditOutcome.SUCCESS,
            request_id=None,
            source_ip=None,
        )
        assert ev.actor_type == actor_type.value
        assert ev.actor_id == f"{actor_type.value}-1"
        assert ev.request_id is None
        assert ev.source_ip is None


def test_build_audit_event_resolves_request_id_from_context_and_validates_inputs() -> None:
    token = _request_id_ctx.set("req_from_ctx")
    try:
        ev = build_audit_event(
            actor_type=AuditActorType.ADMIN,
            actor_id="admin-1",
            action="app.register",
            target_type="app",
            target_id="akira",
            outcome=AuditOutcome.SUCCESS,
        )
        assert ev.request_id == "req_from_ctx"
    finally:
        _request_id_ctx.reset(token)

    # Actor consistency validation
    with pytest.raises(AuditValidationError, match="actor_id must be None"):
        build_audit_event(
            actor_type=AuditActorType.ANONYMOUS,
            actor_id="not-allowed",
            action="auth.login",
            target_type="session",
            target_id="s1",
            outcome=AuditOutcome.FAILURE,
        )

    with pytest.raises(AuditValidationError, match="actor_id is required"):
        build_audit_event(
            actor_type=AuditActorType.ADMIN,
            actor_id=None,
            action="app.register",
            target_type="app",
            target_id="akira",
            outcome=AuditOutcome.SUCCESS,
        )

    with pytest.raises(AuditValidationError, match="actor_id must not be empty"):
        build_audit_event(
            actor_type=AuditActorType.CLI,
            actor_id="   ",
            action="admin.bootstrap",
            target_type="user",
            target_id="u1",
            outcome=AuditOutcome.SUCCESS,
        )

    with pytest.raises(AuditValidationError, match="Unsupported audit actor_type"):
        build_audit_event(
            actor_type="service_bot",
            actor_id="bot-1",
            action="op",
            target_type="app",
            target_id="a1",
            outcome=AuditOutcome.SUCCESS,
        )

    with pytest.raises(AuditValidationError, match="Unsupported audit outcome"):
        build_audit_event(
            actor_type=AuditActorType.CLI,
            actor_id="cli-1",
            action="op",
            target_type="app",
            target_id="a1",
            outcome="warning",
        )

    with pytest.raises(AuditValidationError, match="action must not be empty"):
        build_audit_event(
            actor_type=AuditActorType.CLI,
            actor_id="cli-1",
            action=" ",
            target_type="app",
            target_id="a1",
            outcome=AuditOutcome.SUCCESS,
        )

    with pytest.raises(AuditValidationError, match="exceeds maximum length"):
        build_audit_event(
            actor_type=AuditActorType.CLI,
            actor_id="cli-1",
            action="x" * 65,
            target_type="app",
            target_id="a1",
            outcome=AuditOutcome.SUCCESS,
        )


def test_record_event_commits_atomically_with_business_change_and_never_manages_session(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    # Verify record_event never commits, rolls back, or closes the caller session
    session = audit_session_factory()
    commit_spy = MagicMock(wraps=session.commit)
    rollback_spy = MagicMock(wraps=session.rollback)
    close_spy = MagicMock(wraps=session.close)
    session.commit = commit_spy
    session.rollback = rollback_spy
    session.close = close_spy

    try:
        user = User(username="admin", password_hash="argon2id$hash")
        session.add(user)
        session.flush()

        ev = record_event(
            session,
            actor_type=AuditActorType.CLI,
            actor_id="bootstrap-cli",
            action="auth.admin.bootstrapped",
            target_type="user",
            target_id=user.id,
            outcome=AuditOutcome.SUCCESS,
            request_id=None,
            source_ip=None,
            details={"username": "admin", "password": "plain-input-password"},
        )

        # Neither business row nor audit row is visible outside before caller commits
        commit_spy.assert_not_called()
        rollback_spy.assert_not_called()
        close_spy.assert_not_called()
        with audit_session_factory() as reader:
            assert reader.scalars(select(User)).all() == []
            assert reader.scalars(select(AuditEvent)).all() == []

        session.commit()
    finally:
        session.close()

    with audit_session_factory() as reader:
        users = reader.scalars(select(User)).all()
        events = reader.scalars(select(AuditEvent)).all()
        assert len(users) == 1 and users[0].username == "admin"
        assert len(events) == 1 and events[0].id == ev.id
        assert json.loads(events[0].details_json) == {
            "password": REDACTED_VALUE,
            "username": "admin",
        }


def test_business_rollback_also_removes_uncommitted_success_audit_event(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    with audit_session_factory() as db:
        user = User(username="admin", password_hash="hash")
        db.add(user)
        db.flush()

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=user.id,
            action="auth.admin.bootstrapped",
            target_type="user",
            target_id=user.id,
            outcome=AuditOutcome.SUCCESS,
        )
        db.rollback()

    with audit_session_factory() as reader:
        assert reader.scalars(select(User)).all() == []
        assert reader.scalars(select(AuditEvent)).all() == []


def test_record_event_rejects_failure_or_denied_outcomes(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    with audit_session_factory() as db:
        for bad_outcome in (AuditOutcome.FAILURE, AuditOutcome.DENIED):
            with pytest.raises(AuditValidationError, match="record_failure_event"):
                record_event(
                    db,
                    actor_type=AuditActorType.ANONYMOUS,
                    actor_id=None,
                    action="auth.login.failed",
                    target_type="session",
                    target_id="unknown",
                    outcome=bad_outcome,
                )


def test_failure_and_denied_events_persist_independently_after_business_rollback(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    writer = AuditWriter(session_factory=audit_session_factory)
    biz_session = audit_session_factory()
    try:
        # Stage a failing/aborted business change, roll back business session first
        biz_session.add(User(username="aborted-admin", password_hash="hash"))
        biz_session.flush()
        biz_session.rollback()

        # Keep another pending uncommitted business object in biz_session to prove
        # record_failure_event neither commits, rolls back, nor closes biz_session.
        pending = User(username="still-pending", password_hash="hash")
        biz_session.add(pending)
        assert biz_session.in_transaction()

        failure_ev = writer.record_failure_event(
            actor_type=AuditActorType.ANONYMOUS,
            actor_id=None,
            action="auth.login.failed",
            target_type="session",
            target_id="anonymous",
            outcome=AuditOutcome.FAILURE,
            source_ip="127.0.0.1",
            details={"reason": "invalid_credentials", "password": "wrong"},
        )
        denied_ev = writer.record_failure_event(
            actor_type=AuditActorType.USER,
            actor_id="user-1",
            action="app.unregister",
            target_type="app",
            target_id="akira",
            outcome=AuditOutcome.DENIED,
            source_ip="127.0.0.1",
            details={"reason": "forbidden"},
        )

        # Caller's business session transaction state was not silently committed or closed
        assert biz_session.in_transaction()
        assert pending in biz_session.new
        biz_session.rollback()
    finally:
        biz_session.close()

    with audit_session_factory() as reader:
        assert reader.scalars(select(User)).all() == []
        events = {e.id: e for e in reader.scalars(select(AuditEvent)).all()}
        assert set(events.keys()) == {failure_ev.id, denied_ev.id}
        assert events[failure_ev.id].outcome == AuditOutcome.FAILURE.value
        assert json.loads(events[failure_ev.id].details_json) == {
            "password": REDACTED_VALUE,
            "reason": "invalid_credentials",
        }
        assert events[denied_ev.id].outcome == AuditOutcome.DENIED.value


def test_record_failure_event_uses_default_session_factory_and_surfaces_persistence_errors(
    audit_engine: Engine,
) -> None:
    configure_session_factory(engine=audit_engine)
    ev = record_failure_event(
        actor_type=AuditActorType.ANONYMOUS,
        actor_id=None,
        action="auth.login.failed",
        target_type="session",
        target_id="anonymous",
        outcome=AuditOutcome.FAILURE,
    )
    with audit_engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM audit_events WHERE id = :id"),
            {"id": ev.id},
        ).scalar_one()
        assert count == 1

    # Validation checks reject outcome='success' before opening a DB session
    with pytest.raises(AuditValidationError, match="only accepts 'failure' or 'denied'"):
        record_failure_event(
            actor_type=AuditActorType.CLI,
            actor_id="cli-1",
            action="op",
            target_type="app",
            target_id="a1",
            outcome=AuditOutcome.SUCCESS,
        )


def test_record_failure_event_error_boundaries_and_cleanup_resilience(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    class _BaseStop(BaseException):
        pass

    biz_session = audit_session_factory()
    pending_user = User(username="pending-caller-row", password_hash="hash")
    biz_session.add(pending_user)
    try:
        # 1. Session-factory creation failure (both explicit factory and default get_session_factory)
        factory_err = ValueError("secret-db sqlite:///internal/hub.db")

        def broken_factory():
            raise factory_err

        with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_factory:
            record_failure_event(
                session_factory=broken_factory,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.FAILURE,
            )
        assert exc_factory.value.__cause__ is factory_err
        assert "sqlite:///" not in str(exc_factory.value)

        with patch("hub.audit.service.get_session_factory", side_effect=RuntimeError("/var/lib/hub/secret.db")):
            with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_default:
                record_failure_event(
                    actor_type=AuditActorType.CLI,
                    actor_id="cli-1",
                    action="admin.bootstrap",
                    target_type="user",
                    target_id="u1",
                    outcome=AuditOutcome.FAILURE,
                )
            assert "/var/lib/hub/secret.db" not in str(exc_default.value)

        # 2. session.add() raises an ordinary exception -> rollback & close attempted, cause preserved
        add_err = RuntimeError("add failed /secret/path")
        add_fail_session = MagicMock()
        add_fail_session.add.side_effect = add_err
        with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_add:
            record_failure_event(
                session_factory=lambda: add_fail_session,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.FAILURE,
            )
        assert exc_add.value.__cause__ is add_err
        assert "/secret/path" not in str(exc_add.value)
        add_fail_session.rollback.assert_called_once()
        add_fail_session.close.assert_called_once()

        # 3. session.commit() raises an ordinary non-SQLAlchemy exception
        commit_err = ValueError("commit failed credentials=xyz")
        commit_fail_session = MagicMock()
        commit_fail_session.commit.side_effect = commit_err
        with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_commit:
            record_failure_event(
                session_factory=lambda: commit_fail_session,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.DENIED,
            )
        assert exc_commit.value.__cause__ is commit_err
        assert "credentials=xyz" not in str(exc_commit.value)
        commit_fail_session.rollback.assert_called_once()
        commit_fail_session.close.assert_called_once()

        # 4. Rollback itself raises during persistence failure -> primary error preserved, close still called
        rb_primary_err = RuntimeError("primary commit failure")
        rb_fail_session = MagicMock()
        rb_fail_session.commit.side_effect = rb_primary_err
        rb_fail_session.rollback.side_effect = RuntimeError("rollback error")
        with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_rb:
            record_failure_event(
                session_factory=lambda: rb_fail_session,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.FAILURE,
            )
        assert exc_rb.value.__cause__ is rb_primary_err
        rb_fail_session.rollback.assert_called_once()
        rb_fail_session.close.assert_called_once()

        # 5. Close itself raises during persistence failure -> primary error preserved (not replaced)
        close_primary_err = OSError("primary disk failure")
        close_fail_session = MagicMock()
        close_fail_session.commit.side_effect = close_primary_err
        close_fail_session.close.side_effect = RuntimeError("close error")
        with pytest.raises(AuditPersistenceError, match="Failed to persist audit event.") as exc_close:
            record_failure_event(
                session_factory=lambda: close_fail_session,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.FAILURE,
            )
        assert exc_close.value.__cause__ is close_primary_err
        close_fail_session.rollback.assert_called_once()
        close_fail_session.close.assert_called_once()

        # 6. Successful persistence still commits and closes exactly once without rollback
        ok_session = audit_session_factory()
        ok_commit_spy = MagicMock(wraps=ok_session.commit)
        ok_rollback_spy = MagicMock(wraps=ok_session.rollback)
        ok_close_spy = MagicMock(wraps=ok_session.close)
        ok_session.commit = ok_commit_spy
        ok_session.rollback = ok_rollback_spy
        ok_session.close = ok_close_spy
        saved_ev = record_failure_event(
            session_factory=lambda: ok_session,  # type: ignore[arg-type]
            actor_type=AuditActorType.ANONYMOUS,
            actor_id=None,
            action="auth.login.failed",
            target_type="session",
            target_id="anonymous",
            outcome=AuditOutcome.FAILURE,
        )
        ok_commit_spy.assert_called_once()
        ok_rollback_spy.assert_not_called()
        ok_close_spy.assert_called_once()
        assert saved_ev.id

        # 7. BaseException is not caught as AuditPersistenceError (even if close fails) while close still runs
        base_exc_session = MagicMock()
        base_exc_session.commit.side_effect = _BaseStop()
        base_exc_session.close.side_effect = RuntimeError("close failed during BaseException")
        with pytest.raises(_BaseStop):
            record_failure_event(
                session_factory=lambda: base_exc_session,  # type: ignore[arg-type]
                actor_type=AuditActorType.CLI,
                actor_id="cli-1",
                action="admin.bootstrap",
                target_type="user",
                target_id="u1",
                outcome=AuditOutcome.FAILURE,
            )
        base_exc_session.close.assert_called_once()

        # 8. Caller-owned business session remained completely untouched
        assert biz_session.in_transaction()
        assert pending_user in biz_session.new
        biz_session.rollback()
    finally:
        biz_session.close()


def test_record_failure_event_distinguishes_post_commit_close_failure_from_persistence_failure(
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    real_session = audit_session_factory()
    real_close = real_session.close
    close_err = RuntimeError("pool close error /secret/path/hub.db")

    def failing_close() -> None:
        real_close()
        raise close_err

    commit_spy = MagicMock(wraps=real_session.commit)
    rollback_spy = MagicMock(wraps=real_session.rollback)
    real_session.commit = commit_spy
    real_session.rollback = rollback_spy
    real_session.close = failing_close  # type: ignore[method-assign]

    factory_calls = 0

    def factory() -> OrmSession:
        nonlocal factory_calls
        factory_calls += 1
        return real_session

    with pytest.raises(AuditCleanupError, match="Audit event committed") as exc_info:
        record_failure_event(
            session_factory=factory,  # type: ignore[arg-type]
            actor_type=AuditActorType.ANONYMOUS,
            actor_id=None,
            action="auth.login.failed",
            target_type="session",
            target_id="anonymous",
            outcome=AuditOutcome.FAILURE,
            details={"attempt": 2},
        )

    assert not isinstance(exc_info.value, AuditPersistenceError)
    assert exc_info.value.__cause__ is close_err
    assert "/secret/path/hub.db" not in str(exc_info.value)
    assert factory_calls == 1
    commit_spy.assert_called_once()
    rollback_spy.assert_not_called()

    # Event was actually committed once with no automatic retry or duplicate
    with audit_session_factory() as reader:
        rows = reader.scalars(
            select(AuditEvent).where(AuditEvent.id == exc_info.value.event.id)
        ).all()
        assert len(rows) == 1
        assert rows[0].action == "auth.login.failed"
        assert rows[0].outcome == AuditOutcome.FAILURE.value
        assert json.loads(rows[0].details_json) == {"attempt": 2}


def test_persisted_events_remain_protected_by_orm_guard_and_sqlite_triggers(
    audit_engine: Engine,
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    ev = record_failure_event(
        session_factory=audit_session_factory,
        actor_type=AuditActorType.CLI,
        actor_id="bootstrap-cli",
        action="admin.bootstrap",
        target_type="user",
        target_id="u1",
        outcome=AuditOutcome.FAILURE,
    )

    # ORM-layer mutation and deletion still rejected
    with audit_session_factory() as db:
        loaded = db.get(AuditEvent, ev.id)
        assert loaded is not None
        loaded.outcome = AuditOutcome.SUCCESS.value
        with pytest.raises(AuditImmutabilityError):
            db.flush()
        db.rollback()

    with audit_session_factory() as db:
        loaded = db.get(AuditEvent, ev.id)
        assert loaded is not None
        db.delete(loaded)
        with pytest.raises(AuditImmutabilityError):
            db.flush()
        db.rollback()

    # DB trigger + recursive_triggers still reject UPDATE, DELETE, and INSERT OR REPLACE
    with audit_engine.raw_connection() as raw:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw.execute("UPDATE audit_events SET outcome = 'success' WHERE id = ?", (ev.id,))
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw.execute("DELETE FROM audit_events WHERE id = ?", (ev.id,))
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw.execute(
                "INSERT OR REPLACE INTO audit_events "
                "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome, details_json) "
                "VALUES (?, '2026-12-20 00:00:00', 'cli', 'cli', 'replaced', 'user', 'u1', 'success', '{}')",
                (ev.id,),
            )
