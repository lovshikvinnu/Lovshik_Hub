"""SQLite path resolution, engine configuration, and WAL initialization for Lovshik Hub."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.exc import ArgumentError, OperationalError, SQLAlchemyError

from hub.db.exceptions import DatabaseInitializationError

logger = logging.getLogger(__name__)

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
_SQLITE_BUSY_LOCKED_BASE_CODES = frozenset({5, 6})  # SQLITE_BUSY=5, SQLITE_LOCKED=6


def resolve_sqlite_db_path(database_url: str | URL, *, repo_root: Path | None = None) -> Path:
    """Resolve and validate a SQLite database URL against the repository root.

    - Relative SQLite paths resolve relative to ``repo_root`` (not process CWD).
    - Absolute SQLite paths remain absolute.
    - Missing parent directories fail fast (never created automatically).
    - Empty, ``:memory:``, NUL-containing, directory, or non-SQLite URLs fail fast.
    """
    if isinstance(database_url, URL):
        url = database_url
        if url.database is not None and "\x00" in url.database:
            raise DatabaseInitializationError("Invalid SQLite database path.")
    elif isinstance(database_url, str):
        if not database_url.strip() or "\x00" in database_url:
            raise DatabaseInitializationError("Invalid SQLite database URL.")
        try:
            url = make_url(database_url.strip())
        except (ArgumentError, ValueError) as exc:
            raise DatabaseInitializationError("Invalid SQLite database URL.") from exc
    else:
        raise DatabaseInitializationError("Invalid SQLite database URL.")

    if url.drivername != "sqlite":
        raise DatabaseInitializationError("Unsupported database scheme; only SQLite is supported.")

    if url.host:
        raise DatabaseInitializationError("SQLite database URLs must not specify a network host.")

    if url.query:
        raise DatabaseInitializationError("SQLite URI query parameters are not supported.")

    raw_db = url.database
    if raw_db is None or not raw_db.strip() or "\x00" in raw_db:
        raise DatabaseInitializationError("SQLite database path must not be empty.")

    cleaned = raw_db.strip()
    if cleaned == ":memory:" or cleaned.startswith("file::memory:"):
        raise DatabaseInitializationError("In-memory SQLite databases are not supported.")

    raw_segments = cleaned.replace("\\", "/").split("/")
    if raw_segments[-1] in ("", ".", ".."):
        raise DatabaseInitializationError("SQLite database path must reference a file, not a directory.")

    raw_path = Path(cleaned)
    if raw_path.name in ("", ".", ".."):
        raise DatabaseInitializationError("SQLite database path must reference a file, not a directory.")

    if raw_path.is_absolute():
        candidate = raw_path
    else:
        base_root = _DEFAULT_REPO_ROOT if repo_root is None else repo_root
        candidate = base_root / raw_path

    parent_real = Path(os.path.realpath(candidate.parent))
    if not parent_real.exists() or not parent_real.is_dir():
        raise DatabaseInitializationError("Configured SQLite database parent directory does not exist.")

    canonical_path = parent_real / candidate.name
    if canonical_path.exists() and canonical_path.is_dir():
        raise DatabaseInitializationError("Configured SQLite database path points to a directory.")

    return canonical_path


def _configure_sqlite_connection(dbapi_connection: Any, connection_record: Any) -> None:
    """Apply required per-connection SQLite PRAGMAs (never sets journal_mode=WAL)."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA recursive_triggers=ON;")
    except (sqlite3.Error, SQLAlchemyError, OSError) as exc:
        logger.exception("Failed to configure SQLite connection PRAGMAs")
        raise DatabaseInitializationError("Failed to configure SQLite database connection.") from exc
    finally:
        cursor.close()


def create_db_engine(database_url: str | URL, *, repo_root: Path | None = None) -> Engine:
    """Create a SQLAlchemy Engine for SQLite with per-connection PRAGMA hooks.

    Does not switch journal_mode=WAL; call ``ensure_wal_mode(engine)`` once at startup
    or migration initialization.
    """
    canonical_path = resolve_sqlite_db_path(database_url, repo_root=repo_root)
    canonical_url = URL.create(drivername="sqlite", database=str(canonical_path))

    try:
        engine = create_engine(canonical_url, future=True)
    except (SQLAlchemyError, sqlite3.Error, OSError) as exc:
        logger.exception("Failed to create SQLite database engine")
        raise DatabaseInitializationError("Failed to initialize SQLite database engine.") from exc

    event.listen(engine, "connect", _configure_sqlite_connection)
    return engine


def _is_busy_or_locked_error(exc: BaseException) -> bool:
    candidates: list[BaseException] = [exc]
    orig = getattr(exc, "orig", None)
    if isinstance(orig, BaseException):
        candidates.append(orig)

    for err in candidates:
        err_code = getattr(err, "sqlite_errorcode", None)
        if isinstance(err_code, int) and (err_code & 0xFF) in _SQLITE_BUSY_LOCKED_BASE_CODES:
            return True
        msg = str(err).lower()
        if "database is locked" in msg or "database table is locked" in msg or "busy" in msg or "locked" in msg:
            return True
    return False


def _query_journal_mode(conn: Connection) -> str:
    scalar = conn.execute(text("PRAGMA journal_mode;")).scalar()
    return str(scalar).strip().lower() if scalar is not None else ""


def ensure_wal_mode(engine: Engine) -> str:
    """Ensure SQLite WAL journal mode is enabled and verified for ``engine``.

    Uses an isolated autocommit connection, handles bounded BUSY/LOCKED contention
    by re-querying whether a peer already enabled WAL, and never silently falls
    back to another journal mode.
    """
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            current_mode = _query_journal_mode(conn)
            if current_mode == "wal":
                return "wal"

            try:
                switched = conn.execute(text("PRAGMA journal_mode=WAL;")).scalar()
                switched_mode = str(switched).strip().lower() if switched is not None else ""
            except (sqlite3.OperationalError, OperationalError) as exc:
                if _is_busy_or_locked_error(exc):
                    rechecked_mode = _query_journal_mode(conn)
                    if rechecked_mode == "wal":
                        return "wal"
                    logger.warning("SQLite WAL switch hit lock contention; mode remains %s", rechecked_mode or "unknown")
                    raise DatabaseInitializationError(
                        "Failed to enable SQLite WAL mode due to database lock contention."
                    ) from exc
                logger.exception("Failed to enable SQLite WAL mode")
                raise DatabaseInitializationError("Failed to initialize SQLite database.") from exc

            if switched_mode != "wal":
                raise DatabaseInitializationError(
                    "SQLite WAL journal mode is required but could not be enabled."
                )

            verified_mode = _query_journal_mode(conn)
            if verified_mode != "wal":
                raise DatabaseInitializationError("SQLite WAL journal mode verification failed.")

            return "wal"
    except DatabaseInitializationError:
        raise
    except (sqlite3.Error, SQLAlchemyError, OSError) as exc:
        logger.exception("SQLite WAL initialization failed")
        raise DatabaseInitializationError("Failed to initialize SQLite database.") from exc
