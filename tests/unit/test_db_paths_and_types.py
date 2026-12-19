"""Focused unit tests for M1 Task T2.2: SQLite path resolution, engine PRAGMAs, and WAL."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import OperationalError

from hub.db.engine import (
    _DEFAULT_REPO_ROOT,
    create_db_engine,
    ensure_wal_mode,
    resolve_sqlite_db_path,
)
from hub.db.exceptions import DatabaseInitializationError


def test_relative_path_resolves_to_repo_root_regardless_of_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    # Default relative URL resolves against actual repository root, not CWD
    resolved_default = resolve_sqlite_db_path("sqlite:///data/hub.db")
    expected_default = Path(os.path.realpath(_DEFAULT_REPO_ROOT / "data")) / "hub.db"
    assert resolved_default == expected_default
    assert resolved_default.is_absolute()

    # Custom repo_root anchors relative path cleanly even when CWD is elsewhere
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "sub").mkdir(parents=True)
    resolved_custom = resolve_sqlite_db_path("sqlite:///sub/custom.db", repo_root=fake_repo)
    assert resolved_custom == Path(os.path.realpath(fake_repo / "sub")) / "custom.db"


def test_absolute_path_is_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    abs_dir = tmp_path / "abs_data"
    abs_dir.mkdir()
    db_file = abs_dir / "hub.db"

    resolved = resolve_sqlite_db_path(f"sqlite:///{db_file}")
    assert resolved == Path(os.path.realpath(abs_dir)) / "hub.db"
    assert resolved.is_absolute()


def test_missing_parent_directory_fails_without_creating_it(tmp_path: Path) -> None:
    missing_parent = tmp_path / "nonexistent_parent"
    assert not missing_parent.exists()

    with pytest.raises(DatabaseInitializationError, match="parent directory does not exist"):
        resolve_sqlite_db_path(f"sqlite:///{missing_parent / 'hub.db'}")

    assert not missing_parent.exists()


def test_invalid_paths_and_unsupported_urls_rejected(tmp_path: Path) -> None:
    existing_dir = tmp_path / "dir_target"
    existing_dir.mkdir()

    invalid_urls = [
        "",
        "   ",
        "sqlite:///data/bad\x00hub.db",
        "sqlite:///:memory:",
        "sqlite:///file::memory:?cache=shared",
        "sqlite:///data/hub.db?mode=memory",
        "sqlite://localhost/data/hub.db",
        "postgresql://user:pass@localhost/hub",
        "not-a-valid-url://??",
        f"sqlite:///{existing_dir}",
        f"sqlite:///{existing_dir}/",
        f"sqlite:///{existing_dir}/.",
    ]

    for bad_url in invalid_urls:
        with pytest.raises(DatabaseInitializationError):
            resolve_sqlite_db_path(bad_url, repo_root=tmp_path)


def test_nonexistent_directory_like_targets_rejected(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()

    for suffix in ("nonexistent/", "nonexistent/.", "nonexistent/.."):
        # Relative directory-like targets
        with pytest.raises(DatabaseInitializationError, match="not a directory"):
            resolve_sqlite_db_path(f"sqlite:///data/{suffix}", repo_root=tmp_path)

        # Absolute directory-like targets
        with pytest.raises(DatabaseInitializationError, match="not a directory"):
            resolve_sqlite_db_path(f"sqlite:///{tmp_path}/data/{suffix}")

    assert list((tmp_path / "data").iterdir()) == []


def test_special_characters_in_filename_create_intended_file(tmp_path: Path) -> None:
    db_dir = tmp_path / "special_chars"
    db_dir.mkdir()
    intended_name = "hub?q=1#frag%20.db"
    intended_file = Path(os.path.realpath(db_dir)) / intended_name

    # Structured URL object and its escaped string representation both resolve to the exact file
    structured_url = URL.create(drivername="sqlite", database=str(intended_file))
    assert resolve_sqlite_db_path(structured_url) == intended_file
    assert resolve_sqlite_db_path(str(structured_url)) == intended_file

    engine = create_db_engine(structured_url)
    try:
        assert ensure_wal_mode(engine) == "wal"
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE check_t (v INT);"))
            conn.execute(text("INSERT INTO check_t (v) VALUES (42);"))
            assert conn.execute(text("SELECT v FROM check_t;")).scalar() == 42
    finally:
        engine.dispose()

    assert intended_file.exists()
    assert intended_file.is_file()
    created_files = {p.name for p in db_dir.iterdir() if not p.name.endswith(("-wal", "-shm"))}
    assert created_files == {intended_name}

    # Relative filename with ?, #, % inside a repo_root also creates the exact intended file
    rel_name = "rel#2?x=y%2F.db"
    rel_url = URL.create(drivername="sqlite", database=rel_name)
    rel_engine = create_db_engine(rel_url, repo_root=db_dir)
    try:
        assert ensure_wal_mode(rel_engine) == "wal"
    finally:
        rel_engine.dispose()
    assert (db_dir / rel_name).is_file()


def test_connection_pragmas_enabled_without_per_connect_wal(tmp_path: Path) -> None:
    db_file = tmp_path / "pragmas.db"
    engine = create_db_engine(f"sqlite:///{db_file}")

    try:
        # Engine construction and opening a connection must NOT switch journal_mode to WAL
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar() == 1
            assert conn.execute(text("PRAGMA busy_timeout;")).scalar() == 5000
            assert conn.execute(text("PRAGMA synchronous;")).scalar() == 1  # NORMAL
            assert conn.execute(text("PRAGMA recursive_triggers;")).scalar() == 1
            assert str(conn.execute(text("PRAGMA journal_mode;")).scalar()).lower() != "wal"

        # Separate WAL initialization switches and verifies WAL mode
        assert ensure_wal_mode(engine) == "wal"

        with engine.connect() as conn2:
            assert str(conn2.execute(text("PRAGMA journal_mode;")).scalar()).lower() == "wal"
            assert conn2.execute(text("PRAGMA foreign_keys;")).scalar() == 1
            assert conn2.execute(text("PRAGMA recursive_triggers;")).scalar() == 1
    finally:
        engine.dispose()


def test_already_wal_database_is_accepted_without_switching(tmp_path: Path) -> None:
    db_file = tmp_path / "already_wal.db"
    engine = create_db_engine(f"sqlite:///{db_file}")
    try:
        assert ensure_wal_mode(engine) == "wal"

        # Second call sees WAL already active and does not issue PRAGMA journal_mode=WAL
        executed_sql: list[str] = []
        original_connect = engine.connect

        class _SpyConnection:
            def __init__(self, inner):
                self._inner = inner

            def execution_options(self, **kwargs):
                self._inner = self._inner.execution_options(**kwargs)
                return self

            def execute(self, stmt, *args, **kwargs):
                executed_sql.append(str(stmt))
                return self._inner.execute(stmt, *args, **kwargs)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

        engine_proxy = MagicMock()
        engine_proxy.connect.side_effect = lambda: _SpyConnection(original_connect())

        assert ensure_wal_mode(engine_proxy) == "wal"
        assert executed_sql == ["PRAGMA journal_mode;"]
    finally:
        engine.dispose()


def _make_fake_wal_engine(responses: list[object]) -> MagicMock:
    """Create a minimal mock Engine whose autocommit connection replays responses."""
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    conn.execution_options.return_value = conn

    def fake_execute(stmt, *args, **kwargs):
        nxt = responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        res = MagicMock()
        res.scalar.return_value = nxt
        return res

    conn.execute.side_effect = fake_execute
    engine = MagicMock()
    engine.connect.return_value = conn
    return engine


def test_wal_busy_recovery_succeeds_when_peer_enabled_wal() -> None:
    busy_exc = OperationalError(
        "PRAGMA journal_mode=WAL;",
        {},
        sqlite3.OperationalError("database is locked"),
    )
    fake_engine = _make_fake_wal_engine(["delete", busy_exc, "wal"])
    assert ensure_wal_mode(fake_engine) == "wal"


def test_wal_busy_recovery_fails_when_wal_not_enabled() -> None:
    busy_exc = OperationalError(
        "PRAGMA journal_mode=WAL;",
        {},
        sqlite3.OperationalError("database is locked"),
    )
    fake_engine = _make_fake_wal_engine(["delete", busy_exc, "delete"])
    with pytest.raises(DatabaseInitializationError, match="lock contention"):
        ensure_wal_mode(fake_engine)


def test_wal_never_falls_back_to_delete_or_memory(tmp_path: Path) -> None:
    fake_engine = _make_fake_wal_engine(["delete", "delete"])
    with pytest.raises(DatabaseInitializationError, match="WAL journal mode is required"):
        ensure_wal_mode(fake_engine)

    # In-memory engine passed directly to ensure_wal_mode cannot silently accept 'memory'
    mem_engine = create_engine("sqlite:///:memory:", future=True)
    try:
        with pytest.raises(DatabaseInitializationError, match="WAL journal mode is required"):
            ensure_wal_mode(mem_engine)
    finally:
        mem_engine.dispose()


def test_controlled_sqlite_open_and_pragma_failures_translate_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_host_path = "/secret/internal/host/path/hub.db"

    # 1. Connection open failure containing sensitive host path
    failing_open_engine = MagicMock()
    failing_open_engine.connect.side_effect = sqlite3.OperationalError(
        f"unable to open database file: {secret_host_path}"
    )
    with pytest.raises(DatabaseInitializationError) as exc_open:
        ensure_wal_mode(failing_open_engine)
    assert secret_host_path not in str(exc_open.value)
    assert "Failed to initialize SQLite database." in str(exc_open.value)

    # 2. PRAGMA failure inside _configure_sqlite_connection
    from hub.db.engine import _configure_sqlite_connection

    bad_cursor = MagicMock()
    bad_cursor.execute.side_effect = sqlite3.OperationalError(f"I/O failure at {secret_host_path}")
    bad_dbapi_conn = MagicMock()
    bad_dbapi_conn.cursor.return_value = bad_cursor

    with pytest.raises(DatabaseInitializationError) as exc_pragma:
        _configure_sqlite_connection(bad_dbapi_conn, None)
    assert secret_host_path not in str(exc_pragma.value)
    assert "Failed to configure SQLite database connection." in str(exc_pragma.value)
    bad_cursor.close.assert_called_once()

    # 3. create_db_engine translates create_engine failures safely without leaking paths
    db_file = tmp_path / "real_pragma_fail.db"
    monkeypatch.setattr(
        "hub.db.engine.create_engine",
        MagicMock(side_effect=OperationalError("connect", {}, sqlite3.OperationalError(secret_host_path))),
    )
    with pytest.raises(DatabaseInitializationError) as exc_create:
        create_db_engine(f"sqlite:///{db_file}")
    assert secret_host_path not in str(exc_create.value)
