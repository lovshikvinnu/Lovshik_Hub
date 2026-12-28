"""M5 backup, backup schedule, hook approval, and restore job ORM models and enums."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime

# Paired with AuditActorType.SYSTEM in M5-T3; do NOT alter AuditActorType.
BACKUP_SCHEDULER_ACTOR_ID = "backup-scheduler"


class BackupLayer(StrEnum):
    """Backup target layer."""

    LAYER1 = "layer1"
    LAYER2 = "layer2"


class BackupScheduleLayer(StrEnum):
    """Backup schedule target scope."""

    LAYER1 = "layer1"
    LAYER2 = "layer2"
    FULL = "full"


class BackupTriggerType(StrEnum):
    """How a backup run was initiated."""

    MANUAL = "manual"
    SCHEDULED = "scheduled"
    PRE_RESTORE_SAFETY = "pre_restore_safety"


class BackupRepoBackend(StrEnum):
    """Restic repository backend identifier (local only in M5; s3 reserved for M7)."""

    LOCAL = "local"
    S3 = "s3"


class BackupStatus(StrEnum):
    """Monotonic lifecycle states for a backup record."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PRUNED = "pruned"


class BackupScheduleKind(StrEnum):
    """Supported UTC backup schedule cadences."""

    INTERVAL_HOURS = "interval_hours"
    DAILY_UTC = "daily_utc"
    WEEKLY_UTC = "weekly_utc"


class BackupScheduleLastStatus(StrEnum):
    """Terminal result of the most recent scheduled run."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


class RestoreMode(StrEnum):
    """Supported restore execution modes."""

    DRILL = "drill"
    STAGE = "stage"
    LIVE = "live"


class RestoreStatus(StrEnum):
    """Monotonic lifecycle states for a restore job."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class BackupSchedule(Base):
    """Persisted backup schedule and retention policy."""

    __tablename__ = "backup_schedules"
    __table_args__ = (
        CheckConstraint(
            "layer IN ('layer1', 'layer2', 'full')",
            name="ck_backup_schedules_layer",
        ),
        CheckConstraint(
            "schedule_kind IN ('interval_hours', 'daily_utc', 'weekly_utc')",
            name="ck_backup_schedules_kind",
        ),
        CheckConstraint(
            "interval_hours IS NULL OR (interval_hours BETWEEN 1 AND 720)",
            name="ck_backup_schedules_interval_hours",
        ),
        CheckConstraint(
            "time_utc IS NULL OR (time_utc GLOB '[0-2][0-9]:[0-5][0-9]' "
            "AND CAST(substr(time_utc, 1, 2) AS INTEGER) <= 23)",
            name="ck_backup_schedules_time_utc",
        ),
        CheckConstraint(
            "day_of_week IS NULL OR (day_of_week BETWEEN 0 AND 6)",
            name="ck_backup_schedules_day_of_week",
        ),
        CheckConstraint("keep_last >= 1", name="ck_backup_schedules_keep_last"),
        CheckConstraint("keep_daily >= 0", name="ck_backup_schedules_keep_daily"),
        CheckConstraint("keep_weekly >= 0", name="ck_backup_schedules_keep_weekly"),
        CheckConstraint("keep_monthly >= 0", name="ck_backup_schedules_keep_monthly"),
        CheckConstraint(
            "last_status IS NULL OR last_status IN ('succeeded', 'failed')",
            name="ck_backup_schedules_last_status",
        ),
        CheckConstraint(
            "(layer = 'layer1' AND app_row_id IS NULL AND app_id IS NULL) OR "
            "(layer IN ('layer2', 'full') AND "
            "((app_row_id IS NULL AND app_id IS NULL) OR "
            "(app_row_id IS NOT NULL AND app_id IS NOT NULL)))",
            name="ck_backup_schedules_layer_app_pairing",
        ),
        CheckConstraint(
            "(schedule_kind = 'interval_hours' AND interval_hours IS NOT NULL "
            "AND time_utc IS NULL AND day_of_week IS NULL) OR "
            "(schedule_kind = 'daily_utc' AND interval_hours IS NULL "
            "AND time_utc IS NOT NULL AND day_of_week IS NULL) OR "
            "(schedule_kind = 'weekly_utc' AND interval_hours IS NULL "
            "AND time_utc IS NOT NULL AND day_of_week IS NOT NULL)",
            name="ck_backup_schedules_kind_params",
        ),
        Index("ix_backup_schedules_created_id", "created_at", "id"),
        Index("ix_backup_schedules_due", "enabled", "next_run_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    layer: Mapped[str] = mapped_column(String(16), nullable=False)
    app_row_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="CASCADE"),
        nullable=True,
    )
    app_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    schedule_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    interval_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_utc: Mapped[str | None] = mapped_column(String(5), nullable=True)
    day_of_week: Mapped[int | None] = mapped_column(Integer, nullable=True)
    keep_last: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=7,
        server_default=text("7"),
    )
    keep_daily: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=7,
        server_default=text("7"),
    )
    keep_weekly: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=4,
        server_default=text("4"),
    )
    keep_monthly: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=6,
        server_default=text("6"),
    )
    auto_prune: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_backup_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )


