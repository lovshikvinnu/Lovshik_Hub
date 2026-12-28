"""CLI commands for Restic repository initialization and offline Layer 1 control-plane restore.

Plane-separation rule: must NEVER import ``docker``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
from typing import Any, TextIO
import uuid

from hub.agent.client import AgentClient, AgentClientError
from hub.agent.protocol import InitBackupRepoParams
from hub.audit.service import record_event
from hub.config.settings import Settings, get_settings
from hub.db.engine import create_db_engine, ensure_wal_mode, resolve_sqlite_db_path
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.session import create_session_factory

BACKUP_CLI_ACTOR_ID = "backup-cli"
_STAGE_ID_RE = re.compile(r"^stage-[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_CONFIRM_PHRASE = "hub-control-plane"


def _check_no_symlink_components(path: Path) -> None:
    abs_path = Path(os.path.abspath(str(path)))
    cur = Path(abs_path.anchor or "/")
    for part in abs_path.parts[1:]:
        cur = cur / part
        if not os.path.lexists(cur):
            break
        if stat.S_ISLNK(os.lstat(cur).st_mode):
            raise ValueError(f"Symlink component is forbidden: {cur}")


def _find_staged_file(stage_dir: Path, filename: str) -> Path | None:
    for root, dirs, files in os.walk(stage_dir, followlinks=False):
        root_path = Path(root)
        for d in list(dirs):
            if stat.S_ISLNK(os.lstat(root_path / d).st_mode):
                raise ValueError("Stage directory contains forbidden symlink directory.")
        for f in sorted(files):
            fp = root_path / f
            st = os.lstat(fp)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ValueError("Stage directory contains forbidden non-regular file.")
            if f == filename:
                return fp
    return None


def _check_sqlite_integrity(db_path: Path) -> bool:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA query_only = ON;")
        rows = conn.execute("PRAGMA integrity_check;").fetchall()
        return rows == [("ok",)]
    finally:
        conn.close()


def _check_live_db_not_busy(live_db: Path) -> None:
    if not live_db.exists():
        return
    conn = sqlite3.connect(str(live_db), timeout=0.5)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.rollback()
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            "Live database appears busy or locked. Stop hub-api before running restore-control-plane."
        ) from exc
    finally:
        conn.close()


def _copy_allowlisted_config_files(
    stage_dir: Path,
    *,
    config_dir: Path,
    dir_mode: int,
    file_mode: int,
) -> tuple[int, int]:
    """Restore allowlisted ``config/caddy/`` (non-staging) and ``config/secrets/*.enc.yaml``.

    NEVER deletes or overwrites private ``age`` keys or Restic password files.
    """
    caddy_restored = 0
    secrets_restored = 0
    stage_real = Path(os.path.realpath(str(stage_dir)))

    if os.path.lexists(config_dir):
        _check_no_symlink_components(config_dir)

    for root, dirs, files in os.walk(stage_dir, followlinks=False):
        root_path = Path(root)
        for d in list(dirs):
            if stat.S_ISLNK(os.lstat(root_path / d).st_mode):
                raise ValueError("Stage directory contains forbidden symlink directory.")
        for fname in sorted(files):
            fp = root_path / fname
            st = os.lstat(fp)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            freal = Path(os.path.realpath(str(fp)))
            if not freal.is_relative_to(stage_real):
                raise ValueError("Stage file escapes stage root.")
            rel = fp.relative_to(stage_dir).as_posix()

            # Match staged paths produced by restic preserving original config/ tree.
            target_path: Path | None = None
            if "/config/caddy/" in f"/{rel}":
                sub = f"/{rel}".split("/config/caddy/", 1)[1]
                if sub.startswith("staging/") or sub == "staging":
                    continue
                target_path = config_dir / "caddy" / sub
                caddy_restored += 1
            elif "/config/secrets/" in f"/{rel}" and fname.endswith(".enc.yaml"):
                target_path = config_dir / "secrets" / fname
                secrets_restored += 1

            if target_path is not None:
                _check_no_symlink_components(target_path)
                os.makedirs(target_path.parent, mode=dir_mode, exist_ok=True)
                os.chmod(target_path.parent, dir_mode)
                tmp_dst = target_path.parent / f".restore-{uuid.uuid4().hex[:8]}"
                try:
                    shutil.copy2(fp, tmp_dst)
                    os.chmod(tmp_dst, file_mode)
                    os.replace(tmp_dst, target_path)
                except Exception:
                    tmp_dst.unlink(missing_ok=True)
                    raise

    return caddy_restored, secrets_restored


def run_backup_init(
    *,
    confirm_init: bool,
    settings: Settings | None = None,
    agent_client: Any | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Initialize the configured local Restic repository via ``hub-agent``."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    if confirm_init is not True:
        print("Error: --confirm-init is required to initialize the Restic repository.", file=err)
        return 2

    active_settings = get_settings() if settings is None else settings
    client = AgentClient.from_settings(active_settings) if agent_client is None else agent_client
    try:
        res = client.init_backup_repo(
            InitBackupRepoParams(confirm_init=True),
            request_id=f"cli-init-{uuid.uuid4().hex[:12]}",
            actor_id=BACKUP_CLI_ACTOR_ID,
        )
    except AgentClientError as exc:
        print(f"Error: {exc.detail}", file=err)
        return 1
    except Exception as exc:
        print(f"Error: Repository initialization failed ({type(exc).__name__}).", file=err)
        return 1

    print(json.dumps(res, indent=2, sort_keys=True), file=out)
    return 0


def run_backup_restore_control_plane(
    *,
    stage_id: str,
    confirm: str,
    stopped_hub_api: bool,
    settings: Settings | None = None,
    config_dir: Path | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Perform an offline Layer 1 control-plane DB + allowlisted config cutover."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    if confirm != _CONFIRM_PHRASE:
        print(f"Error: --confirm must equal '{_CONFIRM_PHRASE}'.", file=err)
        return 2
    if not stopped_hub_api:
        print("Error: --i-stopped-hub-api is required before offline cutover.", file=err)
        return 2
    if not _STAGE_ID_RE.fullmatch(stage_id):
        print("Error: --stage-id must match ^stage-[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$.", file=err)
        return 2

    active_settings = get_settings() if settings is None else settings
    drill_dir = Path(os.path.abspath(str(active_settings.backup_restore_drill_dir)))
    stage_dir = drill_dir / stage_id
    target_config_dir = (
        Path(os.path.abspath(str(active_settings.caddy_base_config_path.parent.parent)))
        if config_dir is None
        else Path(os.path.abspath(str(config_dir)))
    )
    dir_mode = 0o750 if active_settings.env == "production" else 0o700
    file_mode = 0o640 if active_settings.env == "production" else 0o600

    try:
        _check_no_symlink_components(drill_dir)
        if not os.path.lexists(stage_dir):
            raise ValueError("Requested stage directory does not exist.")
        stage_st = os.lstat(stage_dir)
        if not stat.S_ISDIR(stage_st.st_mode):
            raise ValueError("Stage path must be a regular directory (not a symlink).")
        drill_real = Path(os.path.realpath(str(drill_dir)))
        stage_real = Path(os.path.realpath(str(stage_dir)))
        if not stage_real.is_relative_to(drill_real):
            raise ValueError("Stage directory escapes backup_restore_drill_dir.")

        staged_db = _find_staged_file(stage_dir, "hub.db")
        if staged_db is None:
            raise ValueError("Staged backup does not contain hub.db.")
        if not _check_sqlite_integrity(staged_db):
            raise ValueError("Staged hub.db failed PRAGMA integrity_check.")

        raw_db_url = active_settings.database_url
        if raw_db_url.startswith("sqlite:///"):
            raw_db_target = Path(raw_db_url.removeprefix("sqlite:///"))
            if raw_db_target.is_absolute():
                _check_no_symlink_components(raw_db_target)
                os.makedirs(raw_db_target.parent, mode=dir_mode, exist_ok=True)
                os.chmod(raw_db_target.parent, dir_mode)
        live_db = resolve_sqlite_db_path(active_settings.database_url)
        _check_no_symlink_components(live_db)
        if os.path.lexists(target_config_dir):
            _check_no_symlink_components(target_config_dir)
        _check_live_db_not_busy(live_db)

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        pre_backup_path = live_db.parent / f"{live_db.name}.pre-restore-{ts}"
        if os.path.lexists(live_db):
            shutil.copy2(live_db, pre_backup_path)
            for suffix in ("-wal", "-shm"):
                side = Path(f"{live_db}{suffix}")
                if os.path.lexists(side):
                    shutil.copy2(side, Path(f"{pre_backup_path}{suffix}"))

        # Atomic replacement in same directory, clearing stale WAL/SHM sidecars.
        tmp_db = live_db.parent / f".{live_db.name}.restore-{uuid.uuid4().hex[:8]}"
        try:
            shutil.copy2(staged_db, tmp_db)
            os.chmod(tmp_db, file_mode)
            for suffix in ("-wal", "-shm"):
                side = Path(f"{live_db}{suffix}")
                if os.path.lexists(side):
                    side.unlink()
            os.replace(tmp_db, live_db)
        except Exception:
            tmp_db.unlink(missing_ok=True)
            raise

        caddy_n, secrets_n = _copy_allowlisted_config_files(
            stage_dir,
            config_dir=target_config_dir,
            dir_mode=dir_mode,
            file_mode=file_mode,
        )

        if not _check_sqlite_integrity(live_db):
            raise RuntimeError("Replaced live hub.db failed post-cutover PRAGMA integrity_check.")

        audit_recorded = False
        try:
            engine = create_db_engine(active_settings.database_url)
            try:
                ensure_wal_mode(engine)
                sf = create_session_factory(engine)
                with sf() as db:
                    record_event(
                        db,
                        actor_type=AuditActorType.CLI,
                        actor_id=BACKUP_CLI_ACTOR_ID,
                        action="restore.succeeded",
                        target_type="control_plane",
                        target_id=stage_id,
                        outcome=AuditOutcome.SUCCESS,
                        details={
                            "mode": "control_plane_cutover",
                            "caddy_files_restored": caddy_n,
                            "enc_secret_files_restored": secrets_n,
                        },
                    )
                    db.commit()
                    audit_recorded = True
            finally:
                engine.dispose()
        except Exception:
            audit_recorded = False

        summary = {
            "ok": True,
            "stage_id": stage_id,
            "pre_restore_backup": pre_backup_path.name if os.path.lexists(pre_backup_path) else None,
            "integrity_check": "ok",
            "caddy_files_restored": caddy_n,
            "enc_secret_files_restored": secrets_n,
            "audit_recorded": audit_recorded,
        }
        print(json.dumps(summary, indent=2, sort_keys=True), file=out)
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=err)
        return 1
