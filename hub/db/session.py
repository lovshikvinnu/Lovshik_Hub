"""SQLAlchemy 2.x ORM session factory and request dependency management."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import threading

from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from hub.config.settings import Settings, get_settings
from hub.db.engine import create_db_engine
from hub.db.guards import (
    register_audit_immutability_guards,
    register_backup_immutability_guards,
    register_deployment_immutability_guards,
    register_override_immutability_guards,
)

_factory_lock = threading.Lock()
_configured_engine: Engine | None = None
_configured_factory: sessionmaker[OrmSession] | None = None


def create_session_factory(engine: Engine) -> sessionmaker[OrmSession]:
    """Build an explicit-commit ORM session factory bound to ``engine``."""
    register_audit_immutability_guards()
    register_deployment_immutability_guards()
    register_override_immutability_guards()
    register_backup_immutability_guards()
    return sessionmaker(
        bind=engine,
        class_=OrmSession,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


def configure_session_factory(
    *,
    engine: Engine | None = None,
    database_url: str | URL | None = None,
    settings: Settings | None = None,
    repo_root: Path | None = None,
) -> sessionmaker[OrmSession]:
    """Configure and store the process session factory without running migrations or WAL."""
    global _configured_engine, _configured_factory
    if engine is not None and database_url is not None:
        raise ValueError("Specify either 'engine' or 'database_url', not both.")

    owned_engine: Engine | None = None
    bound_engine = engine
    if bound_engine is None:
        resolved_url = database_url
        if resolved_url is None:
            active_settings = get_settings() if settings is None else settings
            resolved_url = active_settings.database_url
        owned_engine = create_db_engine(resolved_url, repo_root=repo_root)
        bound_engine = owned_engine

    factory = create_session_factory(bound_engine)
    previous_engine: Engine | None = None
    with _factory_lock:
        previous_engine = _configured_engine
        _configured_engine = owned_engine
        _configured_factory = factory

    if previous_engine is not None and previous_engine is not owned_engine:
        previous_engine.dispose()

    return factory


def get_session_factory() -> sessionmaker[OrmSession]:
    """Return the configured session factory, lazily initializing from settings on first use."""
    global _configured_engine, _configured_factory
    with _factory_lock:
        if _configured_factory is not None:
            return _configured_factory

    # Initialize lazily on demand rather than at module import time.
    resolved_url = get_settings().database_url
    candidate_engine = create_db_engine(resolved_url)
    candidate_factory = create_session_factory(candidate_engine)

    with _factory_lock:
        if _configured_factory is not None:
            candidate_engine.dispose()
            return _configured_factory
        _configured_engine = candidate_engine
        _configured_factory = candidate_factory
        return _configured_factory


def reset_session_factory() -> None:
    """Clear the configured session factory and dispose any factory-owned engine."""
    global _configured_engine, _configured_factory
    with _factory_lock:
        engine_to_dispose = _configured_engine
        _configured_engine = None
        _configured_factory = None

    if engine_to_dispose is not None:
        engine_to_dispose.dispose()


def yield_db_session(session_factory: sessionmaker[OrmSession]) -> Iterator[OrmSession]:
    """Yield an ``OrmSession``, rolling back on error and never committing implicitly."""
    session = session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[OrmSession]:
    """FastAPI generator dependency yielding an explicit-commit ``OrmSession``."""
    yield from yield_db_session(get_session_factory())
