"""Unit tests for stdlib BackupScheduler, next_run_at math, and SYSTEM audit attribution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from alembic import command
from alembic.config import Config
from sqlalchemy import select

from hub.auth.service import bootstrap_admin
from hub.backups.scheduler import BackupScheduler, compute_next_run_at
from hub.backups.service import BackupCoordinator
from hub.config.settings import Settings
from hub.db import create_db_engine, create_session_factory, ensure_wal_mode, reset_session_factory
from hub.db.models.audit_event import AuditActorType, AuditEvent
from hub.db.models.backup import BACKUP_SCHEDULER_ACTOR_ID, BackupSchedule, BackupScheduleLastStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"


class _FakeAgent:
    def __init__(self) -> None:
        self.prune_calls = 0

    def run_backup(self, params, **_kwargs):
        return {
            "snapshot_id": "12345678abcdef90",
            "repo_backend": "local",
            "size_bytes": 1024,
            "files_count": 2,
            "included_targets": ["staged/hub.db"],
        }

    def prune_backups(self, _params, **_kwargs):
        self.prune_calls += 1
        return {
            "dry_run": False,
            "pruned_snapshot_ids": [],
            "kept_count": 1,
            "removed_count": 0,
            "output_excerpt": "ok",
        }


def test_compute_next_run_at_interval_daily_and_weekly() -> None:
    # 2026-12-28 is a Monday (weekday() == 0).
    base = datetime(2026, 12, 28, 10, 15, 0, tzinfo=timezone.utc)
    assert compute_next_run_at("interval_hours", interval_hours=6, after_utc=base) == datetime(
        2026, 12, 28, 16, 15, 0, tzinfo=timezone.utc
    )
    assert compute_next_run_at("daily_utc", time_utc="12:00", after_utc=base) == datetime(
        2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc
    )
    assert compute_next_run_at("daily_utc", time_utc="09:00", after_utc=base) == datetime(
        2026, 12, 29, 9, 0, 0, tzinfo=timezone.utc
    )
    # Next Wednesday (weekday() == 2) at 03:30 UTC.
    assert compute_next_run_at("weekly_utc", time_utc="03:30", day_of_week=2, after_utc=base) == datetime(
        2026, 12, 30, 3, 30, 0, tzinfo=timezone.utc
    )
    # Past Monday 03:30 -> next Monday (7 days later).
    assert compute_next_run_at("weekly_utc", time_utc="03:30", day_of_week=0, after_utc=base) == datetime(
        2027, 1, 4, 3, 30, 0, tzinfo=timezone.utc
    )


def test_scheduler_skips_startup_burst_and_attributes_system_actor(tmp_path: Path) -> None:
    db_file = tmp_path / "hub.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            admin = bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
            overdue = datetime.now(timezone.utc) - timedelta(hours=3)
            sched = BackupSchedule(
                name="nightly-l1",
                enabled=True,
                layer="layer1",
                schedule_kind="interval_hours",
                interval_hours=24,
                keep_last=5,
                keep_daily=0,
                keep_weekly=0,
                keep_monthly=0,
                auto_prune=True,
                next_run_at=overdue,
                created_by_user_id=admin.id,
            )
            db.add(sched)
            db.commit()
            sched_id = sched.id

        settings = Settings(
            env="development",
            database_url=db_url,
            projects_root=tmp_path / "projects",
            cookie_secure=False,
            backup_staging_dir=tmp_path / "staging",
            backup_restore_drill_dir=tmp_path / "drills",
            restic_repository=tmp_path / "repo",
            restic_password_file=tmp_path / "pw",
            backup_scheduler_enabled=True,
            backup_scheduler_poll_s=5,
        )
        agent = _FakeAgent()
        coord = BackupCoordinator(
            session_factory=sf,
            settings=settings,
            agent_client_provider=lambda: agent,
        )
        now_box = [datetime.now(timezone.utc)]
        scheduler = BackupScheduler(
            session_factory=sf,
            coordinator=coord,
            settings=settings,
            clock=lambda: now_box[0],
        )

        # Startup advance moves overdue schedule strictly into the future (zero burst!).
        scheduler._advance_overdue_schedules()
        assert scheduler.run_due_once() == 0

        # Move clock forward past next_run_at -> dispatches exactly once.
        with sf() as db:
            s_row = db.get(BackupSchedule, sched_id)
            assert s_row is not None and s_row.next_run_at is not None
            now_box[0] = s_row.next_run_at + timedelta(seconds=1)
        assert scheduler.run_due_once() == 1
        time.sleep(0.25)
        coord.shutdown(wait=True)

        assert agent.prune_calls == 1
        with sf() as db:
            s_row = db.get(BackupSchedule, sched_id)
            assert s_row is not None
            assert s_row.last_status == BackupScheduleLastStatus.SUCCEEDED.value
            assert s_row.last_run_at is not None
            events = list(
                db.scalars(
                    select(AuditEvent).where(
                        AuditEvent.action.in_(("backup.succeeded", "backup.retention.pruned"))
                    )
                ).all()
            )
            assert len(events) == 2
            for ev in events:
                assert ev.actor_type == AuditActorType.SYSTEM.value
                assert ev.actor_id == BACKUP_SCHEDULER_ACTOR_ID
    finally:
        reset_session_factory()
        engine.dispose()


def test_scheduler_full_backup_partial_hook_drift_marks_failed_and_skips_auto_prune(tmp_path: Path) -> None:
    from hub.db.models.app import App
    from hub.db.models.backup import Backup, BackupStatus

    db_file = tmp_path / "hub.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        manifest_with_hook = """
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    type: git
    repository_url: https://github.com/example/akira.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 256
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
storage:
  - volume: akira_data
    mount_path: /data
    backup: true
