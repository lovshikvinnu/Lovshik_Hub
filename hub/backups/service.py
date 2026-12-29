"""Control-plane M5 backup service, SQLite online snapshots, hook approvals, and coordinator.

Plane-separation rule: must NEVER import ``docker``.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import threading
import time
from typing import Any
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
import yaml

from hub.agent.backup_hooks import (
    AppBackupManifestSpec,
    HookValidationError,
    ValidatedPreBackupHook,
    canonicalize_hook_spec,
    compute_hook_spec_sha256,
    extract_backup_manifest_spec,
)
from hub.agent.client import (
    AgentClient,
    AgentClientError,
    AgentUnavailableError,
    map_agent_error_to_hub_api_error,
)
from hub.agent.protocol import (
    AgentErrorCode,
    CheckBackupRepoParams,
    InitBackupRepoParams,
    InspectStackParams,
    PruneBackupsParams,
    RestoreBackupParams,
    RunBackupParams,
    RunPreBackupHookParams,
    StopStackParams,
    SyncBackupOffsiteParams,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, decode_cursor, encode_cursor
from hub.audit.service import record_event, record_failure_event
from hub.backups.scheduler import compute_next_run_at
from hub.config.settings import Settings
from hub.db.engine import resolve_sqlite_db_path
from hub.db.models.app import App, AppActualState, AppDesiredState
from hub.db.models.app_operation_lock import AppLockOperation, AppOperationLock
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.backup import (
    BACKUP_SCHEDULER_ACTOR_ID,
    AppBackupHookApproval,
    Backup,
    BackupLayer,
    BackupRepoBackend,
    BackupSchedule,
    BackupScheduleLastStatus,
    BackupStatus,
    BackupTriggerType,
    RestoreJob,
    RestoreMode,
    RestoreStatus,
)
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.schemas.backups import (
    AppBackupHooksResponse,
    BackupHookApprovalResponse,
    BackupRepoStatusResponse,
    BackupScheduleCreateRequest,
    BackupScheduleUpdateRequest,
    BackupVolumeView,
    DeclaredPreBackupHookView,
    OffsiteRepoStatusResponse,
    RestoreRequest,
)
from hub.schemas.observability import BackupStatusSummaryResponse

logger = logging.getLogger(__name__)

_LOCK_TTL_SECONDS = 3600
_BACKUP_RUNNING_STATES = (BackupStatus.QUEUED.value, BackupStatus.RUNNING.value)
_RESTORE_RUNNING_STATES = (RestoreStatus.QUEUED.value, RestoreStatus.RUNNING.value)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _backup_modes(settings: Settings) -> tuple[int, int]:
    if settings.env == "production":
        return 0o750, 0o640
    return 0o700, 0o600


def _check_no_symlink_components(path: Path) -> None:
    abs_path = Path(os.path.abspath(str(path)))
    cur = Path(abs_path.anchor or "/")
    for part in abs_path.parts[1:]:
        cur = cur / part
        if not os.path.lexists(cur):
            break
        if stat.S_ISLNK(os.lstat(cur).st_mode):
            raise ValueError(f"Symlink component is forbidden: {cur}")


def cleanup_stale_staging_dirs(staging_dir: Path) -> int:
    """Remove leftover Layer 1 staging directories on startup without following symlinks."""
    if not os.path.lexists(staging_dir):
        return 0
    root_st = os.lstat(staging_dir)
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        logger.warning("Refusing to sweep non-directory or symlinked backup staging root.")
        return 0

    removed = 0
    for entry in os.scandir(staging_dir):
        entry_path = Path(entry.path)
        try:
            st = os.lstat(entry_path)
            if stat.S_ISLNK(st.st_mode) or stat.S_ISREG(st.st_mode):
                entry_path.unlink(missing_ok=True)
                removed += 1
            elif stat.S_ISDIR(st.st_mode):
                shutil.rmtree(entry_path, ignore_errors=True)
                removed += 1
        except OSError:
            logger.warning("Failed to remove stale staging entry %s.", entry.name)
    return removed


def _stage_layer1_snapshot(
    settings: Settings,
    *,
    backup_id: str,
    app_ids: list[str],
    restic_version: str | None = None,
) -> Path:
    """Create a consistent SQLite online backup + secret-free manifest.json in staging."""
    dir_mode, file_mode = _backup_modes(settings)
    staging_dir = Path(os.path.abspath(str(settings.backup_staging_dir)))
    _check_no_symlink_components(staging_dir)
    os.makedirs(staging_dir, mode=dir_mode, exist_ok=True)
    os.chmod(staging_dir, dir_mode)

    staged_dir = staging_dir / backup_id
    os.makedirs(staged_dir, mode=dir_mode, exist_ok=False)
    os.chmod(staged_dir, dir_mode)

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        live_db = resolve_sqlite_db_path(settings.database_url)
        dst_db = staged_dir / "hub.db"
        src_conn = sqlite3.connect(str(live_db), timeout=30.0)
        src_conn.execute("PRAGMA query_only = ON;")
        dst_conn = sqlite3.connect(str(dst_db), timeout=30.0)
        src_conn.backup(dst_conn)

        qc = dst_conn.execute("PRAGMA quick_check;").fetchall()
        if qc != [("ok",)]:
            raise RuntimeError("Staged SQLite snapshot failed PRAGMA quick_check.")

        alembic_rev: str | None = None
        try:
            row = dst_conn.execute("SELECT version_num FROM alembic_version LIMIT 1;").fetchone()
            if row and isinstance(row[0], str):
                alembic_rev = row[0]
        except sqlite3.OperationalError:
            alembic_rev = None

        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None

        manifest = {
            "backup_id": backup_id,
            "alembic_revision": alembic_rev,
            "created_at_utc": _utcnow().isoformat().replace("+00:00", "Z"),
            "app_ids": sorted(app_ids),
            "restic_version": restic_version,
        }
        manifest_path = staged_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        os.chmod(dst_db, file_mode)
        os.chmod(manifest_path, file_mode)
        return staged_dir
    except Exception:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise


def _verify_layer1_restored_dir(
    settings: Settings,
    *,
    restored_rel_dir: str,
    cleanup_after: bool,
) -> dict[str, Any]:
    """Verify Layer 1 restored ``hub.db`` integrity + ``manifest.json`` without symlinks."""
    drill_root = Path(os.path.abspath(str(settings.backup_restore_drill_dir)))
    target_dir = drill_root / restored_rel_dir
    try:
        _check_no_symlink_components(drill_root)
        if not os.path.lexists(target_dir):
            raise RuntimeError("Restored Layer 1 directory is missing.")
        t_st = os.lstat(target_dir)
        if not stat.S_ISDIR(t_st.st_mode):
            raise RuntimeError("Restored Layer 1 path is not a regular directory.")
        drill_real = Path(os.path.realpath(str(drill_root)))
        target_real = Path(os.path.realpath(str(target_dir)))
        if not target_real.is_relative_to(drill_real):
            raise RuntimeError("Restored Layer 1 directory escapes restore drill root.")

        hub_db_path: Path | None = None
        manifest_path: Path | None = None
        enc_yaml_count = 0
        files_count = 0
        for root, dirs, files in os.walk(target_dir, followlinks=False):
            root_path = Path(root)
            for d in dirs:
                if stat.S_ISLNK(os.lstat(root_path / d).st_mode):
                    raise RuntimeError("Restored directory contains forbidden symlink directory.")
            for f in sorted(files):
                fp = root_path / f
                st = os.lstat(fp)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    raise RuntimeError("Restored directory contains forbidden non-regular file.")
                freal = Path(os.path.realpath(str(fp)))
                if not freal.is_relative_to(target_real):
                    raise RuntimeError("Restored file escapes target directory.")
                files_count += 1
                if f == "hub.db" and hub_db_path is None:
                    hub_db_path = fp
                elif f == "manifest.json" and manifest_path is None:
                    manifest_path = fp
                elif f.endswith(".enc.yaml"):
                    enc_yaml_count += 1

        if hub_db_path is None:
            raise RuntimeError("Restored Layer 1 backup is missing hub.db.")
        if manifest_path is None:
            raise RuntimeError("Restored Layer 1 backup is missing manifest.json.")

        conn = sqlite3.connect(str(hub_db_path), timeout=10.0)
        try:
            conn.execute("PRAGMA query_only = ON;")
            rows = conn.execute("PRAGMA integrity_check;").fetchall()
            if rows != [("ok",)]:
                raise RuntimeError("Restored hub.db failed PRAGMA integrity_check.")
            alembic_rev: str | None = None
            try:
                rev_row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1;").fetchone()
                if rev_row and isinstance(rev_row[0], str):
                    alembic_rev = rev_row[0]
            except sqlite3.OperationalError:
                alembic_rev = None
        finally:
            conn.close()

        manifest_obj = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest_obj, dict):
            raise RuntimeError("Restored manifest.json is not a JSON object.")

        return {
            "integrity_check": "ok",
            "manifest_valid": True,
            "alembic_revision": alembic_rev,
            "enc_yaml_count": enc_yaml_count,
            "files_count": files_count,
            "restored_rel_dir": None if cleanup_after else restored_rel_dir,
        }
    finally:
        if cleanup_after and os.path.lexists(target_dir):
            st = os.lstat(target_dir)
            if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                shutil.rmtree(target_dir, ignore_errors=True)


def _get_live_app(db: OrmSession, app_id: str) -> App:
    app_row = db.scalars(
        select(App).where(
            App.app_id == app_id,
            App.unregistered_at.is_(None),
            App.purged_at.is_(None),
        )
    ).first()
    if app_row is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested application was not found.")
    return app_row


def _parse_manifest_backup_spec(
    app_row: App,
    settings: Settings,
) -> tuple[AppBackupManifestSpec | None, str | None]:
    try:
        parsed = yaml.safe_load(app_row.manifest_yaml)
        if not isinstance(parsed, dict):
            return None, "App manifest YAML is not a mapping."
        spec = extract_backup_manifest_spec(
            parsed,
            max_timeout_s=settings.backup_hook_timeout_max_s,
        )
        return spec, None
    except HookValidationError as exc:
        return None, str(exc)
    except yaml.YAMLError:
        return None, "App manifest YAML could not be parsed."


def _get_active_hook_approval(
    db: OrmSession,
    *,
    app_row_id: str,
    service: str,
) -> AppBackupHookApproval | None:
    return db.scalars(
        select(AppBackupHookApproval).where(
            AppBackupHookApproval.app_row_id == app_row_id,
            AppBackupHookApproval.service == service,
            AppBackupHookApproval.revoked_at.is_(None),
        )
    ).first()


def get_app_backup_hooks(
    db: OrmSession,
    *,
    app_id: str,
    settings: Settings,
) -> AppBackupHooksResponse:
    """Return declared backup volumes, Tier-1 hook spec, active approval, and drift status."""
    app_row = _get_live_app(db, app_id)
    spec, err = _parse_manifest_backup_spec(app_row, settings)
    backup_vols: list[BackupVolumeView] = []
    strategy: str | None = None
    hook_view: DeclaredPreBackupHookView | None = None
    active_approval: AppBackupHookApproval | None = None
    drift_detected = False

    if spec is not None:
        backup_vols = [
            BackupVolumeView(volume=v.volume, mount_path=v.mount_path)
            for v in spec.backup_volumes
        ]
        strategy = spec.strategy
        if spec.pre_backup_hook is not None:
            hk = spec.pre_backup_hook
            sha = compute_hook_spec_sha256(hk)
            hook_view = DeclaredPreBackupHookView(
                service=hk.service,
                executable=hk.executable,
                args=list(hk.args),
                timeout_s=hk.timeout_s,
                working_dir=hk.working_dir,
                hook_spec_sha256=sha,
                allowlisted=True,
            )
            active_approval = _get_active_hook_approval(
                db,
                app_row_id=app_row.id,
                service=hk.service,
            )
            if active_approval is not None and active_approval.hook_spec_sha256 != sha:
                drift_detected = True
    else:
        # Still surface any active approval so admin can see/revoke drifted hooks.
        active_approval = db.scalars(
            select(AppBackupHookApproval).where(
                AppBackupHookApproval.app_row_id == app_row.id,
                AppBackupHookApproval.revoked_at.is_(None),
            )
        ).first()
        if active_approval is not None:
            drift_detected = True

    return AppBackupHooksResponse(
        app_id=app_row.app_id,
        backup_volumes=backup_vols,
        strategy=strategy,
        pre_backup_hook=hook_view,
        hook_validation_error=err,
        active_approval=(
            BackupHookApprovalResponse.from_model(active_approval)
            if active_approval is not None
            else None
        ),
        drift_detected=drift_detected,
    )


def approve_app_backup_hook(
    db: OrmSession,
    *,
    app_id: str,
    expected_sha256: str,
    reason: str,
    actor_user: User | Any,
    settings: Settings,
    request_id: str | None,
    source_ip: str | None,
) -> AppBackupHookApproval:
    """Validate and approve the current manifest ``pre_backup_hook`` matching ``expected_sha256``."""
    app_row = _get_live_app(db, app_id)
    spec, err = _parse_manifest_backup_spec(app_row, settings)
    if err is not None:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, err)
    assert spec is not None
    if spec.pre_backup_hook is None:
        raise HubAPIError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Application manifest does not declare a pre_backup_hook.",
        )

    hk = spec.pre_backup_hook
    computed_sha = compute_hook_spec_sha256(hk)
    if expected_sha256.strip().lower() != computed_sha:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Hook specification SHA-256 has changed; refresh and re-review before approving.",
        )

    now = _utcnow()
    existing = _get_active_hook_approval(db, app_row_id=app_row.id, service=hk.service)
    if existing is not None:
        if existing.hook_spec_sha256 == computed_sha:
            return existing
        existing.revoked_at = now
        existing.revoked_by_user_id = actor_user.id
        db.flush()

    approval = AppBackupHookApproval(
        app_row_id=app_row.id,
        app_id=app_row.app_id,
        service=hk.service,
        manifest_version=app_row.manifest_version,
        hook_spec_json=canonicalize_hook_spec(hk),
        hook_spec_sha256=computed_sha,
        approved_by_user_id=actor_user.id,
        reason=reason,
        approved_at=now,
    )
    db.add(approval)
    db.flush()
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="backup.hook.approved",
        target_type="backup_hook",
        target_id=approval.id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "app_id": app_row.app_id,
            "service": hk.service,
            "hook_spec_sha256": computed_sha,
        },
    )
    db.commit()
    db.refresh(approval)
    return approval


def revoke_app_backup_hook(
    db: OrmSession,
    *,
    app_id: str,
    approval_id: str,
    actor_user: User | Any,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Revoke an active hook approval once without deleting historical provenance."""
    app_row = _get_live_app(db, app_id)
    approval = db.scalars(
        select(AppBackupHookApproval).where(
            AppBackupHookApproval.id == approval_id,
            AppBackupHookApproval.app_row_id == app_row.id,
        )
    ).first()
    if approval is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Backup hook approval was not found.")
    if approval.revoked_at is not None:
        return

    approval.revoked_at = _utcnow()
    approval.revoked_by_user_id = actor_user.id
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="backup.hook.revoked",
        target_type="backup_hook",
        target_id=approval.id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "app_id": app_row.app_id,
            "service": approval.service,
        },
    )
    db.commit()


