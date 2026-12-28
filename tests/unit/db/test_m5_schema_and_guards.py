"""Tests for Alembic 0004 M5 schema, CHECK constraints, partial indexes, and dual-layer guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from hub.db import (
    BackupImmutabilityError,
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
)
import hub.db.guards as guards_module
from hub.db.models import (
    BACKUP_SCHEDULER_ACTOR_ID,
    App,
    AppBackupHookApproval,
    AppLockOperation,
    AppOperationLock,
    AppSourceType,
    AuditActorType,
    Backup,
    BackupLayer,
    BackupSchedule,
    BackupScheduleKind,
    BackupScheduleLayer,
    BackupStatus,
    BackupTriggerType,
    RestoreJob,
    RestoreMode,
    RestoreStatus,
    User,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _make_cfg(db_file: Path) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    return cfg


def _seed_user_and_app(sf) -> tuple[str, str]:
    with sf() as db:
        user = User(username="admin", password_hash="argon2id$stub")
        app = App(
            app_id="akira",
            name="Akira",
            source_type=AppSourceType.GIT.value,
            source_url="https://example.com/akira.git",
            source_ref="main",
            manifest_version="1.0",
            manifest_yaml='schema_version: "1.0"',
            compose_yaml="services: {}",
        )
        db.add_all([user, app])
        db.commit()
        return user.id, app.id


def test_migration_0004_roundtrip_zero_drift_partial_indexes_and_audit_unchanged(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "m5.db"
    cfg = _make_cfg(db_file)

    command.upgrade(cfg, "head")
    command.check(cfg)

    # Confirm HQ Condition 1: audit_events and AuditActorType completely untouched.
    assert "scheduler" not in {m.value for m in AuditActorType}
    assert AuditActorType.SYSTEM.value == "system"
    assert BACKUP_SCHEDULER_ACTOR_ID == "backup-scheduler"
    assert AppLockOperation.BACKUP.value == "backup"
    assert AppLockOperation.RESTORE.value == "restore"

    raw = sqlite3.connect(db_file)
    try:
        idx_sql = {
            row[0]: row[1]
            for row in raw.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
            ).fetchall()
        }
        assert "WHERE revoked_at IS NULL" in idx_sql["uq_hook_approvals_active_service"]
        assert "WHERE restic_snapshot_id IS NOT NULL" in idx_sql["uq_backups_restic_snapshot_id"]

        lock_sql = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='app_operation_locks'"
        ).fetchone()[0]
        assert "'backup'" in lock_sql and "'restore'" in lock_sql

        audit_sql = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='audit_events'"
        ).fetchone()[0]
        assert "scheduler" not in audit_sql
    finally:
        raw.close()

    # Downgrade to 0003 removes M5 tables/triggers and reverts app_operation_locks CHECK.
    command.downgrade(cfg, "0003_m3_operator_overrides")
    raw = sqlite3.connect(db_file)
    try:
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert not ({"backups", "backup_schedules", "app_backup_hook_approvals", "restore_jobs"} & tables)
        lock_sql_old = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='app_operation_locks'"
        ).fetchone()[0]
        assert "'backup'" not in lock_sql_old and "'restore'" not in lock_sql_old
    finally:
        raw.close()

    # Re-upgrade to head matches metadata cleanly.
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_app_operation_locks_permits_backup_and_restore(tmp_path: Path) -> None:
    db_file = tmp_path / "locks.db"
    command.upgrade(_make_cfg(db_file), "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        _uid, app_row_id = _seed_user_and_app(sf)
        now = datetime.now(timezone.utc)
        for op in (AppLockOperation.BACKUP.value, AppLockOperation.RESTORE.value):
            with sf() as db:
                lock = AppOperationLock(
                    app_row_id=app_row_id,
                    operation=op,
                    owner_request_id=f"req-{op}",
                    acquired_at=now,
                    expires_at=now + timedelta(minutes=10),
                )
                db.add(lock)
                db.commit()
                db.delete(lock)
                db.commit()
    finally:
        engine.dispose()


def test_check_constraints_and_partial_unique_indexes(tmp_path: Path) -> None:
    db_file = tmp_path / "checks.db"
    command.upgrade(_make_cfg(db_file), "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        user_id, app_row_id = _seed_user_and_app(sf)
        good_sha = "a" * 64

        # backup_schedules: bad time_utc (25:00) rejected, layer1 with app_id rejected.
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    BackupSchedule(
                        name="bad-time",
                        layer=BackupScheduleLayer.FULL.value,
                        schedule_kind=BackupScheduleKind.DAILY_UTC.value,
                        time_utc="25:00",
                        created_by_user_id=user_id,
                    )
                )
                db.commit()

        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    BackupSchedule(
                        name="bad-layer1",
                        layer=BackupScheduleLayer.LAYER1.value,
                        app_row_id=app_row_id,
                        app_id="akira",
                        schedule_kind=BackupScheduleKind.INTERVAL_HOURS.value,
                        interval_hours=6,
                    )
                )
                db.commit()

        # Weekly schedule requires time_utc + day_of_week.
        with sf() as db:
            db.add(
                BackupSchedule(
                    name="good-weekly",
                    layer=BackupScheduleLayer.FULL.value,
                    schedule_kind=BackupScheduleKind.WEEKLY_UTC.value,
                    time_utc="03:30",
                    day_of_week=0,
                    created_by_user_id=user_id,
                )
            )
            db.commit()

        # app_backup_hook_approvals: bad sha rejected; single active per (app_row_id, service).
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    AppBackupHookApproval(
                        app_row_id=app_row_id,
                        app_id="akira",
                        service="db",
                        manifest_version="1.0",
                        hook_spec_json="{}",
                        hook_spec_sha256="NOT-HEX",
                        approved_by_user_id=user_id,
                        reason="bad sha",
                    )
                )
                db.commit()

        with sf() as db:
            a1 = AppBackupHookApproval(
                app_row_id=app_row_id,
                app_id="akira",
                service="db",
                manifest_version="1.0",
                hook_spec_json="{}",
                hook_spec_sha256=good_sha,
                approved_by_user_id=user_id,
                reason="first",
            )
            db.add(a1)
            db.commit()
            a1_id = a1.id

        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    AppBackupHookApproval(
                        app_row_id=app_row_id,
                        app_id="akira",
                        service="db",
                        manifest_version="1.0",
                        hook_spec_json="{}",
                        hook_spec_sha256="b" * 64,
                        approved_by_user_id=user_id,
                        reason="dup active",
                    )
                )
                db.commit()

        # Revoke a1 -> re-approval succeeds.
        with sf() as db:
            row = db.get(AppBackupHookApproval, a1_id)
            assert row is not None
            row.revoked_at = datetime.now(timezone.utc)
            row.revoked_by_user_id = user_id
            db.commit()

        with sf() as db:
            db.add(
                AppBackupHookApproval(
                    app_row_id=app_row_id,
                    app_id="akira",
                    service="db",
                    manifest_version="1.0",
                    hook_spec_json="{}",
                    hook_spec_sha256="c" * 64,
                    approved_by_user_id=user_id,
                    reason="re-approved",
                )
            )
            db.commit()

        # backups: layer1 forbids app_id; restic_snapshot_id unique when non-null.
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    Backup(
                        layer=BackupLayer.LAYER1.value,
                        trigger_type=BackupTriggerType.MANUAL.value,
                        app_id="akira",
                    )
                )
                db.commit()

        with sf() as db:
            b1 = Backup(
                layer=BackupLayer.LAYER1.value,
                trigger_type=BackupTriggerType.MANUAL.value,
                restic_snapshot_id="snap-unique-1",
            )
            b2 = Backup(
                layer=BackupLayer.LAYER2.value,
                trigger_type=BackupTriggerType.MANUAL.value,
                app_row_id=None,
                app_id="purged-app",
                restic_snapshot_id=None,
            )
            db.add_all([b1, b2])
            db.commit()
            b1_id = b1.id

        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    Backup(
                        layer=BackupLayer.LAYER1.value,
                        trigger_type=BackupTriggerType.MANUAL.value,
                        restic_snapshot_id="snap-unique-1",
                    )
                )
                db.commit()

        # restore_jobs: (layer1, live) and (layer2, stage) rejected at DB level!
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    RestoreJob(
                        backup_id=b1_id,
                        mode=RestoreMode.LIVE.value,
                        target_layer=BackupLayer.LAYER1.value,
                        reason="forbidden layer1 live",
                        requested_by_user_id=user_id,
                    )
                )
                db.commit()

        with pytest.raises(IntegrityError):
            with sf() as db:
                db.add(
                    RestoreJob(
                        backup_id=b1_id,
                        mode=RestoreMode.STAGE.value,
                        target_layer=BackupLayer.LAYER2.value,
                        reason="forbidden layer2 stage",
                        requested_by_user_id=user_id,
                    )
                )
                db.commit()
    finally:
        engine.dispose()


def test_dual_layer_immutability_and_set_null_cascade_safety(tmp_path: Path) -> None:
    importlib.reload(guards_module)
    db_file = tmp_path / "guards.db"
    command.upgrade(_make_cfg(db_file), "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        user_id, app_row_id = _seed_user_and_app(sf)
        with sf() as db:
            sched = BackupSchedule(
                name="sched-1",
                layer=BackupScheduleLayer.LAYER2.value,
                app_row_id=app_row_id,
                app_id="akira",
                schedule_kind=BackupScheduleKind.INTERVAL_HOURS.value,
                interval_hours=24,
                created_by_user_id=user_id,
            )
            hook = AppBackupHookApproval(
                app_row_id=app_row_id,
                app_id="akira",
                service="db",
                manifest_version="1.0",
                hook_spec_json="{}",
                hook_spec_sha256="d" * 64,
                approved_by_user_id=user_id,
                reason="approved",
            )
            db.add_all([sched, hook])
            db.flush()
            backup = Backup(
                layer=BackupLayer.LAYER2.value,
                trigger_type=BackupTriggerType.SCHEDULED.value,
                schedule_id=sched.id,
                app_row_id=app_row_id,
                app_id="akira",
                hook_approval_id=hook.id,
                created_by_user_id=user_id,
            )
            db.add(backup)
            db.commit()
            backup_id, sched_id, hook_id = backup.id, sched.id, hook.id

        # Backup ORM delete blocked.
        with pytest.raises(BackupImmutabilityError):
            with sf() as db:
                db.delete(db.get(Backup, backup_id))
                db.flush()

        # Backup raw SQL delete blocked.
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.execute(text("DELETE FROM backups WHERE id = :id"), {"id": backup_id})
                db.commit()

        # Valid monotonic transitions: queued -> running -> succeeded.
        with sf() as db:
            b = db.get(Backup, backup_id)
            assert b is not None
            b.status = BackupStatus.RUNNING.value
            db.commit()
        with sf() as db:
            b = db.get(Backup, backup_id)
            assert b is not None
            b.status = BackupStatus.SUCCEEDED.value
            b.restic_snapshot_id = "snap-ok-1"
            db.commit()

        # Succeeded backup permits verification timestamps and prune.
        with sf() as db:
            b = db.get(Backup, backup_id)
            assert b is not None
            b.last_verified_at = datetime.now(timezone.utc)
            b.restore_verified_at = datetime.now(timezone.utc)
            db.commit()

        # Succeeded backup forbids changing snapshot_id (ORM and raw SQL).
        with pytest.raises(BackupImmutabilityError):
            with sf() as db:
                b = db.get(Backup, backup_id)
                assert b is not None
                b.restic_snapshot_id = "tampered"
                db.flush()
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.execute(
                    text("UPDATE backups SET restic_snapshot_id = 'tampered' WHERE id = :id"),
                    {"id": backup_id},
                )
                db.commit()

        # Create restore_job and advance to succeeded.
        with sf() as db:
            rj = RestoreJob(
                backup_id=backup_id,
                mode=RestoreMode.DRILL.value,
                target_layer=BackupLayer.LAYER2.value,
                app_row_id=app_row_id,
                app_id="akira",
                reason="drill",
                requested_by_user_id=user_id,
            )
            db.add(rj)
            db.commit()
            rj_id = rj.id
        with sf() as db:
            rj = db.get(RestoreJob, rj_id)
            assert rj is not None
            rj.status = RestoreStatus.RUNNING.value
            db.commit()
        with sf() as db:
            rj = db.get(RestoreJob, rj_id)
            assert rj is not None
            rj.status = RestoreStatus.SUCCEEDED.value
            db.commit()

        # RestoreJob terminal edit & delete blocked.
        with pytest.raises(BackupImmutabilityError):
            with sf() as db:
                rj = db.get(RestoreJob, rj_id)
                assert rj is not None
                rj.error_summary = "tampered"
                db.flush()
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.execute(text("DELETE FROM restore_jobs WHERE id = :id"), {"id": rj_id})
                db.commit()

        # Transition backup succeeded -> pruned; further edits blocked.
        with sf() as db:
            b = db.get(Backup, backup_id)
            assert b is not None
            b.status = BackupStatus.PRUNED.value
            b.pruned_at = datetime.now(timezone.utc)
            db.commit()
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.execute(
                    text("UPDATE backups SET last_verified_at = '2026-12-28 00:00:00' WHERE id = :id"),
                    {"id": backup_id},
                )
                db.commit()

        # Direct ORM delete on AppBackupHookApproval blocked.
        with pytest.raises(BackupImmutabilityError):
            with sf() as db:
                db.delete(db.get(AppBackupHookApproval, hook_id))
                db.flush()

        # Revoke once succeeds; un-revoke / re-revoke blocked (ORM & SQL).
        with sf() as db:
            h = db.get(AppBackupHookApproval, hook_id)
            assert h is not None
            h.revoked_at = datetime.now(timezone.utc)
            h.revoked_by_user_id = user_id
            db.commit()
        with pytest.raises(BackupImmutabilityError):
            with sf() as db:
                h = db.get(AppBackupHookApproval, hook_id)
                assert h is not None
                h.revoked_at = None
                h.revoked_by_user_id = None
                db.flush()
        with pytest.raises(IntegrityError):
            with sf() as db:
                db.execute(
                    text("UPDATE app_backup_hook_approvals SET reason = 'edit' WHERE id = :id"),
                    {"id": hook_id},
                )
                db.commit()

        # Deleting schedule & app cleanly triggers ON DELETE SET NULL on pruned backup & terminal restore_job
        # and ON DELETE CASCADE on app_backup_hook_approvals without tripping immutability triggers!
        with sf() as db:
            db.execute(text("DELETE FROM backup_schedules WHERE id = :id"), {"id": sched_id})
            db.execute(text("DELETE FROM apps WHERE id = :id"), {"id": app_row_id})
            db.commit()

        with sf() as db:
            b_after = db.get(Backup, backup_id)
            assert b_after is not None
            assert b_after.schedule_id is None
            assert b_after.app_row_id is None
            assert b_after.hook_approval_id is None
            assert b_after.app_id == "akira"  # slug preserved!
            rj_after = db.get(RestoreJob, rj_id)
            assert rj_after is not None
            assert rj_after.app_row_id is None
            assert db.get(AppBackupHookApproval, hook_id) is None
    finally:
        engine.dispose()