backup:
  strategy: hook_plus_volume
  pre_backup_hook:
    service: web
    command:
      - redis-cli
      - SAVE
"""
        with sf() as db:
            admin = bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
            app_row = App(
                app_id="akira",
                name="Akira",
                source_type="git",
                source_url="https://github.com/example/akira.git",
                source_ref="main",
                manifest_version="1.0",
                manifest_yaml=manifest_with_hook,
                compose_yaml="services:\n  web:\n    image: busybox:1.36\n",
                desired_state="stopped",
                actual_state="registered",
            )
            db.add(app_row)
            sched = BackupSchedule(
                name="full-nightly",
                enabled=True,
                layer="full",
                schedule_kind="interval_hours",
                interval_hours=24,
                keep_last=3,
                keep_daily=0,
                keep_weekly=0,
                keep_monthly=0,
                auto_prune=True,
                next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1),
                created_by_user_id=admin.id,
            )
            db.add(sched)
            db.commit()
            sched_id = sched.id

        settings = Settings(
            env="development",
            database_url=db_url,
            projects_root=tmp_path / "projects",
            cookie_secure=False,
            backup_staging_dir=tmp_path / "staging",
            backup_restore_drill_dir=tmp_path / "drills",
            restic_repository=tmp_path / "repo",
            restic_password_file=tmp_path / "pw",
            backup_scheduler_enabled=True,
        )
        agent = _FakeAgent()
        coord = BackupCoordinator(
            session_factory=sf,
            settings=settings,
            agent_client_provider=lambda: agent,
        )
        scheduler = BackupScheduler(
            session_factory=sf,
            coordinator=coord,
            settings=settings,
        )
        assert scheduler.run_due_once() == 1
        time.sleep(0.25)
        coord.shutdown(wait=True)

        assert agent.prune_calls == 0
        with sf() as db:
            s_row = db.get(BackupSchedule, sched_id)
            assert s_row is not None
            assert s_row.last_status == BackupScheduleLastStatus.FAILED.value
            rows = list(db.scalars(select(Backup).where(Backup.schedule_id == sched_id)).all())
            by_layer = {r.layer: r for r in rows}
            assert by_layer["layer1"].status == BackupStatus.SUCCEEDED.value
            assert by_layer["layer2"].status == BackupStatus.FAILED.value
    finally:
        reset_session_factory()
        engine.dispose()