def reconcile_interrupted_jobs(session_factory: sessionmaker[OrmSession]) -> tuple[int, int]:
    """Transition orphaned queued/running backups and restore jobs to failed on startup."""
    now = _utcnow()
    bkp_count = 0
    rst_count = 0
    with session_factory() as db:
        for bkp in db.scalars(
            select(Backup).where(Backup.status.in_(_BACKUP_RUNNING_STATES))
        ).all():
            bkp.status = BackupStatus.FAILED.value
            bkp.error_code = "agent_error"
            bkp.error_summary = "Interrupted by hub-api restart."
            bkp.completed_at = now
            bkp_count += 1
        for rst in db.scalars(
            select(RestoreJob).where(RestoreJob.status.in_(_RESTORE_RUNNING_STATES))
        ).all():
            rst.status = RestoreStatus.FAILED.value
            rst.error_code = "agent_error"
            rst.error_summary = "Interrupted by hub-api restart."
            rst.completed_at = now
            rst_count += 1
        if bkp_count or rst_count:
            db.commit()
    return bkp_count, rst_count


def get_cached_backup_summary(db: OrmSession, settings: Settings) -> BackupStatusSummaryResponse:
    """Compute backup summary strictly from SQLite (zero live restic subprocess calls)."""
    since_24h = _utcnow() - timedelta(hours=24)
    last_ok = db.scalar(
        select(func.max(Backup.completed_at)).where(Backup.status == BackupStatus.SUCCEEDED.value)
    )
    last_l1 = db.scalar(
        select(func.max(Backup.completed_at)).where(
            Backup.status == BackupStatus.SUCCEEDED.value,
            Backup.layer == BackupLayer.LAYER1.value,
        )
    )
    last_l2 = db.scalar(
        select(func.max(Backup.completed_at)).where(
            Backup.status == BackupStatus.SUCCEEDED.value,
            Backup.layer == BackupLayer.LAYER2.value,
        )
    )
    last_fail = db.scalar(
        select(func.max(Backup.completed_at)).where(Backup.status == BackupStatus.FAILED.value)
    )
    last_ver = db.scalar(
        select(func.max(Backup.last_verified_at)).where(Backup.last_verified_at.is_not(None))
    )
    total_ok = int(
        db.scalar(
            select(func.count(Backup.id)).where(Backup.status == BackupStatus.SUCCEEDED.value)
        )
        or 0
    )
    failed_24h = int(
        db.scalar(
            select(func.count(Backup.id)).where(
                Backup.status == BackupStatus.FAILED.value,
                Backup.created_at >= since_24h,
            )
        )
        or 0
    )
    return BackupStatusSummaryResponse(
        last_succeeded_at=last_ok,
        last_layer1_succeeded_at=last_l1,
        last_layer2_succeeded_at=last_l2,
        last_failed_at=last_fail,
        last_verified_at=last_ver,
        total_succeeded=total_ok,
        failed_24h=failed_24h,
        scheduler_enabled=bool(settings.backup_scheduler_enabled),
    )


def _acquire_app_lock(
    db: OrmSession,
    *,
    app_row_id: str,
    operation: AppLockOperation,
    owner_request_id: str,
) -> None:
    now = _utcnow()
    existing = db.get(AppOperationLock, app_row_id)
    if existing is not None:
        if existing.expires_at > now:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                f"Another operation ({existing.operation}) is currently active for this application.",
            )
        db.delete(existing)
        db.flush()
    db.add(
        AppOperationLock(
            app_row_id=app_row_id,
            operation=operation.value,
            owner_request_id=owner_request_id,
            acquired_at=now,
            expires_at=now + timedelta(seconds=_LOCK_TTL_SECONDS),
        )
    )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Another operation is currently active for this application.",
        ) from exc


def _release_app_lock(
    session_factory: sessionmaker[OrmSession],
    *,
    app_row_id: str,
    owner_request_id: str,
) -> None:
    try:
        with session_factory() as db:
            lock = db.get(AppOperationLock, app_row_id)
            if lock is not None and lock.owner_request_id == owner_request_id:
                db.delete(lock)
                db.commit()
    except Exception:
        logger.exception("Failed to release app_operation_lock (app_row_id=%s).", app_row_id)


def _resolve_hook_approval_or_deny(
    *,
    db: OrmSession,
    session_factory: sessionmaker[OrmSession],
    app_row: App,
    settings: Settings,
    actor_type: AuditActorType,
    actor_id: str,
    request_id: str | None,
    source_ip: str | None,
) -> tuple[AppBackupManifestSpec, AppBackupHookApproval | None, str | None]:
    """Validate manifest backup spec and fail closed on missing/drifted hook approval."""
    spec, err = _parse_manifest_backup_spec(app_row, settings)
    if err is not None or spec is None:
        record_failure_event(
            session_factory=session_factory,
            actor_type=actor_type,
            actor_id=actor_id,
            action="backup.hook.denied",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.DENIED,
            request_id=request_id,
            source_ip=source_ip,
            details={"app_id": app_row.app_id, "reason": "hook_validation_failed"},
        )
        return (
            AppBackupManifestSpec(backup_volumes=(), strategy=None, pre_backup_hook=None),
            None,
            err or "Invalid backup manifest specification.",
        )
    if spec.pre_backup_hook is None:
        return spec, None, None

    hk = spec.pre_backup_hook
    sha = compute_hook_spec_sha256(hk)
    approval = _get_active_hook_approval(db, app_row_id=app_row.id, service=hk.service)
    if approval is None:
        record_failure_event(
            session_factory=session_factory,
            actor_type=actor_type,
            actor_id=actor_id,
            action="backup.hook.denied",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.DENIED,
            request_id=request_id,
            source_ip=source_ip,
            details={"app_id": app_row.app_id, "service": hk.service, "reason": "approval_missing"},
        )
        return spec, None, "approval_missing"
    if approval.hook_spec_sha256 != sha:
        record_failure_event(
            session_factory=session_factory,
            actor_type=actor_type,
            actor_id=actor_id,
            action="backup.hook.denied",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.DENIED,
            request_id=request_id,
            source_ip=source_ip,
            details={"app_id": app_row.app_id, "service": hk.service, "reason": "hash_drift"},
        )
        return spec, None, "hash_drift"
    return spec, approval, None


