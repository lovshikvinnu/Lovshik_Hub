"""Isolated SQLite + FastAPI TestClient fixtures for M1 T6 app registry tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from hub.app import create_app
from hub.auth.service import bootstrap_admin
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
def apps_db_path(tmp_path: Path) -> Path:
    db_file = tmp_path / "apps_test.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    return db_file


@pytest.fixture
def apps_engine(apps_db_path: Path) -> Iterator[Engine]:
    engine = create_db_engine(f"sqlite:///{apps_db_path}")
    ensure_wal_mode(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def apps_session_factory(apps_engine: Engine) -> sessionmaker[OrmSession]:
    return create_session_factory(apps_engine)


@pytest.fixture
def projects_root(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    root.mkdir(exist_ok=True)
    return root


@pytest.fixture
def apps_settings(apps_db_path: Path, projects_root: Path) -> Settings:
    return Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{apps_db_path}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
        }
    )


@pytest.fixture
def admin_client(
    apps_settings: Settings,
    apps_session_factory: sessionmaker[OrmSession],
) -> tuple[TestClient, str]:
    with apps_session_factory() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    app = create_app(apps_settings, session_factory=apps_session_factory)
    client = TestClient(app, base_url="https://testserver")
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "AdminPassword!2026"},
    )
    assert resp.status_code == 200
    csrf_token = resp.json()["csrf_token"]
    return client, csrf_token
