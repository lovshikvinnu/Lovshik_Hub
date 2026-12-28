"""Tests for Alembic 0003 app_config_overrides schema, constraints, and dual-layer guards."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.db import OrmSession, OverrideImmutabilityError
from hub.db.models import App, AppConfigOverride, AppSourceType, User

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _seed_user_and_app(db: OrmSession) -> tuple[User, App]:
    user = User(username="admin", password_hash="argon2id$stub")
    app = App(
        app_id="akira",
        name="Akira",
        source_type=AppSourceType.GIT.value,
        source_url="https://github.com/example/akira.git",
        source_ref="main",
        manifest_version="1.0",
        manifest_yaml='schema_version: "1.0"',
        compose_yaml="services: {}",
    )
    db.add_all([user, app])
    db.commit()
    return user, app


def _make_override(user_id: str, app_row_id: str, version: int = 1) -> AppConfigOverride:
    return AppConfigOverride(
        app_row_id=app_row_id,
        app_id="akira",
        version=version,
        overrides_json='{"resources":{"memory_mb":1024}}',
        overrides_sha256="a" * 64,
        changed_fields_json='["resources.memory_mb"]',
        reason="Bump memory limit for load test",
        created_by_user_id=user_id,
        created_at=datetime.now(timezone.utc),
        superseded_at=None,
    )


def test_migration_0003_roundtrip_and_check(tmp_path: Path) -> None:
    db_file = tmp_path / "m3_roundtrip.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"

    command.upgrade(cfg, "0002_m2_execution_and_ingress")
    command.upgrade(cfg, "head")
    command.check(cfg)

    command.downgrade(cfg, "0002_m2_execution_and_ingress")
    raw = sqlite3.connect(db_file)
    try:
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "app_config_overrides" not in tables
        triggers = {
            row[0]
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='app_config_overrides'"
            ).fetchall()
        }
        assert triggers == set()
    finally:
        raw.close()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_override_constraints_and_partial_unique_active(
    migrated_engine: Engine,
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    with db_session_factory() as db:
        user, app = _seed_user_and_app(db)
        user_id, app_row_id = user.id, app.id

        v1 = _make_override(user_id, app_row_id, version=1)
        db.add(v1)
        db.commit()

        # Second active row violates uq_app_overrides_active
        db.add(_make_override(user_id, app_row_id, version=2))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Supersede v1, then insert v2 as active
        loaded_v1 = db.get(AppConfigOverride, v1.id)
        assert loaded_v1 is not None
        loaded_v1.superseded_at = datetime.now(timezone.utc)
        db.flush()
        db.add(_make_override(user_id, app_row_id, version=2))
        db.commit()

        # Duplicate version number violates uq_app_overrides_app_version
        v2 = db.query(AppConfigOverride).filter_by(version=2).one()
        v2.superseded_at = datetime.now(timezone.utc)
        db.flush()
        db.add(_make_override(user_id, app_row_id, version=1))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Raw SQL checks: version < 1, bad sha256, blank reason
    bad_rows = [
        (0, "a" * 64, "valid reason"),
        (9, "A" * 64, "valid reason"),
        (10, "short", "valid reason"),
        (11, "a" * 64, "   "),
    ]
    for version, sha, reason in bad_rows:
        with pytest.raises(IntegrityError):
            with migrated_engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app_config_overrides "
                        "(id, app_row_id, app_id, version, overrides_json, overrides_sha256, "
                        "changed_fields_json, reason, created_by_user_id, created_at) "
                        "VALUES (:id, :app_row_id, 'akira', :ver, '{}', :sha, '[]', :reason, :uid, '2026-12-28 00:00:00')"
                    ),
                    {
                        "id": f"bad-{version}",
                        "app_row_id": app_row_id,
                        "ver": version,
                        "sha": sha,
                        "reason": reason,
                        "uid": user_id,
                    },
                )


def test_override_dual_layer_immutability_orm_and_triggers(
    migrated_engine: Engine,
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    with db_session_factory() as db:
        user, app = _seed_user_and_app(db)
        row = _make_override(user.id, app.id, version=1)
        db.add(row)
        db.commit()
        row_id = row.id

    # ORM blocks DELETE
    with db_session_factory() as db:
        loaded = db.get(AppConfigOverride, row_id)
        assert loaded is not None
        db.delete(loaded)
        with pytest.raises(OverrideImmutabilityError):
            db.flush()
        db.rollback()

    # ORM blocks mutating reason / overrides_json
    with db_session_factory() as db:
        loaded = db.get(AppConfigOverride, row_id)
        assert loaded is not None
        loaded.reason = "tampered"
        with pytest.raises(OverrideImmutabilityError):
            db.flush()
        db.rollback()

    # ORM allows NULL -> non-NULL superseded_at once
    with db_session_factory() as db:
        loaded = db.get(AppConfigOverride, row_id)
        assert loaded is not None
        loaded.superseded_at = datetime.now(timezone.utc)
        db.commit()

    # ORM blocks reverting or overwriting superseded_at
    with db_session_factory() as db:
        loaded = db.get(AppConfigOverride, row_id)
        assert loaded is not None
        loaded.superseded_at = None
        with pytest.raises(OverrideImmutabilityError):
            db.flush()
        db.rollback()

    with db_session_factory() as db:
        loaded = db.get(AppConfigOverride, row_id)
        assert loaded is not None
        loaded.superseded_at = datetime.now(timezone.utc)
        with pytest.raises(OverrideImmutabilityError):
            db.flush()
        db.rollback()

    # SQLite triggers block raw SQL DELETE, mutation, and re-superseding
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE app_config_overrides SET reason = 'hack' WHERE id = :id"),
                {"id": row_id},
            )
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE app_config_overrides SET superseded_at = NULL WHERE id = :id"),
                {"id": row_id},
            )
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM app_config_overrides WHERE id = :id"),
                {"id": row_id},
            )
