"""Tests for SQLAlchemy session factory configuration and get_db() lifecycle."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as SqlAlchemySession

from hub.db import (
    OrmSession,
    configure_session_factory,
    create_db_engine,
    create_session_factory,
    get_db,
    get_session_factory,
    reset_session_factory,
    yield_db_session,
)
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome, Session as DomainSession, User

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = database_url
    return cfg


def test_orm_session_alias_is_distinct_from_domain_session_model() -> None:
    assert OrmSession is SqlAlchemySession
    assert DomainSession is not OrmSession


def test_importing_db_package_does_not_initialize_engine_or_touch_disk(tmp_path: Path) -> None:
    nonexistent_db = tmp_path / "missing_dir" / "never_created.db"
    env = {"HUB_DATABASE_URL": f"sqlite:///{nonexistent_db}", "PATH": ""}
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import hub.db, hub.db.session, hub.db.guards; print('IMPORT_OK')",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "IMPORT_OK" in proc.stdout
    assert not nonexistent_db.parent.exists()


def test_session_factory_sets_autoflush_false_and_expire_on_commit_false(
    migrated_db_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{migrated_db_path}")
    try:
        factory = create_session_factory(engine)
        with factory() as db:
            assert db.autoflush is False

            user = User(username="admin", password_hash="hash")
            db.add(user)
            # With autoflush=False, querying before flush/commit must not see unflushed row
            assert db.scalars(select(User)).all() == []
            db.commit()

        # With expire_on_commit=False, accessing committed attributes after close works without DB query
        assert user.username == "admin"
        assert user.role == "admin"
    finally:
        engine.dispose()


def test_get_db_does_not_implicitly_commit_and_closes_on_normal_exit(
    migrated_db_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{migrated_db_path}")
    try:
        configure_session_factory(engine=engine)
        factory = get_session_factory()

        gen = get_db()
        db = next(gen)
        db.add(
            AuditEvent(
                actor_type=AuditActorType.CLI.value,
                actor_id="bootstrap-cli",
                action="admin.bootstrap",
                target_type="user",
                target_id="u-1",
                outcome=AuditOutcome.SUCCESS.value,
            )
        )
        db.flush()

        with pytest.raises(StopIteration):
            next(gen)

        assert not db.in_transaction()
        with factory() as verify_db:
            assert verify_db.scalars(select(AuditEvent)).all() == []
    finally:
        reset_session_factory()
        engine.dispose()


def test_yield_db_session_and_get_db_rollback_and_close_on_exception(
    migrated_db_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{migrated_db_path}")
    try:
        factory = create_session_factory(engine)
        raw_session = factory()
        rollback_spy = MagicMock(side_effect=raw_session.rollback)
        close_spy = MagicMock(side_effect=raw_session.close)
        raw_session.rollback = rollback_spy
        raw_session.close = close_spy

        gen = yield_db_session(lambda: raw_session)
        yielded = next(gen)
        assert yielded is raw_session

        with pytest.raises(RuntimeError, match="boom"):
            gen.throw(RuntimeError("boom"))

        rollback_spy.assert_called_once()
        close_spy.assert_called_once()

        # Also exercise get_db() exception rollback path against persisted data
        configure_session_factory(engine=engine)
        g2 = get_db()
        s2 = next(g2)
        s2.add(User(username="uncommitted", password_hash="hash"))
        s2.flush()
        with pytest.raises(ValueError, match="abort"):
            g2.throw(ValueError("abort"))

        assert not s2.in_transaction()
        with factory() as check_db:
            assert check_db.scalars(select(User)).all() == []
    finally:
        reset_session_factory()
        engine.dispose()


def test_lazy_initialization_reconfiguration_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db1 = tmp_path / "db1.db"
    db2 = tmp_path / "db2.db"
    command.upgrade(_make_alembic_config(f"sqlite:///{db1}"), "head")
    command.upgrade(_make_alembic_config(f"sqlite:///{db2}"), "head")

    monkeypatch.setenv("HUB_DATABASE_URL", f"sqlite:///{db1}")
    lazy_factory = get_session_factory()
    assert lazy_factory is get_session_factory()

    with lazy_factory() as db:
        db.add(User(username="admin-db1", password_hash="hash"))
        db.commit()

    # configure_session_factory rejects passing both engine and database_url
    ext_engine = create_db_engine(f"sqlite:///{db2}")
    try:
        with pytest.raises(ValueError, match="not both"):
            configure_session_factory(engine=ext_engine, database_url=f"sqlite:///{db2}")

        # Reconfiguring with database_url switches factory cleanly
        f2 = configure_session_factory(database_url=f"sqlite:///{db2}")
        with f2() as db:
            assert db.scalars(select(User)).all() == []

        # Passing caller-owned engine does not dispose it on reset
        configure_session_factory(engine=ext_engine)
        reset_session_factory()
        with ext_engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        reset_session_factory()
        ext_engine.dispose()


def test_configure_with_database_url_owns_engine_and_reset_disposes_it(
    migrated_db_path: Path,
) -> None:
    factory = configure_session_factory(database_url=f"sqlite:///{migrated_db_path}")
    active_factory = get_session_factory()
    assert active_factory is factory

    owned_engine = active_factory.kw.get("bind")
    assert isinstance(owned_engine, Engine)

    pool_before = owned_engine.pool
    closed_connections: list[object] = []
    event.listen(
        pool_before,
        "close",
        lambda dbapi_conn, _record: closed_connections.append(dbapi_conn),
    )

    with active_factory() as db:
        assert db.execute(select(1)).scalar_one() == 1
    assert pool_before.checkedin() == 1

    reset_session_factory()

    assert owned_engine.pool is not pool_before
    assert pool_before.checkedin() == 0
    assert len(closed_connections) == 1

    # Caller-owned engines remain untouched by reset_session_factory()
    caller_engine = create_db_engine(f"sqlite:///{migrated_db_path}")
    try:
        caller_pool = caller_engine.pool
        caller_closed: list[object] = []
        event.listen(
            caller_pool,
            "close",
            lambda dbapi_conn, _record: caller_closed.append(dbapi_conn),
        )
        with caller_engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1

        configure_session_factory(engine=caller_engine)
        reset_session_factory()

        assert caller_engine.pool is caller_pool
        assert len(caller_closed) == 0
        with caller_engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        caller_engine.dispose()