class AppBackupHookApproval(Base):
    """Append-only admin approval record for a Tier-1 pre_backup_hook spec."""

    __tablename__ = "app_backup_hook_approvals"
    __table_args__ = (
        CheckConstraint(
            "length(hook_spec_sha256) = 64 AND hook_spec_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_hook_approvals_sha256",
        ),
        CheckConstraint(
            "(revoked_at IS NULL AND revoked_by_user_id IS NULL) OR "
            "(revoked_at IS NOT NULL AND revoked_by_user_id IS NOT NULL)",
            name="ck_hook_approvals_revocation_pairing",
        ),
        Index(
            "uq_hook_approvals_active_service",
            "app_row_id",
            "service",
            unique=True,
            sqlite_where=text("revoked_at IS NULL"),
        ),
        Index("ix_hook_approvals_created_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    app_row_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="CASCADE"),
        nullable=False,
    )
    app_id: Mapped[str] = mapped_column(String(32), nullable=False)
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_version: Mapped[str] = mapped_column(String(16), nullable=False)
    hook_spec_json: Mapped[str] = mapped_column(Text, nullable=False)
    hook_spec_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )


class Backup(Base):
    """Immutable-provenance backup execution and Restic snapshot catalog record."""

    __tablename__ = "backups"
    __table_args__ = (
        CheckConstraint("layer IN ('layer1', 'layer2')", name="ck_backups_layer"),
        CheckConstraint(
            "trigger_type IN ('manual', 'scheduled', 'pre_restore_safety')",
            name="ck_backups_trigger_type",
        ),
        CheckConstraint(
            "repo_backend IN ('local', 's3')",
            name="ck_backups_repo_backend",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'pruned')",
            name="ck_backups_status",
        ),
        CheckConstraint(
            "hook_duration_ms IS NULL OR hook_duration_ms >= 0",
            name="ck_backups_hook_duration_ms",
        ),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="ck_backups_size_bytes"),
        CheckConstraint("files_count IS NULL OR files_count >= 0", name="ck_backups_files_count"),
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="ck_backups_duration_ms"),
        CheckConstraint(
            "(layer = 'layer1' AND app_row_id IS NULL AND app_id IS NULL) OR "
            "(layer = 'layer2' AND app_id IS NOT NULL)",
            name="ck_backups_layer_app_pairing",
        ),
        Index(
            "uq_backups_restic_snapshot_id",
            "restic_snapshot_id",
            unique=True,
            sqlite_where=text("restic_snapshot_id IS NOT NULL"),
        ),
        Index("ix_backups_created_id", "created_at", "id"),
        Index("ix_backups_app_created_id", "app_id", "created_at", "id"),
        Index("ix_backups_status_created_id", "status", "created_at", "id"),
        Index("ix_backups_group_id", "group_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    group_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    layer: Mapped[str] = mapped_column(String(16), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(24), nullable=False)
    schedule_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("backup_schedules.id", ondelete="SET NULL"),
        nullable=True,
    )
    app_row_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="SET NULL"),
        nullable=True,
    )
    app_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    restic_snapshot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    repo_backend: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=BackupRepoBackend.LOCAL.value,
        server_default=text("'local'"),
    )
    tags_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default=text("'[]'"),
    )
    included_targets_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default=text("'[]'"),
    )
    hook_approval_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("app_backup_hook_approvals.id", ondelete="SET NULL"),
        nullable=True,
    )
    hook_executed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    hook_exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hook_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=BackupStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    files_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(512), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    restore_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    pruned_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class RestoreJob(Base):
    """Immutable-provenance restore and drill verification job record."""

    __tablename__ = "restore_jobs"
    __table_args__ = (
        CheckConstraint("mode IN ('drill', 'stage', 'live')", name="ck_restore_jobs_mode"),
        CheckConstraint(
            "target_layer IN ('layer1', 'layer2')",
            name="ck_restore_jobs_target_layer",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_restore_jobs_status",
        ),
        CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ck_restore_jobs_duration_ms",
        ),
        CheckConstraint(
            "NOT (target_layer = 'layer1' AND mode = 'live')",
            name="ck_restore_jobs_no_layer1_live",
        ),
        CheckConstraint(
            "NOT (target_layer = 'layer2' AND mode = 'stage')",
            name="ck_restore_jobs_no_layer2_stage",
        ),
        Index("ix_restore_jobs_created_id", "created_at", "id"),
        Index("ix_restore_jobs_backup_created_id", "backup_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    backup_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("backups.id", ondelete="RESTRICT"),
        nullable=False,
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    target_layer: Mapped[str] = mapped_column(String(16), nullable=False)
    app_row_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="SET NULL"),
        nullable=True,
    )
    app_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_volumes_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default=text("'[]'"),
    )
    safety_backup_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("backups.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RestoreStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    verification_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default=text("'{}'"),
    )
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(512), nullable=True)
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    requested_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
