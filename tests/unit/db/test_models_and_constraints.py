"""Tests for ORM models, server defaults, indexes, cascades, and SQL constraints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.db import Base, OrmSession
from hub.db.models import (
    App,
    AppActualState,
    AppDesiredState,
    AppSourceType,
    AuditActorType,
    AuditEvent,
    AuditOutcome,
    Session,
    User,
    UserRole,
)


def _now_sql() -> str:
    return "2026-12-20 00:00:00"


def _create_user(session: OrmSession, username: str = "admin") -> User:
    user = User(username=username, password_hash="argon2id$stubhash")
    session.add(user)
    session.flush()
    return user


def _create_app_record(
    *,
    app_id: str = "akira",
    subdomain: str | None = "akira",
    unregistered_at: datetime | None = None,
) -> App:
    return App(
        app_id=app_id,
        name=f"App {app_id}",
        source_type=AppSourceType.GIT.value,
        source_url=f"https://example.com/{app_id}.git",
        source_ref="main",
        manifest_version="1.0",
        manifest_yaml='schema_version: "1.0"',
        compose_yaml="services: {}",
        subdomain=subdomain,
        unregistered_at=unregistered_at,
    )


def test_metadata_tables_columns_and_indexes(migrated_engine: Engine) -> None:
    assert sorted(Base.metadata.tables.keys()) == [
        "app_backup_hook_approvals",
        "app_config_overrides",
        "app_operation_locks",
        "app_port_approvals",
        "apps",
        "audit_events",
        "backup_schedules",
        "backups",
        "deployments",
        "restore_jobs",
        "routes",
        "sessions",
        "users",
    ]

    inspector = inspect(migrated_engine)
    assert {col["name"] for col in inspector.get_columns("users")} == {
        "id",
        "username",
        "password_hash",
        "role",
        "is_active",
        "created_at",
        "updated_at",
    }
    assert {col["name"] for col in inspector.get_columns("sessions")} == {
        "id",
        "user_id",
        "token_hash",
        "csrf_token_hash",
        "created_at",
        "last_seen_at",
        "expires_at",
        "revoked_at",
        "ip_address",
        "user_agent",
    }
    assert {col["name"] for col in inspector.get_columns("apps")} == {
        "id",
        "app_id",
        "name",
        "description",
        "source_type",
        "source_url",
        "source_ref",
        "manifest_version",
        "manifest_yaml",
        "compose_yaml",
        "subdomain",
        "routing_enabled",
        "desired_state",
        "actual_state",
        "created_at",
        "updated_at",
        "unregistered_at",
        "active_deployment_id",
        "last_inspected_at",
        "purged_at",
    }
    assert {col["name"] for col in inspector.get_columns("audit_events")} == {
        "id",
        "created_at",
        "request_id",
        "actor_id",
        "actor_type",
        "source_ip",
        "action",
        "target_type",
        "target_id",
        "outcome",
        "details_json",
    }

    assert {idx["name"] for idx in inspector.get_indexes("sessions")} == {
        "ix_sessions_user_revoked",
    }
    assert {idx["name"] for idx in inspector.get_indexes("apps")} == {
        "ix_apps_created_id",
        "ix_apps_active_deployment_id",
        "uq_apps_active_app_id",
        "uq_apps_active_subdomain",
    }
    assert {idx["name"] for idx in inspector.get_indexes("audit_events")} == {
        "ix_audit_created_id",
        "ix_audit_action",
        "ix_audit_target",
    }


def test_orm_uuid_defaults_and_enum_contracts(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    expires = datetime.now(timezone.utc) + timedelta(hours=12)
    with db_session_factory() as db:
        user = _create_user(db)
        sess = Session(
            user_id=user.id,
            token_hash="a" * 64,
            csrf_token_hash="b" * 64,
            expires_at=expires,
        )
        app = _create_app_record()
        audit = AuditEvent(
            actor_type=AuditActorType.ANONYMOUS.value,
            actor_id=None,
            action="auth.login",
            target_type="session",
            target_id="unknown",
            outcome=AuditOutcome.FAILURE.value,
        )
        db.add_all([sess, app, audit])
        db.commit()

        for obj in (user, sess, app, audit):
            parsed = uuid.UUID(obj.id)
            assert parsed.version == 4

        assert user.role == UserRole.ADMIN.value
        assert user.is_active is True
        assert app.routing_enabled is False
        assert app.desired_state == AppDesiredState.REGISTERED.value
        assert app.actual_state == AppActualState.REGISTERED.value
        assert audit.details_json == "{}"


def test_database_server_defaults_apply_via_raw_sql(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, username, password_hash, created_at, updated_at) "
                "VALUES ('u1', 'admin', 'hash', :ts, :ts)"
            ),
            {"ts": _now_sql()},
        )
        user_row = conn.execute(
            text("SELECT role, is_active FROM users WHERE id = 'u1'")
        ).one()
        assert tuple(user_row) == ("admin", 1)

        conn.execute(
            text(
                "INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                "manifest_version, manifest_yaml, compose_yaml, created_at, updated_at) "
                "VALUES ('a1', 'akira', 'Akira', 'git', 'https://example.com/a.git', 'main', "
                "'1.0', 'schema_version: \"1.0\"', 'services: {}', :ts, :ts)"
            ),
            {"ts": _now_sql()},
        )
        app_row = conn.execute(
            text("SELECT routing_enabled, desired_state, actual_state FROM apps WHERE id = 'a1'")
        ).one()
        assert tuple(app_row) == (0, "registered", "registered")

        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(id, created_at, actor_type, action, target_type, target_id, outcome) "
                "VALUES ('e1', :ts, 'anonymous', 'auth.login', 'session', 's1', 'failure')"
            ),
            {"ts": _now_sql()},
        )
        details = conn.execute(
            text("SELECT details_json FROM audit_events WHERE id = 'e1'")
        ).scalar_one()
        assert details == "{}"


def test_single_admin_and_user_role_constraints_via_raw_sql(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
                "VALUES ('u1', 'admin1', 'hash', 'admin', :ts, :ts)"
            ),
            {"ts": _now_sql()},
        )

    # Second admin row violates uq_users_single_admin_m1
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
                    "VALUES ('u2', 'admin2', 'hash', 'admin', :ts, :ts)"
                ),
                {"ts": _now_sql()},
            )

    # Non-admin role violates ck_users_role_m1
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
                    "VALUES ('u3', 'viewer1', 'hash', 'viewer', :ts, :ts)"
                ),
                {"ts": _now_sql()},
            )


def test_session_fk_and_user_delete_cascade(
    migrated_engine: Engine,
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    # Raw SQL insert referencing missing user must fail FK check
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO sessions "
                    "(id, user_id, token_hash, csrf_token_hash, created_at, last_seen_at, expires_at) "
                    "VALUES ('s1', 'missing-user', 't1', 'c1', :ts, :ts, :ts)"
                ),
                {"ts": _now_sql()},
            )

    # Deleting User via ORM cascades to Session rows at DB/ORM level
    expires = datetime.now(timezone.utc) + timedelta(hours=12)
    with db_session_factory() as db:
        user = _create_user(db)
        sess = Session(
            user_id=user.id,
            token_hash="t" * 64,
            csrf_token_hash="c" * 64,
            expires_at=expires,
        )
        db.add(sess)
        db.commit()
        user_id = user.id
        sess_id = sess.id

    with db_session_factory() as db:
        loaded_user = db.get(User, user_id)
        assert loaded_user is not None
        db.delete(loaded_user)
        db.commit()

    with migrated_engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM sessions WHERE id = :sid"),
            {"sid": sess_id},
        ).scalar_one()
        assert count == 0


def test_app_check_constraints_and_m1_routing_invariant_via_raw_sql(
    migrated_engine: Engine,
) -> None:
    # All valid enum values succeed
    with migrated_engine.begin() as conn:
        for idx, source_type in enumerate(AppSourceType):
            conn.execute(
                text(
                    "INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                    "manifest_version, manifest_yaml, compose_yaml, routing_enabled, created_at, updated_at) "
                    "VALUES (:id, :app_id, 'App', :src, 'https://example.com/app', 'v1', "
                    "'1.0', 'schema_version: \"1.0\"', 'services: {}', 0, :ts, :ts)"
                ),
                {"id": f"src-{idx}", "app_id": f"src-{idx}", "src": source_type.value, "ts": _now_sql()},
            )

        for idx, desired in enumerate(AppDesiredState):
            conn.execute(
                text(
                    "INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                    "manifest_version, manifest_yaml, compose_yaml, desired_state, created_at, updated_at) "
                    "VALUES (:id, :app_id, 'App', 'oci', 'ghcr.io/org/app', 'v1', "
                    "'1.0', 'schema_version: \"1.0\"', 'services: {}', :desired, :ts, :ts)"
                ),
                {"id": f"des-{idx}", "app_id": f"des-{idx}", "desired": desired.value, "ts": _now_sql()},
            )

        for idx, actual in enumerate(AppActualState):
            conn.execute(
                text(
                    "INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                    "manifest_version, manifest_yaml, compose_yaml, actual_state, created_at, updated_at) "
                    "VALUES (:id, :app_id, 'App', 'git', 'https://example.com/app.git', 'main', "
                    "'1.0', 'schema_version: \"1.0\"', 'services: {}', :actual, :ts, :ts)"
                ),
                {"id": f"act-{idx}", "app_id": f"act-{idx}", "actual": actual.value, "ts": _now_sql()},
            )

    # Invalid source_type, desired_state, actual_state rejected
    invalid_cases = [
        ("source_type", "tarball", "git", "registered", "registered"),
        ("desired_state", "git", "paused", "registered", "registered"),
        ("actual_state", "git", "registered", "RUNNING_HEALTHY", "registered"),
    ]
    for case_id, source_type_val, desired_val, actual_val, _ in invalid_cases:
        with pytest.raises(IntegrityError):
            with migrated_engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                        "manifest_version, manifest_yaml, compose_yaml, desired_state, actual_state, "
                        "created_at, updated_at) "
                        "VALUES (:id, :app_id, 'Bad', :source_type, 'https://example.com/b.git', 'main', "
                        "'1.0', 'schema_version: \"1.0\"', 'services: {}', :desired_state, :actual_state, "
                        ":ts, :ts)"
                    ),
                    {
                        "id": f"bad-{case_id}",
                        "app_id": f"bad-{case_id}",
                        "source_type": source_type_val,
                        "desired_state": desired_val,
                        "actual_state": actual_val,
                        "ts": _now_sql(),
                    },
                )

    # Raw SQL attempts to enable routing_enabled without a subdomain must fail ck_apps_routing_requires_subdomain
    with migrated_engine.raw_connection() as raw_conn:
        for literal in ("1", "TRUE"):
            with pytest.raises(sqlite3.IntegrityError, match="ck_apps_routing_requires_subdomain"):
                raw_conn.execute(
                    f"INSERT INTO apps (id, app_id, name, source_type, source_url, source_ref, "
                    f"manifest_version, manifest_yaml, compose_yaml, routing_enabled, created_at, updated_at) "
                    f"VALUES ('bad-rt-{literal}', 'bad-rt-{literal}', 'Bad', 'git', 'https://example.com/b.git', 'main', "
                    f"'1.0', 'schema_version: \"1.0\"', 'services: {{}}', {literal}, '{_now_sql()}', '{_now_sql()}')"
                )
            with pytest.raises(sqlite3.IntegrityError, match="ck_apps_routing_requires_subdomain"):
                raw_conn.execute(f"UPDATE apps SET routing_enabled = {literal} WHERE id = 'src-0'")


def test_app_partial_unique_indexes_allow_reregistration_after_unregister(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    with db_session_factory() as db:
        first = _create_app_record(app_id="akira", subdomain="akira")
        db.add(first)
        db.commit()
        first_id = first.id

    # Duplicate active app_id fails
    with db_session_factory() as db:
        db.add(_create_app_record(app_id="akira", subdomain="akira-alt"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Duplicate active subdomain fails
    with db_session_factory() as db:
        db.add(_create_app_record(app_id="tymora", subdomain="akira"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Multiple active apps with NULL subdomain are allowed
    with db_session_factory() as db:
        db.add(_create_app_record(app_id="worker-1", subdomain=None))
        db.add(_create_app_record(app_id="worker-2", subdomain=None))
        db.commit()

    # Unregister first app, then re-register same app_id and subdomain as a new UUID record
    with db_session_factory() as db:
        row = db.get(App, first_id)
        assert row is not None
        row.desired_state = AppDesiredState.UNREGISTERED.value
        row.actual_state = AppActualState.UNREGISTERED.value
        row.unregistered_at = datetime.now(timezone.utc)
        db.commit()

    with db_session_factory() as db:
        second = _create_app_record(app_id="akira", subdomain="akira")
        db.add(second)
        db.commit()
        assert second.id != first_id


def test_audit_actor_consistency_and_enum_checks_via_raw_sql(migrated_engine: Engine) -> None:
    # Valid anonymous (actor_id IS NULL) and non-anonymous (actor_id IS NOT NULL)
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_events "
                "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
                "VALUES ('a-anon', :ts, NULL, 'anonymous', 'auth.login', 'session', 'none', 'failure')"
            ),
            {"ts": _now_sql()},
        )
        for idx, actor_type in enumerate(a for a in AuditActorType if a != AuditActorType.ANONYMOUS):
            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
                    "VALUES (:id, :ts, 'actor-1', :atype, 'test.op', 'app', 'akira', 'success')"
                ),
                {"id": f"a-{idx}", "ts": _now_sql(), "atype": actor_type.value},
            )

    # anonymous with non-NULL actor_id fails
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
                    "VALUES ('bad-anon', :ts, 'u-1', 'anonymous', 'auth.login', 'session', 's1', 'failure')"
                ),
                {"ts": _now_sql()},
            )

    # non-anonymous with NULL actor_id fails
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
                    "VALUES ('bad-admin', :ts, NULL, 'admin', 'app.create', 'app', 'akira', 'success')"
                ),
                {"ts": _now_sql()},
            )

    # invalid actor_type or outcome fails
    for bad_atype, bad_outcome in (("robot", "success"), ("cli", "error")):
        with pytest.raises(IntegrityError):
            with migrated_engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO audit_events "
                        "(id, created_at, actor_id, actor_type, action, target_type, target_id, outcome) "
                        "VALUES ('bad-enum', :ts, 'cli', :atype, 'test.op', 'app', 'akira', :outcome)"
                    ),
                    {"ts": _now_sql(), "atype": bad_atype, "outcome": bad_outcome},
                )
