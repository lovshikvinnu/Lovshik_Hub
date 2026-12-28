"""Tests for Alembic initial migration, URL precedence, triggers, and offline SQL."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import inspect

from hub.db import DatabaseInitializationError, create_db_engine, ensure_wal_mode
import hub.db.migrations.env as migration_env

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _make_alembic_config(database_url: str | None = None) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH))
    if database_url is not None:
        cfg.attributes["database_url"] = database_url
    return cfg


def test_fresh_upgrade_schema_triggers_no_wal_and_alembic_check(tmp_path: Path) -> None:
    db_file = tmp_path / "migrated.db"
    cfg = _make_alembic_config(f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    # Alembic check validates migration schema matches Base.metadata with zero drift
    command.check(cfg)

    # Migrations must not switch SQLite journal_mode to WAL
    raw = sqlite3.connect(db_file)
    try:
        journal_mode = str(raw.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        assert journal_mode != "wal"

        triggers = {
            row[0]
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'"
            ).fetchall()
        }
        assert triggers == {
            "trg_audit_events_prevent_update",
            "trg_audit_events_prevent_delete",
        }
        deployment_triggers = {
            row[0]
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='deployments'"
            ).fetchall()
        }
        assert deployment_triggers == {
            "trg_deployments_prevent_update_terminal",
            "trg_deployments_prevent_origin_mutation",
            "trg_deployments_prevent_status_regression",
            "trg_deployments_prevent_delete",
        }
        override_triggers = {
            row[0]
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='app_config_overrides'"
            ).fetchall()
        }
        assert override_triggers == {
            "trg_app_overrides_prevent_mutation",
            "trg_app_overrides_prevent_resupersede",
            "trg_app_overrides_prevent_delete",
        }
    finally:
        raw.close()

    engine = create_db_engine(f"sqlite:///{db_file}")
    try:
        insp = inspect(engine)
        assert {
            "users",
            "sessions",
            "apps",
            "audit_events",
            "deployments",
            "routes",
            "app_port_approvals",
            "app_operation_locks",
            "app_config_overrides",
            "alembic_version",
        } <= set(insp.get_table_names())
        assert ensure_wal_mode(engine) == "wal"
    finally:
        engine.dispose()


def test_downgrade_removes_all_objects_and_reupgrade_succeeds(tmp_path: Path) -> None:
    db_file = tmp_path / "roundtrip.db"
    cfg = _make_alembic_config(f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")

    raw = sqlite3.connect(db_file)
    try:
        remaining = raw.execute(
            "SELECT type, name FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version'"
        ).fetchall()
        assert remaining == []
    finally:
        raw.close()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_offline_sql_generation_emits_schema_and_triggers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "offline_target.db"
    cfg = _make_alembic_config(f"sqlite:///{db_file}")

    command.upgrade(cfg, "head", sql=True)
    sql_text = capsys.readouterr().out

    assert "CREATE TABLE users" in sql_text
    assert "CREATE TABLE sessions" in sql_text
    assert "CREATE TABLE apps" in sql_text
    assert "CREATE TABLE audit_events" in sql_text
    assert "CREATE TRIGGER trg_audit_events_prevent_update" in sql_text
    assert "CREATE TRIGGER trg_audit_events_prevent_delete" in sql_text
    assert "CREATE TABLE deployments" in sql_text
    assert "CREATE TABLE routes" in sql_text
    assert "CREATE TABLE app_port_approvals" in sql_text
    assert "CREATE TABLE app_operation_locks" in sql_text
    assert "CREATE TABLE app_config_overrides" in sql_text
    assert "CREATE TRIGGER trg_deployments_prevent_update_terminal" in sql_text
    assert "CREATE TRIGGER trg_deployments_prevent_origin_mutation" in sql_text
    assert "CREATE TRIGGER trg_deployments_prevent_status_regression" in sql_text
    assert "CREATE TRIGGER trg_deployments_prevent_delete" in sql_text
    assert "CREATE TRIGGER trg_app_overrides_prevent_mutation" in sql_text
    assert "CREATE TRIGGER trg_app_overrides_prevent_resupersede" in sql_text
    assert "CREATE TRIGGER trg_app_overrides_prevent_delete" in sql_text
    assert not db_file.exists()


def test_alembic_url_precedence_all_four_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attr_db = tmp_path / "attr.db"
    cli_db = tmp_path / "cli.db"
    env_db = tmp_path / "env.db"

    # 1. Programmatic config.attributes["database_url"] beats HUB_DATABASE_URL and ini
    monkeypatch.setenv("HUB_DATABASE_URL", f"sqlite:///{env_db}")
    cfg_attr = _make_alembic_config(f"sqlite:///{attr_db}")
    assert migration_env.resolve_migration_database_url(cfg_attr) == f"sqlite:///{attr_db}"

    # 2. CLI `-x database_url=...` beats HUB_DATABASE_URL and ini
    subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            str(ALEMBIC_INI_PATH),
            "-x",
            f"database_url=sqlite:///{cli_db}",
            "upgrade",
            "head",
        ],
        cwd=str(REPO_ROOT),
        env={**os.environ, "HUB_DATABASE_URL": f"sqlite:///{env_db}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert cli_db.is_file()
    assert not env_db.exists()

    # 3. HUB_DATABASE_URL beats alembic.ini fallback
    cfg_env = _make_alembic_config()
    assert migration_env.resolve_migration_database_url(cfg_env) == f"sqlite:///{env_db}"

    # 4. alembic.ini fallback applies when neither override nor HUB_DATABASE_URL is set
    monkeypatch.delenv("HUB_DATABASE_URL", raising=False)
    assert migration_env.resolve_migration_database_url(cfg_env) == "sqlite:///data/hub.db"


def test_missing_parent_directory_fails_without_creating_it(tmp_path: Path) -> None:
    missing_db = tmp_path / "missing_parent" / "hub.db"
    cfg = _make_alembic_config(f"sqlite:///{missing_db}")

    with pytest.raises(DatabaseInitializationError, match="parent directory does not exist"):
        command.upgrade(cfg, "head")

    assert not missing_db.parent.exists()


def test_importing_migration_env_outside_alembic_is_safe(tmp_path: Path) -> None:
    nonexistent_db = tmp_path / "no_dir" / "hub.db"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import hub.db.migrations.env as m; assert callable(m.resolve_migration_database_url); print('OK')",
        ],
        cwd=str(REPO_ROOT),
        env={**os.environ, "HUB_DATABASE_URL": f"sqlite:///{nonexistent_db}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "OK" in proc.stdout
    assert not nonexistent_db.parent.exists()

    class _NameErrorProxy:
        @property
        def config(self) -> None:
            raise NameError("Can't locate variable 'config'")

    class _AttrErrorProxy:
        @property
        def config(self) -> None:
            raise AttributeError("module 'alembic.context' has no attribute 'config'")

    for proxy in (_NameErrorProxy(), _AttrErrorProxy()):
        with patch.object(migration_env, "context", proxy):
            migration_env._execute_in_alembic_context()

    with patch("hub.db.engine.create_engine") as mock_create_engine:
        importlib.reload(migration_env)
        mock_create_engine.assert_not_called()
