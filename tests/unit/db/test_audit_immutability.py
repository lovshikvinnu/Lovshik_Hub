"""Tests for ORM-level and database-trigger-level audit immutability."""

from __future__ import annotations

import importlib
import sqlite3

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

import hub.db.guards as guards_module
from hub.db import (
    AuditImmutabilityError,
    OrmSession,
    register_audit_immutability_guards,
)
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome, User


def _seed_audit_event(
    db_session_factory: sessionmaker[OrmSession],
    *,
    actor_type: str = AuditActorType.CLI.value,
    actor_id: str | None = "bootstrap-cli",
    action: str = "admin.bootstrap",
) -> str:
    with db_session_factory() as db:
        ev = AuditEvent(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            target_type="user",
            target_id="u-1",
            outcome=AuditOutcome.SUCCESS.value,
            details_json='{"source": "test"}',
        )
        db.add(ev)
        db.commit()
        return ev.id


def test_orm_guard_registration_is_idempotent() -> None:
    initial_count = len(OrmSession.dispatch.before_flush._clslevel[OrmSession])
    register_audit_immutability_guards()
    register_audit_immutability_guards()
    importlib.reload(guards_module)
    after_count = len(OrmSession.dispatch.before_flush._clslevel[OrmSession])
    assert initial_count == after_count == 1


def test_orm_allows_audit_insert_and_read_but_rejects_update_and_delete(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    event_id = _seed_audit_event(db_session_factory)

    # Read succeeds and ORM update is blocked before SQL execution
    with db_session_factory() as db:
        loaded = db.get(AuditEvent, event_id)
        assert loaded is not None
        assert loaded.action == "admin.bootstrap"

        loaded.outcome = AuditOutcome.FAILURE.value
        with pytest.raises(AuditImmutabilityError, match="cannot be modified"):
            db.flush()
        db.rollback()

    # ORM delete is blocked before SQL execution
    with db_session_factory() as db:
        loaded = db.get(AuditEvent, event_id)
        assert loaded is not None
        db.delete(loaded)
        with pytest.raises(AuditImmutabilityError, match="cannot be deleted"):
            db.flush()
        db.rollback()

    # Original record remains intact
    with db_session_factory() as db:
        preserved = db.get(AuditEvent, event_id)
        assert preserved is not None
        assert preserved.outcome == AuditOutcome.SUCCESS.value


def test_orm_guard_does_not_block_unrelated_models_and_preserves_audit_on_user_delete(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    with db_session_factory() as db:
        user = User(username="admin", password_hash="hash")
        db.add(user)
        db.flush()
        user_id = user.id

        ev = AuditEvent(
            actor_type=AuditActorType.ADMIN.value,
            actor_id=user_id,
            action="user.create",
            target_type="user",
            target_id=user_id,
            outcome=AuditOutcome.SUCCESS.value,
        )
        db.add(ev)
        db.commit()
        audit_id = ev.id

    with db_session_factory() as db:
        loaded_user = db.get(User, user_id)
        assert loaded_user is not None
        loaded_user.is_active = False
        db.flush()

        db.delete(loaded_user)
        db.commit()

    with db_session_factory() as db:
        assert db.get(User, user_id) is None
        preserved = db.get(AuditEvent, audit_id)
        assert preserved is not None
        assert preserved.actor_id == user_id


def test_database_triggers_and_recursive_triggers_reject_raw_and_bulk_mutations(
    migrated_engine: Engine,
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    event_id = _seed_audit_event(
        db_session_factory,
        actor_type=AuditActorType.ANONYMOUS.value,
        actor_id=None,
        action="auth.login",
    )

    # Core bulk UPDATE and DELETE hit SQLite triggers and fail
    with pytest.raises(DatabaseError, match="append-only"):
        with migrated_engine.begin() as conn:
            conn.execute(
                update(AuditEvent)
                .where(AuditEvent.id == event_id)
                .values(outcome=AuditOutcome.DENIED.value)
            )

    with pytest.raises(DatabaseError, match="append-only"):
        with migrated_engine.begin() as conn:
            conn.execute(delete(AuditEvent).where(AuditEvent.id == event_id))

    # Raw SQL UPDATE, DELETE, and INSERT OR REPLACE (guarded by recursive_triggers=ON) fail
    with migrated_engine.raw_connection() as raw_conn:
        assert raw_conn.execute("PRAGMA recursive_triggers;").fetchone()[0] == 1

        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw_conn.execute(
                "UPDATE audit_events SET action = 'tampered' WHERE id = ?",
                (event_id,),
            )

        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw_conn.execute("DELETE FROM audit_events WHERE id = ?", (event_id,))

        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            raw_conn.execute(
                "INSERT OR REPLACE INTO audit_events "
                "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome, details_json) "
                "VALUES (?, '2026-12-20 00:00:00', NULL, 'anonymous', 'replaced', 'user', 'u-1', 'denied', '{}')",
                (event_id,),
            )

        # Ordinary raw SQL insert still succeeds
        raw_conn.execute(
            "INSERT INTO audit_events "
            "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
            "VALUES ('evt-raw-ok', '2026-12-20 00:00:00', NULL, 'anonymous', 'auth.login', 'session', 's2', 'failure')"
        )
        raw_conn.commit()

    # Original record survived all attempts unchanged and second insert succeeded
    with db_session_factory() as db:
        rows = db.scalars(select(AuditEvent).order_by(AuditEvent.id)).all()
        by_id = {r.id: r for r in rows}
        assert by_id[event_id].action == "auth.login"
        assert by_id[event_id].outcome == AuditOutcome.SUCCESS.value
        assert "evt-raw-ok" in by_id
