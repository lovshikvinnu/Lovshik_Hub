"""Isolated temporary-database fixtures for M1 T4 authentication tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from hub.config.settings import Settings
from hub.db import (
    OrmSession,
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


@pytest.fixture(autouse=True)
def _cleanup_session_factory() -> Iterator[None]:
    reset_session_factory()
    yield
    reset_session_factory()


@pytest.fixture
def auth_db_path(tmp_path: Path) -> Path:
    db_file = tmp_path / "auth_test.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    return db_file


@pytest.fixture
def auth_engine(auth_db_path: Path) -> Iterator[Engine]:
    engine = create_db_engine(f"sqlite:///{auth_db_path}")
    ensure_wal_mode(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def auth_session_factory(auth_engine: Engine) -> sessionmaker[OrmSession]:
    return create_session_factory(auth_engine)


@pytest.fixture
def prod_settings(auth_db_path: Path, tmp_path: Path) -> Settings:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    return Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{auth_db_path}",
            "HUB_PROJECTS_ROOT": str(projects_dir),
            "HUB_COOKIE_SECURE": "true",
        }
    )


@pytest.fixture
def dev_insecure_settings(auth_db_path: Path, tmp_path: Path) -> Settings:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    return Settings.from_env(
        {
            "HUB_ENV": "development",
            "HUB_DATABASE_URL": f"sqlite:///{auth_db_path}",
            "HUB_PROJECTS_ROOT": str(projects_dir),
            "HUB_COOKIE_SECURE": "false",
        }
    )
