"""Isolated temporary-database fixtures for M1 database tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from hub.db import (
    OrmSession,
    create_db_engine,
    create_session_factory,
    reset_session_factory,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def make_alembic_config(database_url: str | None = None) -> Config:
    """Create an Alembic Config anchored to the repository alembic.ini."""
    cfg = Config(str(ALEMBIC_INI_PATH))
    if database_url is not None:
        cfg.attributes["database_url"] = database_url
    return cfg


@pytest.fixture(autouse=True)
def _cleanup_global_session_factory() -> Iterator[None]:
    """Ensure process-level session factory state never leaks between tests."""
    reset_session_factory()
    yield
    reset_session_factory()


@pytest.fixture
def migrated_db_path(tmp_path: Path) -> Path:
    """Create and migrate a fresh temporary SQLite database via Alembic."""
    db_file = tmp_path / "hub_test.db"
    cfg = make_alembic_config(f"sqlite:///{db_file}")
    command.upgrade(cfg, "head")
    return db_file


@pytest.fixture
def migrated_engine(migrated_db_path: Path) -> Iterator[Engine]:
    """Provide a SQLAlchemy Engine bound to a freshly migrated temporary DB."""
    engine = create_db_engine(f"sqlite:///{migrated_db_path}")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session_factory(migrated_engine: Engine) -> sessionmaker[OrmSession]:
    """Provide an explicit-commit ORM session factory bound to ``migrated_engine``."""
    return create_session_factory(migrated_engine)
