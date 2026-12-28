"""Unit tests for M5-T3 CLI commands: backup init and offline restore-control-plane."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config

from hub.auth.service import bootstrap_admin
from hub.cli.backup import run_backup_init, run_backup_restore_control_plane
from hub.config.settings import Settings
from hub.db import create_db_engine, create_session_factory, ensure_wal_mode, reset_session_factory

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"


def _make_settings(tmp_path: Path) -> tuple[Settings, Path]:
    db_file = tmp_path / "live" / "hub.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()
    engine.dispose()
    reset_session_factory()

    settings = Settings(
        env="development",
        database_url=db_url,
        projects_root=tmp_path / "projects",
        cookie_secure=False,
        backup_staging_dir=tmp_path / "staging",
        backup_restore_drill_dir=tmp_path / "drills",
        restic_repository=tmp_path / "repo",
        restic_password_file=tmp_path / "keys" / "restic_pw",
        caddy_base_config_path=tmp_path / "config" / "caddy" / "Caddyfile",
        caddy_snippets_dir=tmp_path / "config" / "caddy",
    )
    return settings, db_file


def test_cli_backup_init_requires_confirm_and_succeeds(tmp_path: Path) -> None:
    settings, _ = _make_settings(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert run_backup_init(confirm_init=False, settings=settings, stdout=out, stderr=err) == 2
    assert "--confirm-init" in err.getvalue()

    class _FakeClient:
        def init_backup_repo(self, params, **_kw):
            assert params.confirm_init is True
            return {"backend": "local", "initialized": True, "already_initialized": False}

    out, err = io.StringIO(), io.StringIO()
    assert run_backup_init(confirm_init=True, settings=settings, agent_client=_FakeClient(), stdout=out, stderr=err) == 0
    assert json.loads(out.getvalue())["initialized"] is True


def test_cli_restore_control_plane_guards_and_cutover(tmp_path: Path) -> None:
    settings, live_db = _make_settings(tmp_path)
    cfg_dir = tmp_path / "config"
    keys_file = cfg_dir / "secrets" / "keys.txt"
    keys_file.parent.mkdir(parents=True, exist_ok=True)
    keys_file.write_text("AGE-SECRET-KEY-KEEP-ME", encoding="utf-8")

    # Missing confirm phrase / missing --i-stopped-hub-api rejected.
    err = io.StringIO()
    assert run_backup_restore_control_plane(stage_id="stage-1", confirm="wrong", stopped_hub_api=True, settings=settings, config_dir=cfg_dir, stderr=err) == 2
    err = io.StringIO()
    assert run_backup_restore_control_plane(stage_id="stage-1", confirm="hub-control-plane", stopped_hub_api=False, settings=settings, config_dir=cfg_dir, stderr=err) == 2

    # Symlink stage dir rejected before touching live DB.
    real_dir = tmp_path / "real_stage"
    real_dir.mkdir()
    settings.backup_restore_drill_dir.mkdir(parents=True, exist_ok=True)
    (settings.backup_restore_drill_dir / "stage-sym").symlink_to(real_dir)
    assert run_backup_restore_control_plane(stage_id="stage-sym", confirm="hub-control-plane", stopped_hub_api=True, settings=settings, config_dir=cfg_dir, stderr=io.StringIO()) == 1

    # Corrupt staged hub.db rejected before touching live DB.
    bad_stage = settings.backup_restore_drill_dir / "stage-bad"
    bad_stage.mkdir(parents=True)
    (bad_stage / "hub.db").write_bytes(b"not-a-sqlite-db")
    live_bytes_before = live_db.read_bytes()
    assert run_backup_restore_control_plane(stage_id="stage-bad", confirm="hub-control-plane", stopped_hub_api=True, settings=settings, config_dir=cfg_dir, stderr=io.StringIO()) == 1
    assert live_db.read_bytes() == live_bytes_before

    # Valid staged backup performs pre-restore backup, atomic swap, allowlisted config restore, keeps keys.txt!
    good_stage = settings.backup_restore_drill_dir / "stage-good1"
    good_stage.mkdir(parents=True)
    src = sqlite3.connect(str(live_db))
    dst = sqlite3.connect(str(good_stage / "hub.db"))
    src.backup(dst)
    dst.close()
    src.close()
    (good_stage / "config" / "caddy").mkdir(parents=True)
    (good_stage / "config" / "caddy" / "Caddyfile").write_text("restored-caddy", encoding="utf-8")
    (good_stage / "config" / "caddy" / "staging").mkdir(parents=True)
    (good_stage / "config" / "caddy" / "staging" / "skip.caddy").write_text("skip", encoding="utf-8")
    (good_stage / "config" / "secrets").mkdir(parents=True)
    (good_stage / "config" / "secrets" / "akira.enc.yaml").write_text("sops: restored", encoding="utf-8")

    out, err = io.StringIO(), io.StringIO()
    rc = run_backup_restore_control_plane(
        stage_id="stage-good1",
        confirm="hub-control-plane",
        stopped_hub_api=True,
        settings=settings,
        config_dir=cfg_dir,
        stdout=out,
        stderr=err,
    )
    assert rc == 0, err.getvalue()
    summary = json.loads(out.getvalue())
    assert summary["integrity_check"] == "ok"
    assert summary["caddy_files_restored"] == 1
    assert summary["enc_secret_files_restored"] == 1
    assert summary["audit_recorded"] is True
    assert (live_db.parent / summary["pre_restore_backup"]).exists()
    assert (cfg_dir / "caddy" / "Caddyfile").read_text(encoding="utf-8") == "restored-caddy"
    assert not (cfg_dir / "caddy" / "staging" / "skip.caddy").exists()
    assert (cfg_dir / "secrets" / "akira.enc.yaml").read_text(encoding="utf-8") == "sops: restored"
    assert keys_file.read_text(encoding="utf-8") == "AGE-SECRET-KEY-KEEP-ME"
    assert os.stat(live_db).st_size > 0

    # Symlinked target config_dir rejected before touching live DB.
    real_cfg2 = tmp_path / "real_cfg2"
    real_cfg2.mkdir()
    sym_cfg = tmp_path / "sym_cfg"
    sym_cfg.symlink_to(real_cfg2)
    before_sym = live_db.read_bytes()
    assert (
        run_backup_restore_control_plane(
            stage_id="stage-good1",
            confirm="hub-control-plane",
            stopped_hub_api=True,
            settings=settings,
            config_dir=sym_cfg,
            stderr=io.StringIO(),
        )
        == 1
    )
    assert live_db.read_bytes() == before_sym

    # Fresh missing live_db.parent directory works cleanly (fresh-host DR).
    fresh_db = tmp_path / "fresh_parent" / "hub.db"
    fresh_settings = settings.model_copy(update={"database_url": f"sqlite:///{fresh_db}"})
    fresh_cfg = tmp_path / "fresh_config"
    out_f, err_f = io.StringIO(), io.StringIO()
    rc_f = run_backup_restore_control_plane(
        stage_id="stage-good1",
        confirm="hub-control-plane",
        stopped_hub_api=True,
        settings=fresh_settings,
        config_dir=fresh_cfg,
        stdout=out_f,
        stderr=err_f,
    )
    assert rc_f == 0, err_f.getvalue()
    assert fresh_db.is_file()
    assert json.loads(out_f.getvalue())["integrity_check"] == "ok"