class BackupCoordinator:
    """Single-worker async backup/check/prune/restore orchestrator with cached repo status."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[OrmSession],
        settings: Settings,
        agent_client_provider: Callable[[], Any],
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._agent_client_provider = agent_client_provider
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="hub-backup-worker",
        )
        self._state_lock = threading.Lock()
        self._check_running = False
        self._prune_running = False
        self._last_check_at: datetime | None = None
        self._last_check_ok: bool | None = None
        self._last_check_subset: str | None = None
        self._last_check_errors_found: bool | None = None
        self._last_check_summary: str | None = None
        self._last_prune_at: datetime | None = None
        self._last_prune_dry_run: bool | None = None
        self._last_prune_ok: bool | None = None
        self._last_prune_kept_count: int | None = None
        self._last_prune_removed_count: int | None = None
        self._last_prune_summary: str | None = None
        # M7 S3 offsite cached state (never holds credentials or filesystem paths).
        self._offsite_sync_running = False
        self._offsite_check_running = False
        self._offsite_prune_running = False
        self._last_offsite_sync_at: datetime | None = None
        self._last_offsite_sync_ok: bool | None = None
        self._last_offsite_copied_count: int | None = None
        self._last_offsite_skipped_count: int | None = None
        self._last_offsite_sync_summary: str | None = None
        self._last_offsite_check_at: datetime | None = None
        self._last_offsite_check_ok: bool | None = None
        self._last_offsite_check_subset: str | None = None
        self._last_offsite_check_errors_found: bool | None = None
        self._last_offsite_check_summary: str | None = None
        self._last_offsite_prune_at: datetime | None = None
        self._last_offsite_prune_dry_run: bool | None = None
        self._last_offsite_prune_ok: bool | None = None
        self._last_offsite_prune_kept_count: int | None = None
        self._last_offsite_prune_removed_count: int | None = None
        self._last_offsite_prune_summary: str | None = None

    def shutdown(self, *, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=False)

    def _agent(self) -> Any:
        client = self._agent_client_provider()
        if client is None:
            return AgentClient.from_settings(self._settings)
        return client

    def _build_offsite_fields(self, probe_offsite: dict[str, Any] | None) -> tuple[OffsiteRepoStatusResponse, dict[str, Any]]:
        po = probe_offsite if isinstance(probe_offsite, dict) else {}
        enabled = bool(self._settings.s3_offsite_enabled or po.get("enabled", False))
        custody_ok = bool(po.get("credentials_custody_ok", False))
        custody_err = po.get("credentials_custody_error")
        repo_init = bool(po.get("repo_initialized", False))
        endpoint_host = po.get("endpoint_host")
        with self._state_lock:
            offsite_resp = OffsiteRepoStatusResponse(
                enabled=enabled,
                auto_copy=bool(self._settings.s3_auto_copy),
                credentials_custody_ok=custody_ok,
                credentials_custody_error=str(custody_err) if custody_err else None,
                repo_initialized=repo_init,
                endpoint_host=str(endpoint_host) if endpoint_host else None,
                sync_running=self._offsite_sync_running,
                check_running=self._offsite_check_running,
                prune_running=self._offsite_prune_running,
                last_sync_at=self._last_offsite_sync_at,
                last_sync_ok=self._last_offsite_sync_ok,
                last_copied_count=self._last_offsite_copied_count,
                last_skipped_count=self._last_offsite_skipped_count,
                last_sync_summary=self._last_offsite_sync_summary,
                last_check_at=self._last_offsite_check_at,
                last_check_ok=self._last_offsite_check_ok,
                last_check_subset=self._last_offsite_check_subset,
                last_check_errors_found=self._last_offsite_check_errors_found,
                last_check_summary=self._last_offsite_check_summary,
                last_prune_at=self._last_offsite_prune_at,
                last_prune_dry_run=self._last_offsite_prune_dry_run,
                last_prune_ok=self._last_offsite_prune_ok,
                last_prune_kept_count=self._last_offsite_prune_kept_count,
                last_prune_removed_count=self._last_offsite_prune_removed_count,
                last_prune_summary=self._last_offsite_prune_summary,
            )
            flat = {
                "offsite": offsite_resp,
                "offsite_enabled": enabled,
                "offsite_credentials_custody_ok": custody_ok,
                "offsite_credentials_custody_error": offsite_resp.credentials_custody_error,
                "offsite_repo_initialized": repo_init,
                "offsite_endpoint_host": offsite_resp.endpoint_host,
                "offsite_sync_running": offsite_resp.sync_running,
                "last_offsite_sync_at": offsite_resp.last_sync_at,
                "last_offsite_sync_ok": offsite_resp.last_sync_ok,
                "last_offsite_copied_count": offsite_resp.last_copied_count,
                "last_offsite_skipped_count": offsite_resp.last_skipped_count,
                "last_offsite_sync_summary": offsite_resp.last_sync_summary,
                "last_offsite_check_at": offsite_resp.last_check_at,
                "last_offsite_check_ok": offsite_resp.last_check_ok,
                "last_offsite_check_subset": offsite_resp.last_check_subset,
                "last_offsite_check_errors_found": offsite_resp.last_check_errors_found,
                "last_offsite_check_summary": offsite_resp.last_check_summary,
                "last_offsite_prune_at": offsite_resp.last_prune_at,
                "last_offsite_prune_dry_run": offsite_resp.last_prune_dry_run,
                "last_offsite_prune_ok": offsite_resp.last_prune_ok,
                "last_offsite_prune_kept_count": offsite_resp.last_prune_kept_count,
                "last_offsite_prune_removed_count": offsite_resp.last_prune_removed_count,
                "last_offsite_prune_summary": offsite_resp.last_prune_summary,
            }
        return offsite_resp, flat

    def get_status(
        self,
        db: OrmSession,
        *,
        request_id: str | None,
        actor_id: str,
    ) -> BackupRepoStatusResponse:
        summary = get_cached_backup_summary(db, self._settings)
        with self._state_lock:
            cache = {
                "check_running": self._check_running,
                "prune_running": self._prune_running,
                "last_check_at": self._last_check_at,
                "last_check_ok": self._last_check_ok,
                "last_check_subset": self._last_check_subset,
                "last_check_errors_found": self._last_check_errors_found,
                "last_check_summary": self._last_check_summary,
                "last_prune_at": self._last_prune_at,
                "last_prune_dry_run": self._last_prune_dry_run,
                "last_prune_ok": self._last_prune_ok,
                "last_prune_kept_count": self._last_prune_kept_count,
                "last_prune_removed_count": self._last_prune_removed_count,
                "last_prune_summary": self._last_prune_summary,
            }
        try:
            probe = self._agent().get_backup_repo_status(
                request_id=request_id or f"bkp-st-{uuid.uuid4().hex[:8]}",
                actor_id=actor_id,
            )
            _off_resp, off_flat = self._build_offsite_fields(probe.get("offsite"))
            return BackupRepoStatusResponse(
                agent_reachable=True,
                backend=str(probe.get("backend", "local")),
                restic_available=bool(probe.get("restic_available", False)),
                restic_version=probe.get("restic_version"),
                password_custody_ok=bool(probe.get("password_custody_ok", False)),
                password_custody_error=probe.get("password_custody_error"),
                repo_initialized=bool(probe.get("repo_initialized", False)),
                repo_busy=bool(probe.get("repo_busy", False)),
                free_bytes_ok=bool(probe.get("free_bytes_ok", False)),
                free_bytes=int(probe.get("free_bytes") or 0),
                scheduler_enabled=summary.scheduler_enabled,
                last_succeeded_at=summary.last_succeeded_at,
                last_layer1_succeeded_at=summary.last_layer1_succeeded_at,
                last_layer2_succeeded_at=summary.last_layer2_succeeded_at,
                last_failed_at=summary.last_failed_at,
                last_verified_at=summary.last_verified_at,
                total_succeeded=summary.total_succeeded,
                failed_24h=summary.failed_24h,
                **cache,
                **off_flat,
            )
        except Exception:
            _off_resp, off_flat = self._build_offsite_fields(None)
            return BackupRepoStatusResponse(
                agent_reachable=False,
                scheduler_enabled=summary.scheduler_enabled,
                last_succeeded_at=summary.last_succeeded_at,
                last_layer1_succeeded_at=summary.last_layer1_succeeded_at,
                last_layer2_succeeded_at=summary.last_layer2_succeeded_at,
                last_failed_at=summary.last_failed_at,
                last_verified_at=summary.last_verified_at,
                total_succeeded=summary.total_succeeded,
                failed_24h=summary.failed_24h,
                **cache,
                **off_flat,
            )

    def init_repo(
        self,
        db: OrmSession,
        *,
        confirm_init: bool,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> dict[str, Any]:
        if confirm_init is not True:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "confirm_init=True is required.")
        try:
            res = self._agent().init_backup_repo(
                InitBackupRepoParams(confirm_init=True, repo_backend="local"),
                request_id=request_id or f"bkp-init-{uuid.uuid4().hex[:8]}",
                actor_id=actor_user.id,
            )
        except AgentClientError as exc:
            raise map_agent_error_to_hub_api_error(exc) from exc
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="backup.repo.initialized",
            target_type="backup_repo",
            target_id="local",
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "backend": res.get("backend", "local"),
                "already_initialized": bool(res.get("already_initialized", False)),
            },
        )
        db.commit()
        return res

    def init_offsite_repo(
        self,
        db: OrmSession,
        *,
        confirm_init: bool,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> dict[str, Any]:
        if confirm_init is not True:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "confirm_init=True is required.")
        if not self._settings.s3_offsite_enabled:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "S3 offsite backups are not enabled (HUB_S3_OFFSITE_ENABLED=false).",
            )
        try:
            res = self._agent().init_backup_repo(
                InitBackupRepoParams(confirm_init=True, repo_backend="s3"),
                request_id=request_id or f"bkp-s3-init-{uuid.uuid4().hex[:8]}",
                actor_id=actor_user.id,
            )
        except AgentClientError as exc:
            raise map_agent_error_to_hub_api_error(exc) from exc
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="backup.offsite.initialized",
            target_type="backup_repo",
            target_id="s3",
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "backend": "s3",
                "already_initialized": bool(res.get("already_initialized", False)),
            },
        )
        db.commit()
        return res

    # --- Queries ---

    def list_backups(
        self,
        db: OrmSession,
        *,
        limit: int = DEFAULT_PAGE_LIMIT,
        cursor: str | None = None,
        layer: str | None = None,
        app_id: str | None = None,
        status: str | None = None,
        trigger_type: str | None = None,
        group_id: str | None = None,
        repo_backend: str | None = None,
    ) -> tuple[list[Backup], str | None, bool]:
        if isinstance(limit, bool) or limit < 1 or limit > MAX_PAGE_LIMIT:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid page limit.")
        stmt = select(Backup)
        if layer is not None:
            stmt = stmt.where(Backup.layer == layer)
        if app_id is not None:
            stmt = stmt.where(Backup.app_id == app_id)
        if status is not None:
            stmt = stmt.where(Backup.status == status)
        if trigger_type is not None:
            stmt = stmt.where(Backup.trigger_type == trigger_type)
        if group_id is not None:
            stmt = stmt.where(Backup.group_id == group_id)
        if repo_backend is not None:
            if repo_backend not in (BackupRepoBackend.LOCAL.value, BackupRepoBackend.S3.value):
                raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid repo_backend filter.")
            stmt = stmt.where(Backup.repo_backend == repo_backend)
        if cursor is not None:
            dec = decode_cursor(cursor)
            stmt = stmt.where(
                or_(
                    Backup.created_at < dec.created_at,
                    (Backup.created_at == dec.created_at) & (Backup.id < dec.id),
                )
            )
        rows = list(
            db.scalars(
                stmt.order_by(Backup.created_at.desc(), Backup.id.desc()).limit(limit + 1)
            ).all()
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
        return page, next_cursor, has_more

    def get_backup(self, db: OrmSession, backup_id: str) -> Backup:
        row = db.get(Backup, backup_id)
        if row is None:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested backup was not found.")
        return row

    def list_restores(
        self,
        db: OrmSession,
        *,
        limit: int = DEFAULT_PAGE_LIMIT,
        cursor: str | None = None,
        backup_id: str | None = None,
        app_id: str | None = None,
        mode: str | None = None,
        status: str | None = None,
    ) -> tuple[list[RestoreJob], str | None, bool]:
        if isinstance(limit, bool) or limit < 1 or limit > MAX_PAGE_LIMIT:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid page limit.")
        stmt = select(RestoreJob)
        if backup_id is not None:
            stmt = stmt.where(RestoreJob.backup_id == backup_id)
        if app_id is not None:
            stmt = stmt.where(RestoreJob.app_id == app_id)
        if mode is not None:
            stmt = stmt.where(RestoreJob.mode == mode)
        if status is not None:
            stmt = stmt.where(RestoreJob.status == status)
        if cursor is not None:
            dec = decode_cursor(cursor)
            stmt = stmt.where(
                or_(
                    RestoreJob.created_at < dec.created_at,
                    (RestoreJob.created_at == dec.created_at) & (RestoreJob.id < dec.id),
                )
            )
        rows = list(
            db.scalars(
                stmt.order_by(RestoreJob.created_at.desc(), RestoreJob.id.desc()).limit(limit + 1)
            ).all()
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
        return page, next_cursor, has_more

    def get_restore(self, db: OrmSession, restore_job_id: str) -> RestoreJob:
        row = db.get(RestoreJob, restore_job_id)
        if row is None:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested restore job was not found.")
        return row

    # --- Backup Execution ---

    def _execute_layer1_backup(
        self,
        *,
        backup_id: str,
        tags: list[str],
        actor_type: AuditActorType,
        actor_id: str,
        request_id: str | None,
        source_ip: str | None,
    ) -> bool:
        started_mono = time.monotonic()
        with self._session_factory() as db:
            bkp = db.get(Backup, backup_id)
            if bkp is None:
                return False
            bkp.status = BackupStatus.RUNNING.value
            bkp.started_at = _utcnow()
            app_ids = list(
                db.scalars(
                    select(App.app_id).where(
                        App.unregistered_at.is_(None),
                        App.purged_at.is_(None),
                    )
                ).all()
            )
            record_event(
                db,
                actor_type=actor_type,
                actor_id=actor_id,
                action="backup.started",
                target_type="backup",
                target_id=backup_id,
                outcome=AuditOutcome.SUCCESS,
                request_id=request_id,
                source_ip=source_ip,
                details={"layer": "layer1"},
            )
            db.commit()

        staged_dir: Path | None = None
        try:
            staged_dir = _stage_layer1_snapshot(
                self._settings,
                backup_id=backup_id,
                app_ids=app_ids,
            )
            res = self._agent().run_backup(
                RunBackupParams(
                    backup_id=backup_id,
                    layer="layer1",
                    staging_subdir=backup_id,
                    tags=tags,
                    consistency_mode="sqlite_backup_api",
                ),
                request_id=request_id or f"bkp-{backup_id[:12]}",
                actor_id=actor_id,
                timeout_seconds=float(self._settings.backup_cmd_timeout_s),
            )
            with self._session_factory() as db:
                bkp = db.get(Backup, backup_id)
                if bkp is not None:
                    bkp.status = BackupStatus.SUCCEEDED.value
                    bkp.restic_snapshot_id = str(res["snapshot_id"])
                    bkp.size_bytes = int(res.get("size_bytes") or 0)
                    bkp.files_count = int(res.get("files_count") or 0)
                    bkp.duration_ms = int((time.monotonic() - started_mono) * 1000)
                    bkp.included_targets_json = json.dumps(list(res.get("included_targets") or []))
                    bkp.completed_at = _utcnow()
                    record_event(
                        db,
                        actor_type=actor_type,
                        actor_id=actor_id,
                        action="backup.succeeded",
                        target_type="backup",
                        target_id=backup_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={
                            "layer": "layer1",
                            "snapshot_id": bkp.restic_snapshot_id,
                            "size_bytes": bkp.size_bytes,
                        },
                    )
                    db.commit()
            return True
        except Exception as exc:
            err_code = exc.code.value.lower() if isinstance(exc, AgentClientError) else "internal_error"
            err_msg = exc.detail[:500] if isinstance(exc, AgentClientError) else "Layer 1 backup failed."
            with self._session_factory() as db:
                bkp = db.get(Backup, backup_id)
                if bkp is not None and bkp.status in _BACKUP_RUNNING_STATES:
                    bkp.status = BackupStatus.FAILED.value
                    bkp.error_code = err_code
                    bkp.error_summary = err_msg
                    bkp.duration_ms = int((time.monotonic() - started_mono) * 1000)
                    bkp.completed_at = _utcnow()
                    db.commit()
            record_failure_event(
                session_factory=self._session_factory,
                actor_type=actor_type,
                actor_id=actor_id,
                action="backup.failed",
                target_type="backup",
                target_id=backup_id,
                outcome=AuditOutcome.FAILURE,
                request_id=request_id,
                source_ip=source_ip,
                details={"layer": "layer1", "error_code": err_code},
            )
            return False
        finally:
            if staged_dir is not None:
                shutil.rmtree(staged_dir, ignore_errors=True)

    def _execute_layer2_backup(
        self,
        *,
        backup_id: str,
        app_row_id: str,
        app_id: str,
        volumes: list[str],
        volume_mounts: list[str],
        approved_hook: ValidatedPreBackupHook | None,
        tags: list[str],
        owner_request_id: str,
        actor_type: AuditActorType,
        actor_id: str,
        request_id: str | None,
        source_ip: str | None,
        release_lock: bool = True,
    ) -> bool:
        started_mono = time.monotonic()
        try:
            with self._session_factory() as db:
                bkp = db.get(Backup, backup_id)
                if bkp is None:
                    return False
                bkp.status = BackupStatus.RUNNING.value
                bkp.started_at = _utcnow()
                record_event(
                    db,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action="backup.started",
                    target_type="backup",
                    target_id=backup_id,
                    outcome=AuditOutcome.SUCCESS,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={"layer": "layer2", "app_id": app_id},
                )
                db.commit()

            consistency_mode = "volume_only"
            hook_executed = False
            hook_exit_code: int | None = None
            hook_duration_ms: int | None = None
            if approved_hook is not None:
                consistency_mode = "hook_plus_volume"
                with self._session_factory() as hdb:
                    record_event(
                        hdb,
                        actor_type=actor_type,
                        actor_id=actor_id,
                        action="backup.hook.started",
                        target_type="backup",
                        target_id=backup_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={"app_id": app_id, "service": approved_hook.service},
                    )
                    hdb.commit()
                hk_res = self._agent().run_pre_backup_hook(
                    RunPreBackupHookParams(
                        app_id=app_id,
                        service=approved_hook.service,
                        executable=approved_hook.executable,
                        args=list(approved_hook.args),
                        timeout_s=approved_hook.timeout_s,
                        working_dir=approved_hook.working_dir,
                        backup_volume_mount_paths=volume_mounts,
                    ),
                    request_id=request_id or f"hk-{backup_id[:12]}",
                    actor_id=actor_id,
                    timeout_seconds=float(min(approved_hook.timeout_s + 15, 600)),
                )
                hook_executed = bool(hk_res.get("executed", True))
                hook_exit_code = hk_res.get("exit_code")
                hook_duration_ms = int(hk_res.get("duration_ms") or 0)
                if hk_res.get("timed_out") or hook_exit_code != 0:
                    raise RuntimeError("PRE_BACKUP_HOOK_FAILED")
                with self._session_factory() as hdb:
                    record_event(
                        hdb,
                        actor_type=actor_type,
                        actor_id=actor_id,
                        action="backup.hook.succeeded",
                        target_type="backup",
                        target_id=backup_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={
                            "app_id": app_id,
                            "service": approved_hook.service,
                            "exit_code": hook_exit_code,
                            "duration_ms": hook_duration_ms,
                        },
                    )
                    hdb.commit()

            res = self._agent().run_backup(
                RunBackupParams(
                    backup_id=backup_id,
                    layer="layer2",
                    app_id=app_id,
                    volumes=volumes,
                    tags=tags,
                    consistency_mode=consistency_mode,  # type: ignore[arg-type]
                ),
                request_id=request_id or f"bkp-{backup_id[:12]}",
                actor_id=actor_id,
                timeout_seconds=float(self._settings.backup_cmd_timeout_s),
            )
            with self._session_factory() as db:
                bkp = db.get(Backup, backup_id)
                if bkp is not None:
                    bkp.status = BackupStatus.SUCCEEDED.value
                    bkp.restic_snapshot_id = str(res["snapshot_id"])
                    bkp.size_bytes = int(res.get("size_bytes") or 0)
                    bkp.files_count = int(res.get("files_count") or 0)
                    bkp.duration_ms = int((time.monotonic() - started_mono) * 1000)
                    bkp.included_targets_json = json.dumps(list(res.get("included_targets") or []))
                    bkp.hook_executed = hook_executed
                    bkp.hook_exit_code = hook_exit_code
                    bkp.hook_duration_ms = hook_duration_ms
                    bkp.completed_at = _utcnow()
                    record_event(
                        db,
                        actor_type=actor_type,
                        actor_id=actor_id,
                        action="backup.succeeded",
                        target_type="backup",
                        target_id=backup_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={
                            "layer": "layer2",
                            "app_id": app_id,
                            "snapshot_id": bkp.restic_snapshot_id,
                            "hook_executed": hook_executed,
                        },
                    )
                    db.commit()
            return True
        except Exception as exc:
            is_hook_fail = str(exc) == "PRE_BACKUP_HOOK_FAILED"
            err_code = (
                "pre_backup_hook_failed"
                if is_hook_fail
                else (exc.code.value.lower() if isinstance(exc, AgentClientError) else "internal_error")
            )
            err_msg = (
                "Pre-backup hook failed or timed out."
                if is_hook_fail
                else (exc.detail[:500] if isinstance(exc, AgentClientError) else "Layer 2 backup failed.")
            )
            if is_hook_fail and approved_hook is not None:
                record_failure_event(
                    session_factory=self._session_factory,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action="backup.hook.failed",
                    target_type="backup",
                    target_id=backup_id,
                    outcome=AuditOutcome.FAILURE,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={"app_id": app_id, "service": approved_hook.service},
                )
            with self._session_factory() as db:
                bkp = db.get(Backup, backup_id)
                if bkp is not None and bkp.status in _BACKUP_RUNNING_STATES:
                    bkp.status = BackupStatus.FAILED.value
                    bkp.hook_executed = hook_executed
                    bkp.hook_exit_code = hook_exit_code
                    bkp.hook_duration_ms = hook_duration_ms
                    bkp.error_code = err_code
                    bkp.error_summary = err_msg
                    bkp.duration_ms = int((time.monotonic() - started_mono) * 1000)
                    bkp.completed_at = _utcnow()
                    db.commit()
            record_failure_event(
                session_factory=self._session_factory,
                actor_type=actor_type,
                actor_id=actor_id,
                action="backup.failed",
                target_type="backup",
                target_id=backup_id,
                outcome=AuditOutcome.FAILURE,
                request_id=request_id,
                source_ip=source_ip,
                details={"layer": "layer2", "app_id": app_id, "error_code": err_code},
            )
            return False
        finally:
            if release_lock:
                _release_app_lock(
                    self._session_factory,
                    app_row_id=app_row_id,
                    owner_request_id=owner_request_id,
                )

    def _enqueue_and_submit_batch(
        self,
        db: OrmSession,
        *,
        layer: str,
        app_id: str | None,
        reason: str | None,
        trigger_type: BackupTriggerType,
        schedule_id: str | None,
        actor_type: AuditActorType,
        actor_id: str,
        created_by_user_id: str | None,
        request_id: str | None,
        source_ip: str | None,
        auto_prune_policy: dict[str, Any] | None = None,
    ) -> tuple[str | None, list[Backup]]:
        if layer == "layer1" and app_id is not None:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "layer1 backup must not specify app_id.")
        if layer == "layer2" and not app_id:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "layer2 backup requires app_id.")

        group_id = str(uuid.uuid4()) if layer == "full" else None
        created_rows: list[Backup] = []
        jobs: list[dict[str, Any]] = []
        had_pre_failed = False

        if layer in ("layer1", "full"):
            l1_id = str(uuid.uuid4())
            l1_tags = ["layer1", trigger_type.value]
            if schedule_id:
                l1_tags.append(f"sched:{schedule_id[:8]}")
            bkp = Backup(
                id=l1_id,
                group_id=group_id,
                layer=BackupLayer.LAYER1.value,
                trigger_type=trigger_type.value,
                schedule_id=schedule_id,
                repo_backend=BackupRepoBackend.LOCAL.value,
                tags_json=json.dumps(l1_tags),
                status=BackupStatus.QUEUED.value,
                reason=reason,
                created_by_user_id=created_by_user_id,
            )
            db.add(bkp)
            created_rows.append(bkp)
            jobs.append({"kind": "layer1", "backup_id": l1_id, "tags": l1_tags})

        target_apps: list[App] = []
        if layer == "layer2":
            assert app_id is not None
            target_apps = [_get_live_app(db, app_id)]
        elif layer == "full":
            if app_id is not None:
                target_apps = [_get_live_app(db, app_id)]
            else:
                target_apps = list(
                    db.scalars(
                        select(App)
                        .where(App.unregistered_at.is_(None), App.purged_at.is_(None))
                        .order_by(App.app_id.asc())
                    ).all()
                )

        for app_row in target_apps:
            spec, approval, hook_err = _resolve_hook_approval_or_deny(
                db=db,
                session_factory=self._session_factory,
                app_row=app_row,
                settings=self._settings,
                actor_type=actor_type,
                actor_id=actor_id,
                request_id=request_id,
                source_ip=source_ip,
            )
            if hook_err is not None:
                if layer == "layer2":
                    raise HubAPIError(
                        ErrorCode.STATE_OR_LOCK_CONFLICT,
                        f"Pre-backup hook blocked ({hook_err}); approve the current manifest hook first.",
                    )
                # In 'full' backup, record failed row for this app so Layer 1 still runs.
                f_id = str(uuid.uuid4())
                f_row = Backup(
                    id=f_id,
                    group_id=group_id,
                    layer=BackupLayer.LAYER2.value,
                    trigger_type=trigger_type.value,
                    schedule_id=schedule_id,
                    app_row_id=app_row.id,
                    app_id=app_row.app_id,
                    repo_backend=BackupRepoBackend.LOCAL.value,
                    tags_json=json.dumps(["layer2", f"app:{app_row.app_id}", trigger_type.value]),
                    status=BackupStatus.FAILED.value,
                    error_code="hook_not_approved",
                    error_summary=f"Pre-backup hook blocked ({hook_err}).",
                    reason=reason,
                    created_by_user_id=created_by_user_id,
                    completed_at=_utcnow(),
                )
                db.add(f_row)
                created_rows.append(f_row)
                had_pre_failed = True
                continue

            if not spec.backup_volumes:
                if layer == "layer2":
                    raise HubAPIError(
                        ErrorCode.MANIFEST_VALIDATION_FAILED,
                        "Application declares no storage[].backup=true volumes.",
                    )
                continue

            bkp_id = str(uuid.uuid4())
            owner_req = request_id or f"bkp-lock-{bkp_id[:12]}"
            try:
                _acquire_app_lock(
                    db,
                    app_row_id=app_row.id,
                    operation=AppLockOperation.BACKUP,
                    owner_request_id=owner_req,
                )
            except HubAPIError:
                if layer == "layer2":
                    raise
                continue

            l2_tags = ["layer2", f"app:{app_row.app_id}", trigger_type.value]
            if schedule_id:
                l2_tags.append(f"sched:{schedule_id[:8]}")
            bkp = Backup(
                id=bkp_id,
                group_id=group_id,
                layer=BackupLayer.LAYER2.value,
                trigger_type=trigger_type.value,
                schedule_id=schedule_id,
                app_row_id=app_row.id,
                app_id=app_row.app_id,
                repo_backend=BackupRepoBackend.LOCAL.value,
                tags_json=json.dumps(l2_tags),
                hook_approval_id=approval.id if approval is not None else None,
                status=BackupStatus.QUEUED.value,
                reason=reason,
                created_by_user_id=created_by_user_id,
            )
            db.add(bkp)
            created_rows.append(bkp)
            jobs.append(
                {
                    "kind": "layer2",
                    "backup_id": bkp_id,
                    "app_row_id": app_row.id,
                    "app_id": app_row.app_id,
                    "volumes": [v.volume for v in spec.backup_volumes],
                    "volume_mounts": [v.mount_path for v in spec.backup_volumes],
                    "approved_hook": spec.pre_backup_hook if approval is not None else None,
                    "tags": l2_tags,
                    "owner_request_id": owner_req,
                }
            )

        db.commit()
        for row in created_rows:
            db.refresh(row)

        def _run_batch() -> None:
            all_ok = bool(jobs) and not had_pre_failed
            last_id = created_rows[-1].id if created_rows else None
            for job in jobs:
                if job["kind"] == "layer1":
                    ok = self._execute_layer1_backup(
                        backup_id=job["backup_id"],
                        tags=job["tags"],
                        actor_type=actor_type,
                        actor_id=actor_id,
                        request_id=request_id,
                        source_ip=source_ip,
                    )
                else:
                    ok = self._execute_layer2_backup(
                        backup_id=job["backup_id"],
                        app_row_id=job["app_row_id"],
                        app_id=job["app_id"],
                        volumes=job["volumes"],
                        volume_mounts=job["volume_mounts"],
                        approved_hook=job["approved_hook"],
                        tags=job["tags"],
                        owner_request_id=job["owner_request_id"],
                        actor_type=actor_type,
                        actor_id=actor_id,
                        request_id=request_id,
                        source_ip=source_ip,
                    )
                all_ok = all_ok and ok

            if self._settings.s3_offsite_enabled and self._settings.s3_auto_copy:
                batch_ids = [job["backup_id"] for job in jobs]
                with self._session_factory() as cdb:
                    succeeded_local_snaps = [
                        str(snap)
                        for snap in cdb.scalars(
                            select(Backup.restic_snapshot_id).where(
                                Backup.id.in_(batch_ids),
                                Backup.repo_backend == BackupRepoBackend.LOCAL.value,
                                Backup.status == BackupStatus.SUCCEEDED.value,
                                Backup.restic_snapshot_id.is_not(None),
                            )
                        ).all()
                        if snap
                    ]
                if succeeded_local_snaps:
                    try:
                        self._execute_offsite_sync(
                            source_snapshot_ids=succeeded_local_snaps,
                            reason="Auto-copy after succeeded local backup",
                            actor_type=actor_type,
                            actor_id=actor_id,
                            created_by_user_id=created_by_user_id,
                            request_id=request_id,
                            source_ip=source_ip,
                        )
                    except Exception:
                        # HQ Binding Condition 3: offsite failure MUST NOT alter local succeeded rows.
                        logger.warning("Auto-copy offsite sync failed; local backup records remain succeeded.")

            if schedule_id is not None:
                with self._session_factory() as sdb:
                    sched = sdb.get(BackupSchedule, schedule_id)
                    if sched is not None:
                        sched.last_run_at = _utcnow()
                        sched.last_backup_id = last_id
                        sched.last_status = (
                            BackupScheduleLastStatus.SUCCEEDED.value
                            if all_ok
                            else BackupScheduleLastStatus.FAILED.value
                        )
                        sdb.commit()
                if all_ok and auto_prune_policy:
                    self._execute_prune(
                        keep_last=auto_prune_policy["keep_last"],
                        keep_daily=auto_prune_policy["keep_daily"],
                        keep_weekly=auto_prune_policy["keep_weekly"],
                        keep_monthly=auto_prune_policy["keep_monthly"],
                        dry_run=False,
                        confirm_prune=True,
                        tags=auto_prune_policy["tags"],
                        actor_type=actor_type,
                        actor_id=actor_id,
                        request_id=request_id,
                        source_ip=source_ip,
                    )

        if jobs:
            self._executor.submit(_run_batch)
        elif schedule_id is not None:
            with self._session_factory() as sdb:
                sched = sdb.get(BackupSchedule, schedule_id)
                if sched is not None:
                    sched.last_run_at = _utcnow()
                    sched.last_status = BackupScheduleLastStatus.FAILED.value
                    sdb.commit()

        return group_id, created_rows

    def dispatch_manual_backup(
        self,
        db: OrmSession,
        *,
        layer: str,
        app_id: str | None,
        reason: str | None,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> tuple[str | None, list[Backup]]:
        return self._enqueue_and_submit_batch(
            db,
            layer=layer,
            app_id=app_id,
            reason=reason,
            trigger_type=BackupTriggerType.MANUAL,
            schedule_id=None,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            created_by_user_id=actor_user.id,
            request_id=request_id,
            source_ip=source_ip,
        )

    def dispatch_scheduled_backup(self, schedule_id: str) -> tuple[str | None, list[Backup]]:
        with self._session_factory() as db:
            sched = db.get(BackupSchedule, schedule_id)
            if sched is None or not sched.enabled:
                return None, []
            prune_tags: list[str] = []
            if sched.layer == "layer1":
                prune_tags = ["layer1"]
            elif sched.layer == "layer2" and sched.app_id:
                prune_tags = ["layer2", f"app:{sched.app_id}"]
            elif sched.layer == "full" and sched.app_id:
                prune_tags = [f"app:{sched.app_id}"]
            auto_prune_policy = (
                {
                    "keep_last": sched.keep_last,
                    "keep_daily": sched.keep_daily,
                    "keep_weekly": sched.keep_weekly,
                    "keep_monthly": sched.keep_monthly,
                    "tags": prune_tags,
                }
                if sched.auto_prune
                else None
            )
            return self._enqueue_and_submit_batch(
                db,
                layer=sched.layer,
                app_id=sched.app_id,
                reason=f"Scheduled backup '{sched.name}'",
                trigger_type=BackupTriggerType.SCHEDULED,
                schedule_id=sched.id,
                actor_type=AuditActorType.SYSTEM,
                actor_id=BACKUP_SCHEDULER_ACTOR_ID,
                created_by_user_id=None,
                request_id=f"sched-{uuid.uuid4().hex[:12]}",
                source_ip=None,
                auto_prune_policy=auto_prune_policy,
            )

    # --- Offsite Sync, Check & Prune ---

    def _execute_offsite_sync(
        self,
        *,
        source_snapshot_ids: list[str],
        reason: str | None,
        actor_type: AuditActorType,
        actor_id: str,
        created_by_user_id: str | None,
        request_id: str | None,
        source_ip: str | None,
    ) -> dict[str, Any]:
        with self._state_lock:
            self._offsite_sync_running = True
        try:
            res = self._agent().sync_backup_offsite(
                SyncBackupOffsiteParams(snapshot_ids=source_snapshot_ids),
                request_id=request_id or f"sync-{uuid.uuid4().hex[:12]}",
                actor_id=actor_id,
                timeout_seconds=float(self._settings.backup_cmd_timeout_s),
            )
            copied_pairs = list(res.get("copied") or [])
            agent_skipped = int(res.get("skipped_count") or 0)
            summary_text = str(res.get("output_excerpt") or "")[:4096]
            now = _utcnow()

            inserted_count = 0
            dedup_skipped = 0
            with self._session_factory() as db:
                local_candidates = list(
                    db.scalars(
                        select(Backup).where(
                            Backup.repo_backend == BackupRepoBackend.LOCAL.value,
                            Backup.status == BackupStatus.SUCCEEDED.value,
                            Backup.restic_snapshot_id.is_not(None),
                        )
                    ).all()
                )
                for pair in copied_pairs:
                    if not isinstance(pair, dict):
                        continue
                    src_snap = str(pair.get("source_snapshot_id") or "").strip().lower()
                    tgt_snap = str(pair.get("target_snapshot_id") or "").strip().lower()
                    if not src_snap or not tgt_snap:
                        continue
                    existing = db.scalars(
                        select(Backup.id).where(Backup.restic_snapshot_id == tgt_snap)
                    ).first()
                    if existing is not None:
                        dedup_skipped += 1
                        continue
                    src_row = next(
                        (
                            r
                            for r in local_candidates
                            if r.restic_snapshot_id
                            and (
                                r.restic_snapshot_id.lower() == src_snap
                                or r.restic_snapshot_id.lower().startswith(src_snap)
                                or src_snap.startswith(r.restic_snapshot_id.lower())
                            )
                        ),
                        None,
                    )
                    if src_row is None:
                        continue
                    try:
                        src_tags = json.loads(src_row.tags_json or "[]")
                        if not isinstance(src_tags, list):
                            src_tags = []
                    except ValueError:
                        src_tags = []
                    merged_tags = [str(t) for t in src_tags]
                    if "offsite-copy" not in merged_tags:
                        merged_tags.append("offsite-copy")
                    src_ref_tag = f"source_backup:{src_row.id}"
                    if src_ref_tag not in merged_tags:
                        merged_tags.append(src_ref_tag)

                    new_row = Backup(
                        id=str(uuid.uuid4()),
                        group_id=src_row.group_id,
                        layer=src_row.layer,
                        trigger_type=src_row.trigger_type,
                        schedule_id=src_row.schedule_id,
                        app_row_id=src_row.app_row_id,
                        app_id=src_row.app_id,
                        restic_snapshot_id=tgt_snap,
                        repo_backend=BackupRepoBackend.S3.value,
                        tags_json=json.dumps(merged_tags),
                        included_targets_json=src_row.included_targets_json,
                        hook_approval_id=src_row.hook_approval_id,
                        hook_executed=bool(src_row.hook_executed),
                        hook_exit_code=src_row.hook_exit_code,
                        hook_duration_ms=src_row.hook_duration_ms,
                        status=BackupStatus.SUCCEEDED.value,
                        size_bytes=src_row.size_bytes,
                        files_count=src_row.files_count,
                        duration_ms=int(res.get("duration_ms") or 0),
                        reason=reason or f"Offsite copy of {src_row.id}",
                        created_by_user_id=created_by_user_id,
                        started_at=now,
                        completed_at=now,
                    )
                    try:
                        with db.begin_nested():
                            db.add(new_row)
                            db.flush()
                        inserted_count += 1
                    except IntegrityError:
                        dedup_skipped += 1

                total_skipped = agent_skipped + dedup_skipped
                record_event(
                    db,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action="backup.offsite.sync.succeeded",
                    target_type="backup_repo",
                    target_id="s3",
                    outcome=AuditOutcome.SUCCESS,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={
                        "copied_count": inserted_count,
                        "skipped_count": total_skipped,
                    },
                )
                db.commit()

            with self._state_lock:
                self._last_offsite_sync_at = now
                self._last_offsite_sync_ok = True
                self._last_offsite_copied_count = inserted_count
                self._last_offsite_skipped_count = total_skipped
                self._last_offsite_sync_summary = summary_text
            return {"copied_count": inserted_count, "skipped_count": total_skipped}
        except Exception as exc:
            err_code = exc.code.value.lower() if isinstance(exc, AgentClientError) else "internal_error"
            now = _utcnow()
            with self._state_lock:
                self._last_offsite_sync_at = now
                self._last_offsite_sync_ok = False
                self._last_offsite_copied_count = 0
                self._last_offsite_skipped_count = 0
                self._last_offsite_sync_summary = "Offsite sync failed."
            record_failure_event(
                session_factory=self._session_factory,
                actor_type=actor_type,
                actor_id=actor_id,
                action="backup.offsite.sync.failed",
                target_type="backup_repo",
                target_id="s3",
                outcome=AuditOutcome.FAILURE,
                request_id=request_id,
                source_ip=source_ip,
                details={"error_code": err_code},
            )
            return {"copied_count": 0, "skipped_count": 0}
        finally:
            with self._state_lock:
                self._offsite_sync_running = False

    def dispatch_offsite_sync(
        self,
        db: OrmSession,
        *,
        snapshot_ids: list[str] | None,
        reason: str | None,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> int:
        if not self._settings.s3_offsite_enabled:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "S3 offsite backups are not enabled (HUB_S3_OFFSITE_ENABLED=false).",
            )

        if snapshot_ids is not None:
            requested = list(dict.fromkeys(snapshot_ids))
            rows = list(
                db.scalars(
                    select(Backup).where(Backup.restic_snapshot_id.in_(requested))
                ).all()
            )
            by_snap = {str(r.restic_snapshot_id): r for r in rows if r.restic_snapshot_id}
            for req_snap in requested:
                matched = by_snap.get(req_snap)
                if matched is None:
                    raise HubAPIError(
                        ErrorCode.INVALID_REQUEST,
                        f"Snapshot '{req_snap}' was not found in local backup catalog.",
                    )
                if matched.repo_backend != BackupRepoBackend.LOCAL.value:
                    raise HubAPIError(
                        ErrorCode.STATE_OR_LOCK_CONFLICT,
                        f"Snapshot '{req_snap}' is not a local backup.",
                    )
                if matched.status != BackupStatus.SUCCEEDED.value:
                    raise HubAPIError(
                        ErrorCode.STATE_OR_LOCK_CONFLICT,
                        f"Only succeeded local backups can be copied offsite ('{req_snap}' is '{matched.status}').",
                    )
            candidate_snaps = requested
        else:
            candidate_snaps = [
                str(snap)
                for snap in db.scalars(
                    select(Backup.restic_snapshot_id).where(
                        Backup.repo_backend == BackupRepoBackend.LOCAL.value,
                        Backup.status == BackupStatus.SUCCEEDED.value,
                        Backup.restic_snapshot_id.is_not(None),
                    )
                ).all()
                if snap
            ]

        if not candidate_snaps:
            return 0

        actor_id = str(actor_user.id)
        with self._state_lock:
            self._offsite_sync_running = True
        try:
            self._executor.submit(
                self._execute_offsite_sync,
                source_snapshot_ids=candidate_snaps,
                reason=reason,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_id,
                created_by_user_id=actor_id,
                request_id=request_id,
                source_ip=source_ip,
            )
        except Exception:
            with self._state_lock:
                self._offsite_sync_running = False
            raise
        return len(candidate_snaps)

    def _execute_check(
        self,
        *,
        read_data_subset: str,
        repo_backend: str,
        actor_id: str,
        request_id: str | None,
        source_ip: str | None,
    ) -> None:
        is_s3 = repo_backend == BackupRepoBackend.S3.value
        audit_action = "backup.offsite.checked" if is_s3 else "backup.repo.checked"
        try:
            res = self._agent().check_backup_repo(
                CheckBackupRepoParams(
                    read_data_subset=read_data_subset,  # type: ignore[arg-type]
                    repo_backend=repo_backend,  # type: ignore[arg-type]
                ),
                request_id=request_id or f"chk-{uuid.uuid4().hex[:12]}",
                actor_id=actor_id,
            )
            ok = bool(res.get("ok", False))
            now = _utcnow()
            with self._session_factory() as db:
                if ok:
                    for row in db.scalars(
                        select(Backup).where(
                            Backup.status == BackupStatus.SUCCEEDED.value,
                            Backup.repo_backend == repo_backend,
                        )
                    ).all():
                        row.last_verified_at = now
                    record_event(
                        db,
                        actor_type=AuditActorType.ADMIN,
                        actor_id=actor_id,
                        action=audit_action,
                        target_type="backup_repo",
                        target_id=repo_backend,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={
                            "read_data_subset": read_data_subset,
                            "ok": True,
                            "errors_found": bool(res.get("errors_found", False)),
                        },
                    )
                    db.commit()
            if not ok:
                record_failure_event(
                    session_factory=self._session_factory,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_id,
                    action=audit_action,
                    target_type="backup_repo",
                    target_id=repo_backend,
                    outcome=AuditOutcome.FAILURE,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={
                        "read_data_subset": read_data_subset,
                        "ok": False,
                        "errors_found": bool(res.get("errors_found", True)),
                    },
                )
            with self._state_lock:
                if is_s3:
                    self._last_offsite_check_at = now
                    self._last_offsite_check_ok = ok
                    self._last_offsite_check_subset = read_data_subset
                    self._last_offsite_check_errors_found = bool(res.get("errors_found", not ok))
                    self._last_offsite_check_summary = str(res.get("summary_excerpt") or "")[:4096]
                else:
                    self._last_check_at = now
                    self._last_check_ok = ok
                    self._last_check_subset = read_data_subset
                    self._last_check_errors_found = bool(res.get("errors_found", not ok))
                    self._last_check_summary = str(res.get("summary_excerpt") or "")[:4096]
        except Exception:
            now = _utcnow()
            with self._state_lock:
                if is_s3:
                    self._last_offsite_check_at = now
                    self._last_offsite_check_ok = False
                    self._last_offsite_check_subset = read_data_subset
                    self._last_offsite_check_errors_found = True
                    self._last_offsite_check_summary = "Offsite repository check failed."
                else:
                    self._last_check_at = now
                    self._last_check_ok = False
                    self._last_check_subset = read_data_subset
                    self._last_check_errors_found = True
                    self._last_check_summary = "Repository check failed."
            record_failure_event(
                session_factory=self._session_factory,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_id,
                action=audit_action,
                target_type="backup_repo",
                target_id=repo_backend,
                outcome=AuditOutcome.FAILURE,
                request_id=request_id,
                source_ip=source_ip,
                details={"read_data_subset": read_data_subset, "ok": False},
            )
        finally:
            with self._state_lock:
                if is_s3:
                    self._offsite_check_running = False
                else:
                    self._check_running = False

    def dispatch_check_repo(
        self,
        *,
        read_data_subset: str,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> None:
        actor_id = str(actor_user.id)
        with self._state_lock:
            self._check_running = True
        self._executor.submit(
            self._execute_check,
            read_data_subset=read_data_subset,
            repo_backend=BackupRepoBackend.LOCAL.value,
            actor_id=actor_id,
            request_id=request_id,
            source_ip=source_ip,
        )

    def dispatch_offsite_check(
        self,
        *,
        read_data_subset: str,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> None:
        if not self._settings.s3_offsite_enabled:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "S3 offsite backups are not enabled (HUB_S3_OFFSITE_ENABLED=false).",
            )
        actor_id = str(actor_user.id)
        with self._state_lock:
            self._offsite_check_running = True
        self._executor.submit(
            self._execute_check,
            read_data_subset=read_data_subset,
            repo_backend=BackupRepoBackend.S3.value,
            actor_id=actor_id,
            request_id=request_id,
            source_ip=source_ip,
        )

    def _execute_prune(
        self,
        *,
        keep_last: int,
        keep_daily: int,
        keep_weekly: int,
        keep_monthly: int,
        dry_run: bool,
        confirm_prune: bool,
        tags: list[str],
        actor_type: AuditActorType,
        actor_id: str,
        request_id: str | None,
        source_ip: str | None,
        repo_backend: str = "local",
    ) -> None:
        is_s3 = repo_backend == BackupRepoBackend.S3.value
        audit_action = "backup.offsite.pruned" if is_s3 else "backup.retention.pruned"
        with self._state_lock:
            if is_s3:
                self._offsite_prune_running = True
            else:
                self._prune_running = True
        try:
            res = self._agent().prune_backups(
                PruneBackupsParams(
                    keep_last=keep_last,
                    keep_daily=keep_daily,
                    keep_weekly=keep_weekly,
                    keep_monthly=keep_monthly,
                    dry_run=dry_run,
                    confirm_prune=confirm_prune,
                    tags=tags,
                    repo_backend=repo_backend,  # type: ignore[arg-type]
                ),
                request_id=request_id or f"pr-{uuid.uuid4().hex[:12]}",
                actor_id=actor_id,
            )
            pruned_ids = list(res.get("pruned_snapshot_ids") or [])
            kept_count = int(res.get("kept_count") or 0)
            removed_count = int(res.get("removed_count") if res.get("removed_count") is not None else len(pruned_ids))
            summary_text = str(res.get("output_excerpt") or "")[:4096]
            now = _utcnow()
            with self._session_factory() as db:
                if not dry_run and pruned_ids:
                    for row in db.scalars(
                        select(Backup).where(
                            Backup.status == BackupStatus.SUCCEEDED.value,
                            Backup.repo_backend == repo_backend,
                            Backup.restic_snapshot_id.in_(pruned_ids),
                        )
                    ).all():
                        # M5-T1 trigger requires status='pruned' and pruned_at set together!
                        row.status = BackupStatus.PRUNED.value
                        row.pruned_at = now
                record_event(
                    db,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action=audit_action,
                    target_type="backup_repo",
                    target_id=repo_backend,
                    outcome=AuditOutcome.SUCCESS,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={
                        "dry_run": dry_run,
                        "removed_count": removed_count,
                        "kept_count": kept_count,
                    },
                )
                db.commit()
            with self._state_lock:
                if is_s3:
                    self._last_offsite_prune_at = now
                    self._last_offsite_prune_dry_run = bool(dry_run)
                    self._last_offsite_prune_ok = True
                    self._last_offsite_prune_kept_count = kept_count
                    self._last_offsite_prune_removed_count = removed_count
                    self._last_offsite_prune_summary = summary_text
                else:
                    self._last_prune_at = now
                    self._last_prune_dry_run = bool(dry_run)
                    self._last_prune_ok = True
                    self._last_prune_kept_count = kept_count
                    self._last_prune_removed_count = removed_count
                    self._last_prune_summary = summary_text
        except Exception:
            logger.exception("Retention prune failed (backend=%s).", repo_backend)
            now = _utcnow()
            with self._state_lock:
                if is_s3:
                    self._last_offsite_prune_at = now
                    self._last_offsite_prune_dry_run = bool(dry_run)
                    self._last_offsite_prune_ok = False
                    self._last_offsite_prune_kept_count = None
                    self._last_offsite_prune_removed_count = None
                    self._last_offsite_prune_summary = "Offsite retention prune failed."
                else:
                    self._last_prune_at = now
                    self._last_prune_dry_run = bool(dry_run)
                    self._last_prune_ok = False
                    self._last_prune_kept_count = None
                    self._last_prune_removed_count = None
                    self._last_prune_summary = "Retention prune failed."
            record_failure_event(
                session_factory=self._session_factory,
                actor_type=actor_type,
                actor_id=actor_id,
                action=audit_action,
                target_type="backup_repo",
                target_id=repo_backend,
                outcome=AuditOutcome.FAILURE,
                request_id=request_id,
                source_ip=source_ip,
                details={"dry_run": dry_run},
            )
        finally:
            with self._state_lock:
                if is_s3:
                    self._offsite_prune_running = False
                else:
                    self._prune_running = False

    def dispatch_prune_backups(
        self,
        db: OrmSession,
        *,
        keep_last: int,
        keep_daily: int,
        keep_weekly: int,
        keep_monthly: int,
        dry_run: bool,
        confirm_prune: bool,
        tags: list[str],
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
        repo_backend: str = "local",
    ) -> None:
        if repo_backend == BackupRepoBackend.S3.value and not self._settings.s3_offsite_enabled:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "S3 offsite backups are not enabled (HUB_S3_OFFSITE_ENABLED=false).",
            )
        if not dry_run and confirm_prune is not True:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "confirm_prune=True is required when dry_run=False.")
        if not dry_run:
            active_restore = db.scalars(
                select(RestoreJob.id).where(RestoreJob.status.in_(_RESTORE_RUNNING_STATES))
            ).first()
            if active_restore is not None:
                raise HubAPIError(
                    ErrorCode.STATE_OR_LOCK_CONFLICT,
                    "Cannot run destructive prune while a restore job is active.",
                )

        actor_id = str(actor_user.id)
        self._executor.submit(
            self._execute_prune,
            keep_last=keep_last,
            keep_daily=keep_daily,
            keep_weekly=keep_weekly,
            keep_monthly=keep_monthly,
            dry_run=dry_run,
            confirm_prune=confirm_prune,
            tags=tags,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_id,
            request_id=request_id,
            source_ip=source_ip,
            repo_backend=repo_backend,
        )

    # --- Restore ---

    def dispatch_restore(
        self,
        db: OrmSession,
        *,
        backup_id: str,
        payload: RestoreRequest,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> RestoreJob:
        bkp = self.get_backup(db, backup_id)
        if bkp.status != BackupStatus.SUCCEEDED.value or not bkp.restic_snapshot_id:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Only succeeded backups with a valid snapshot_id can be restored.",
            )

        if bkp.layer == BackupLayer.LAYER1.value and payload.mode == RestoreMode.LIVE.value:
            raise HubAPIError(
                ErrorCode.INVALID_REQUEST,
                "Online Layer 1 live restore is forbidden; stage first and run "
                "'python -m hub.cli backup restore-control-plane'.",
            )
        if bkp.layer == BackupLayer.LAYER2.value and payload.mode == RestoreMode.STAGE.value:
            raise HubAPIError(
                ErrorCode.INVALID_REQUEST,
                "Layer 2 stage restore is forbidden; use 'drill' or 'live'.",
            )

        target_vols: list[str] = []
        if bkp.layer == BackupLayer.LAYER2.value:
            raw_targets = json.loads(bkp.included_targets_json or "[]")
            target_vols = [
                str(t).split("volume:", 1)[1]
                for t in raw_targets
                if isinstance(t, str) and t.startswith("volume:")
            ]
            if not target_vols:
                raise HubAPIError(
                    ErrorCode.STATE_OR_LOCK_CONFLICT,
                    "Backup record does not contain any restorable volume targets.",
                )

        app_row: App | None = None
        safety_backup_id: str | None = None
        safety_job_ctx: dict[str, Any] | None = None
        owner_req = request_id or f"rst-{uuid.uuid4().hex[:12]}"
        lock_app_row_id: str | None = None

        if bkp.layer == BackupLayer.LAYER2.value and payload.mode == RestoreMode.LIVE.value:
            if (
                payload.confirm_backup_id != bkp.id
                or payload.confirm_app_id != bkp.app_id
                or payload.confirm_overwrite is not True
            ):
                raise HubAPIError(
                    ErrorCode.INVALID_REQUEST,
                    "Live restore requires confirm_backup_id, confirm_app_id, and confirm_overwrite=True.",
                )
            assert bkp.app_id is not None
            app_row = _get_live_app(db, bkp.app_id)
            lock_app_row_id = app_row.id
            _acquire_app_lock(
                db,
                app_row_id=app_row.id,
                operation=AppLockOperation.RESTORE,
                owner_request_id=owner_req,
            )

            if not payload.skip_safety_backup:
                spec, approval, hook_err = _resolve_hook_approval_or_deny(
                    db=db,
                    session_factory=self._session_factory,
                    app_row=app_row,
                    settings=self._settings,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_user.id,
                    request_id=request_id,
                    source_ip=source_ip,
                )
                if hook_err is not None:
                    db.rollback()
                    raise HubAPIError(
                        ErrorCode.STATE_OR_LOCK_CONFLICT,
                        f"Pre-restore safety backup hook blocked ({hook_err}).",
                    )
                s_id = str(uuid.uuid4())
                s_tags = ["layer2", f"app:{app_row.app_id}", BackupTriggerType.PRE_RESTORE_SAFETY.value]
                safety_bkp = Backup(
                    id=s_id,
                    layer=BackupLayer.LAYER2.value,
                    trigger_type=BackupTriggerType.PRE_RESTORE_SAFETY.value,
                    app_row_id=app_row.id,
                    app_id=app_row.app_id,
                    repo_backend=BackupRepoBackend.LOCAL.value,
                    tags_json=json.dumps(s_tags),
                    hook_approval_id=approval.id if approval is not None else None,
                    status=BackupStatus.QUEUED.value,
                    reason=f"Pre-restore safety backup for {bkp.id}",
                    created_by_user_id=actor_user.id,
                )
                db.add(safety_bkp)
                db.flush()
                safety_backup_id = safety_bkp.id
                safety_job_ctx = {
                    "backup_id": s_id,
                    "app_row_id": app_row.id,
                    "app_id": app_row.app_id,
                    "volumes": [v.volume for v in spec.backup_volumes] or target_vols,
                    "volume_mounts": [v.mount_path for v in spec.backup_volumes],
                    "approved_hook": spec.pre_backup_hook if approval is not None else None,
                    "tags": s_tags,
                }

        rst_id = str(uuid.uuid4())
        rst = RestoreJob(
            id=rst_id,
            backup_id=bkp.id,
            mode=payload.mode,
            target_layer=bkp.layer,
            app_row_id=app_row.id if app_row is not None else bkp.app_row_id,
            app_id=bkp.app_id,
            target_volumes_json=json.dumps(target_vols),
            safety_backup_id=safety_backup_id,
            status=RestoreStatus.QUEUED.value,
            reason=payload.reason,
            requested_by_user_id=actor_user.id,
        )
        db.add(rst)
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="restore.requested",
            target_type="restore_job",
            target_id=rst_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "backup_id": bkp.id,
                "mode": payload.mode,
                "target_layer": bkp.layer,
                "safety_backup_id": safety_backup_id,
            },
        )
        db.commit()
        db.refresh(rst)

        snapshot_id = bkp.restic_snapshot_id
        repo_backend_val = bkp.repo_backend
        target_layer = bkp.layer
        app_slug = bkp.app_id
        mode = payload.mode
        stop_first = payload.stop_app_first
        actor_id = str(actor_user.id)

        def _run_restore() -> None:
            started_mono = time.monotonic()
            is_drill = mode == RestoreMode.DRILL.value
            try:
                with self._session_factory() as rdb:
                    row = rdb.get(RestoreJob, rst_id)
                    if row is None:
                        return
                    row.status = RestoreStatus.RUNNING.value
                    row.started_at = _utcnow()
                    rdb.commit()

                if target_layer == BackupLayer.LAYER2.value and mode == RestoreMode.LIVE.value:
                    assert app_slug is not None and lock_app_row_id is not None
                    if safety_job_ctx is not None:
                        ok = self._execute_layer2_backup(
                            backup_id=safety_job_ctx["backup_id"],
                            app_row_id=safety_job_ctx["app_row_id"],
                            app_id=safety_job_ctx["app_id"],
                            volumes=safety_job_ctx["volumes"],
                            volume_mounts=safety_job_ctx["volume_mounts"],
                            approved_hook=safety_job_ctx["approved_hook"],
                            tags=safety_job_ctx["tags"],
                            owner_request_id=owner_req,
                            actor_type=AuditActorType.ADMIN,
                            actor_id=actor_id,
                            request_id=request_id,
                            source_ip=source_ip,
                            release_lock=False,
                        )
                        if not ok:
                            raise RuntimeError("Pre-restore safety backup failed; aborting live restore.")

                    insp = self._agent().inspect_stack(
                        InspectStackParams(app_id=app_slug),
                        request_id=request_id or f"insp-{rst_id[:8]}",
                        actor_id=actor_id,
                    )
                    app_entry: dict[str, Any] = insp
                    if isinstance(insp.get("apps"), list):
                        matching = next(
                            (
                                a
                                for a in insp["apps"]
                                if isinstance(a, dict) and a.get("app_id") == app_slug
                            ),
                            None,
                        )
                        app_entry = matching if matching is not None else {}
                    running_state = str(
                        app_entry.get("derived_actual_state")
                        or app_entry.get("actual_state")
                        or ""
                    )
                    has_running_container = any(
                        isinstance(c, dict) and str(c.get("state") or "").lower() == "running"
                        for c in (app_entry.get("containers") or [])
                    )
                    if running_state in (
                        AppActualState.RUNNING_HEALTHY.value,
                        AppActualState.DEGRADED.value,
                        AppActualState.DEPLOYING.value,
                    ) or has_running_container:
                        if not stop_first:
                            raise RuntimeError(
                                "Application is currently running; re-submit with stop_app_first=True."
                            )
                        self._agent().stop_stack(
                            StopStackParams(app_id=app_slug, app_row_id=lock_app_row_id),
                            request_id=request_id or f"stop-{rst_id[:8]}",
                            actor_id=actor_id,
                        )
                        with self._session_factory() as sdb:
                            arow = sdb.get(App, lock_app_row_id)
                            if arow is not None:
                                arow.desired_state = AppDesiredState.STOPPED.value
                                arow.actual_state = AppActualState.STOPPED.value
                                sdb.commit()

                agent_res = self._agent().restore_backup(
                    RestoreBackupParams(
                        restore_job_id=rst_id,
                        snapshot_id=snapshot_id,
                        target_layer=target_layer,  # type: ignore[arg-type]
                        mode=mode,  # type: ignore[arg-type]
                        app_id=app_slug,
                        target_volumes=target_vols,
                        repo_backend=repo_backend_val,  # type: ignore[arg-type]
                    ),
                    request_id=request_id or f"rst-{rst_id[:8]}",
                    actor_id=actor_id,
                    timeout_seconds=float(self._settings.backup_cmd_timeout_s),
                )

                if target_layer == BackupLayer.LAYER1.value:
                    rel_dir = str(agent_res.get("restored_rel_dir") or (rst_id if is_drill else f"stage-{rst_id}"))
                    verification = _verify_layer1_restored_dir(
                        self._settings,
                        restored_rel_dir=rel_dir,
                        cleanup_after=is_drill,
                    )
                    if mode == RestoreMode.STAGE.value:
                        verification["checksums_count"] = len(agent_res.get("checksums") or {})
                else:
                    verification = {
                        "tar_validated": bool(agent_res.get("tar_validated", False)),
                        "files_count": int(agent_res.get("files_count") or 0),
                        "total_bytes": int(agent_res.get("total_bytes") or 0),
                        "restored_volumes": list(
                            agent_res.get("restored_volumes")
                            or agent_res.get("volumes_validated")
                            or target_vols
                        ),
                    }

                now = _utcnow()
                with self._session_factory() as rdb:
                    row = rdb.get(RestoreJob, rst_id)
                    if row is not None:
                        row.status = RestoreStatus.SUCCEEDED.value
                        row.verification_json = json.dumps(verification)
                        row.duration_ms = int((time.monotonic() - started_mono) * 1000)
                        row.completed_at = now
                    if is_drill:
                        parent = rdb.get(Backup, backup_id)
                        if parent is not None and parent.status == BackupStatus.SUCCEEDED.value:
                            parent.restore_verified_at = now
                    record_event(
                        rdb,
                        actor_type=AuditActorType.ADMIN,
                        actor_id=actor_id,
                        action="restore.drill.succeeded" if is_drill else "restore.succeeded",
                        target_type="restore_job",
                        target_id=rst_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=request_id,
                        source_ip=source_ip,
                        details={"backup_id": backup_id, "mode": mode, "target_layer": target_layer},
                    )
                    rdb.commit()
            except Exception as exc:
                err_code = exc.code.value.lower() if isinstance(exc, AgentClientError) else "internal_error"
                err_msg = (
                    exc.detail[:500]
                    if isinstance(exc, AgentClientError)
                    else str(exc)[:500] or "Restore job failed."
                )
                with self._session_factory() as rdb:
                    row = rdb.get(RestoreJob, rst_id)
                    if row is not None and row.status in _RESTORE_RUNNING_STATES:
                        row.status = RestoreStatus.FAILED.value
                        row.error_code = err_code
                        row.error_summary = err_msg
                        row.duration_ms = int((time.monotonic() - started_mono) * 1000)
                        row.completed_at = _utcnow()
                        rdb.commit()
                record_failure_event(
                    session_factory=self._session_factory,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_id,
                    action="restore.drill.failed" if is_drill else "restore.failed",
                    target_type="restore_job",
                    target_id=rst_id,
                    outcome=AuditOutcome.FAILURE,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={
                        "backup_id": backup_id,
                        "mode": mode,
                        "target_layer": target_layer,
                        "error_code": err_code,
                    },
                )
            finally:
                if lock_app_row_id is not None:
                    _release_app_lock(
                        self._session_factory,
                        app_row_id=lock_app_row_id,
                        owner_request_id=owner_req,
                    )

        self._executor.submit(_run_restore)
        return rst

    # --- Schedules CRUD ---

    def list_schedules(
        self,
        db: OrmSession,
        *,
        limit: int = DEFAULT_PAGE_LIMIT,
        cursor: str | None = None,
    ) -> tuple[list[BackupSchedule], str | None, bool]:
        if isinstance(limit, bool) or limit < 1 or limit > MAX_PAGE_LIMIT:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid page limit.")
        stmt = select(BackupSchedule)
        if cursor is not None:
            dec = decode_cursor(cursor)
            stmt = stmt.where(
                or_(
                    BackupSchedule.created_at < dec.created_at,
                    (BackupSchedule.created_at == dec.created_at) & (BackupSchedule.id < dec.id),
                )
            )
        rows = list(
            db.scalars(
                stmt.order_by(BackupSchedule.created_at.desc(), BackupSchedule.id.desc()).limit(limit + 1)
            ).all()
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
        return page, next_cursor, has_more

    def create_schedule(
        self,
        db: OrmSession,
        *,
        payload: BackupScheduleCreateRequest,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> BackupSchedule:
        app_row_id: str | None = None
        if payload.app_id is not None:
            app_row = _get_live_app(db, payload.app_id)
            app_row_id = app_row.id

        next_run = (
            compute_next_run_at(
                payload.schedule_kind,
                interval_hours=payload.interval_hours,
                time_utc=payload.time_utc,
                day_of_week=payload.day_of_week,
                after_utc=_utcnow(),
            )
            if payload.enabled
            else None
        )
        sched = BackupSchedule(
            name=payload.name,
            enabled=payload.enabled,
            layer=payload.layer,
            app_row_id=app_row_id,
            app_id=payload.app_id,
            schedule_kind=payload.schedule_kind,
            interval_hours=payload.interval_hours,
            time_utc=payload.time_utc,
            day_of_week=payload.day_of_week,
            keep_last=payload.keep_last,
            keep_daily=payload.keep_daily,
            keep_weekly=payload.keep_weekly,
            keep_monthly=payload.keep_monthly,
            auto_prune=payload.auto_prune,
            next_run_at=next_run,
            created_by_user_id=actor_user.id,
        )
        db.add(sched)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "A backup schedule with this name already exists.",
            ) from exc

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="backup.schedule.created",
            target_type="backup_schedule",
            target_id=sched.id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={"name": sched.name, "layer": sched.layer, "schedule_kind": sched.schedule_kind},
        )
        db.commit()
        db.refresh(sched)
        return sched

    def update_schedule(
        self,
        db: OrmSession,
        *,
        schedule_id: str,
        payload: BackupScheduleUpdateRequest,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> BackupSchedule:
        sched = db.get(BackupSchedule, schedule_id)
        if sched is None:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Backup schedule was not found.")

        fields = payload.model_fields_set
        if "name" in fields and payload.name is not None:
            sched.name = payload.name
        if "enabled" in fields and payload.enabled is not None:
            sched.enabled = payload.enabled
        if "schedule_kind" in fields and payload.schedule_kind is not None:
            sched.schedule_kind = payload.schedule_kind
        if "interval_hours" in fields:
            sched.interval_hours = payload.interval_hours
        if "time_utc" in fields:
            sched.time_utc = payload.time_utc
        if "day_of_week" in fields:
            sched.day_of_week = payload.day_of_week
        if "keep_last" in fields and payload.keep_last is not None:
            sched.keep_last = payload.keep_last
        if "keep_daily" in fields and payload.keep_daily is not None:
            sched.keep_daily = payload.keep_daily
        if "keep_weekly" in fields and payload.keep_weekly is not None:
            sched.keep_weekly = payload.keep_weekly
        if "keep_monthly" in fields and payload.keep_monthly is not None:
            sched.keep_monthly = payload.keep_monthly
        if "auto_prune" in fields and payload.auto_prune is not None:
            sched.auto_prune = payload.auto_prune

        try:
            sched.next_run_at = (
                compute_next_run_at(
                    sched.schedule_kind,
                    interval_hours=sched.interval_hours,
                    time_utc=sched.time_utc,
                    day_of_week=sched.day_of_week,
                    after_utc=_utcnow(),
                )
                if sched.enabled
                else None
            )
            db.flush()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            raise HubAPIError(
                ErrorCode.INVALID_REQUEST if isinstance(exc, ValueError) else ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Invalid backup schedule configuration or duplicate name.",
            ) from exc

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="backup.schedule.updated",
            target_type="backup_schedule",
            target_id=sched.id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={"name": sched.name, "enabled": bool(sched.enabled)},
        )
        db.commit()
        db.refresh(sched)
        return sched

    def delete_schedule(
        self,
        db: OrmSession,
        *,
        schedule_id: str,
        actor_user: User | Any,
        request_id: str | None,
        source_ip: str | None,
    ) -> None:
        sched = db.get(BackupSchedule, schedule_id)
        if sched is None:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Backup schedule was not found.")
        name = sched.name
        db.delete(sched)
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="backup.schedule.deleted",
            target_type="backup_schedule",
            target_id=schedule_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={"name": name},
        )
        db.commit()
