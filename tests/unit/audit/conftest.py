"""Isolated temporary-database fixtures for M1 T3 audit service tests."""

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


@pytest.fixture(autouse=True)
def _cleanup_global_session_factory() -> Iterator[None]:
    reset_session_factory()
    yield
    reset_session_factory()


@pytest.fixture
def audit_db_path(tmp_path: Path) -> Path:
    db_file = tmp_path / "audit_test.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    return db_file


@pytest.fixture
def audit_engine(audit_db_path: Path) -> Iterator[Engine]:
    engine = create_db_engine(f"sqlite:///{audit_db_path}")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def audit_session_factory(audit_engine: Engine) -> sessionmaker[OrmSession]:
    return create_session_factory(audit_engine)
