"""M5 backups, schedules, hook approvals, restore jobs, locks, and immutability triggers.

Revision ID: 0004_m5_backups_and_restore
Revises: 0003_m3_operator_overrides
Create Date: 2026-12-28 16:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0004_m5_backups_and_restore"
down_revision: str | Sequence[str] | None = "0003_m3_operator_overrides"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _app_operation_locks_table(operations_sql: str) -> sa.Table:
    metadata = sa.MetaData()
    return sa.Table(
        "app_operation_locks",
        metadata,
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("operation", sa.String(length=24), nullable=False),
        sa.Column("owner_request_id", sa.String(length=64), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"operation IN ({operations_sql})",
            name="ck_app_operation_locks_operation",
        ),
        sa.CheckConstraint(
            "expires_at > acquired_at",
            name="ck_app_operation_locks_expiry",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("app_row_id"),
    )


_M2_OPS = "'deploy', 'start', 'stop', 'restart', 'rollback', 'purge', 'route_sync'"
_M5_OPS = "'deploy', 'start', 'stop', 'restart', 'rollback', 'purge', 'route_sync', 'backup', 'restore'"


def upgrade() -> None:
    """Extend app_operation_locks and create M5 backup/restore tables and triggers."""
    with op.batch_alter_table(
        "app_operation_locks",
        recreate="always",
        copy_from=_app_operation_locks_table(_M2_OPS),
    ) as batch_op:
        batch_op.drop_constraint("ck_app_operation_locks_operation", type_="check")
        batch_op.create_check_constraint(
            "ck_app_operation_locks_operation",
            f"operation IN ({_M5_OPS})",
        )

    op.create_table(
        "backup_schedules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=True),
        sa.Column("app_id", sa.String(length=32), nullable=True),
        sa.Column("schedule_kind", sa.String(length=16), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=True),
        sa.Column("time_utc", sa.String(length=5), nullable=True),
        sa.Column("day_of_week", sa.Integer(), nullable=True),
        sa.Column("keep_last", sa.Integer(), server_default=sa.text("7"), nullable=False),
        sa.Column("keep_daily", sa.Integer(), server_default=sa.text("7"), nullable=False),
        sa.Column("keep_weekly", sa.Integer(), server_default=sa.text("4"), nullable=False),
        sa.Column("keep_monthly", sa.Integer(), server_default=sa.text("6"), nullable=False),
        sa.Column("auto_prune", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_backup_id", sa.String(length=36), nullable=True),
        sa.Column("last_status", sa.String(length=16), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("layer IN ('layer1', 'layer2', 'full')", name="ck_backup_schedules_layer"),
        sa.CheckConstraint(
            "schedule_kind IN ('interval_hours', 'daily_utc', 'weekly_utc')",
            name="ck_backup_schedules_kind",
        ),
        sa.CheckConstraint(
            "interval_hours IS NULL OR (interval_hours BETWEEN 1 AND 720)",
            name="ck_backup_schedules_interval_hours",
        ),
        sa.CheckConstraint(
            "time_utc IS NULL OR (time_utc GLOB '[0-2][0-9]:[0-5][0-9]' "
            "AND CAST(substr(time_utc, 1, 2) AS INTEGER) <= 23)",
            name="ck_backup_schedules_time_utc",
        ),
        sa.CheckConstraint(
            "day_of_week IS NULL OR (day_of_week BETWEEN 0 AND 6)",
            name="ck_backup_schedules_day_of_week",
        ),
        sa.CheckConstraint("keep_last >= 1", name="ck_backup_schedules_keep_last"),
        sa.CheckConstraint("keep_daily >= 0", name="ck_backup_schedules_keep_daily"),
        sa.CheckConstraint("keep_weekly >= 0", name="ck_backup_schedules_keep_weekly"),
        sa.CheckConstraint("keep_monthly >= 0", name="ck_backup_schedules_keep_monthly"),
        sa.CheckConstraint(
            "last_status IS NULL OR last_status IN ('succeeded', 'failed')",
            name="ck_backup_schedules_last_status",
        ),
        sa.CheckConstraint(
            "(layer = 'layer1' AND app_row_id IS NULL AND app_id IS NULL) OR "
            "(layer IN ('layer2', 'full') AND "
            "((app_row_id IS NULL AND app_id IS NULL) OR "
            "(app_row_id IS NOT NULL AND app_id IS NOT NULL)))",
            name="ck_backup_schedules_layer_app_pairing",
        ),
        sa.CheckConstraint(
            "(schedule_kind = 'interval_hours' AND interval_hours IS NOT NULL "
            "AND time_utc IS NULL AND day_of_week IS NULL) OR "
            "(schedule_kind = 'daily_utc' AND interval_hours IS NULL "
            "AND time_utc IS NOT NULL AND day_of_week IS NULL) OR "
            "(schedule_kind = 'weekly_utc' AND interval_hours IS NULL "
            "AND time_utc IS NOT NULL AND day_of_week IS NOT NULL)",
            name="ck_backup_schedules_kind_params",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index("ix_backup_schedules_created_id", "backup_schedules", ["created_at", "id"], unique=False)
    op.create_index("ix_backup_schedules_due", "backup_schedules", ["enabled", "next_run_at"], unique=False)

    op.create_table(
        "app_backup_hook_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("service", sa.String(length=64), nullable=False),
        sa.Column("manifest_version", sa.String(length=16), nullable=False),
        sa.Column("hook_spec_json", sa.Text(), nullable=False),
        sa.Column("hook_spec_sha256", sa.String(length=64), nullable=False),
        sa.Column("approved_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(hook_spec_sha256) = 64 AND hook_spec_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_hook_approvals_sha256",
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL AND revoked_by_user_id IS NULL) OR "
            "(revoked_at IS NOT NULL AND revoked_by_user_id IS NOT NULL)",
            name="ck_hook_approvals_revocation_pairing",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["approved_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_hook_approvals_active_service",
        "app_backup_hook_approvals",
        ["app_row_id", "service"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("ix_hook_approvals_created_id", "app_backup_hook_approvals", ["created_at", "id"], unique=False)

    op.create_table(
        "backups",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("trigger_type", sa.String(length=24), nullable=False),
        sa.Column("schedule_id", sa.String(length=36), nullable=True),
        sa.Column("app_row_id", sa.String(length=36), nullable=True),
        sa.Column("app_id", sa.String(length=32), nullable=True),
        sa.Column("restic_snapshot_id", sa.String(length=64), nullable=True),
        sa.Column("repo_backend", sa.String(length=16), server_default=sa.text("'local'"), nullable=False),
        sa.Column("tags_json", sa.Text(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("included_targets_json", sa.Text(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("hook_approval_id", sa.String(length=36), nullable=True),
        sa.Column("hook_executed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("hook_exit_code", sa.Integer(), nullable=True),
        sa.Column("hook_duration_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("files_count", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.String(length=512), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restore_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pruned_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("layer IN ('layer1', 'layer2')", name="ck_backups_layer"),
        sa.CheckConstraint(
            "trigger_type IN ('manual', 'scheduled', 'pre_restore_safety')",
            name="ck_backups_trigger_type",
        ),
        sa.CheckConstraint("repo_backend IN ('local', 's3')", name="ck_backups_repo_backend"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'pruned')",
            name="ck_backups_status",
        ),
        sa.CheckConstraint("hook_duration_ms IS NULL OR hook_duration_ms >= 0", name="ck_backups_hook_duration_ms"),
        sa.CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="ck_backups_size_bytes"),
        sa.CheckConstraint("files_count IS NULL OR files_count >= 0", name="ck_backups_files_count"),
        sa.CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="ck_backups_duration_ms"),
        sa.CheckConstraint(
            "(layer = 'layer1' AND app_row_id IS NULL AND app_id IS NULL) OR "
            "(layer = 'layer2' AND app_id IS NOT NULL)",
            name="ck_backups_layer_app_pairing",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["hook_approval_id"], ["app_backup_hook_approvals.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["schedule_id"], ["backup_schedules.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_backups_restic_snapshot_id",
        "backups",
        ["restic_snapshot_id"],
        unique=True,
        sqlite_where=sa.text("restic_snapshot_id IS NOT NULL"),
    )
    op.create_index("ix_backups_created_id", "backups", ["created_at", "id"], unique=False)
    op.create_index("ix_backups_app_created_id", "backups", ["app_id", "created_at", "id"], unique=False)
    op.create_index("ix_backups_status_created_id", "backups", ["status", "created_at", "id"], unique=False)
    op.create_index("ix_backups_group_id", "backups", ["group_id"], unique=False)

    op.create_table(
        "restore_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("backup_id", sa.String(length=36), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("target_layer", sa.String(length=16), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=True),
        sa.Column("app_id", sa.String(length=32), nullable=True),
        sa.Column("target_volumes_json", sa.Text(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("safety_backup_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("verification_json", sa.Text(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.String(length=512), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("requested_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode IN ('drill', 'stage', 'live')", name="ck_restore_jobs_mode"),
        sa.CheckConstraint("target_layer IN ('layer1', 'layer2')", name="ck_restore_jobs_target_layer"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_restore_jobs_status",
        ),
        sa.CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="ck_restore_jobs_duration_ms"),
        sa.CheckConstraint("NOT (target_layer = 'layer1' AND mode = 'live')", name="ck_restore_jobs_no_layer1_live"),
        sa.CheckConstraint("NOT (target_layer = 'layer2' AND mode = 'stage')", name="ck_restore_jobs_no_layer2_stage"),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["backup_id"], ["backups.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["safety_backup_id"], ["backups.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_restore_jobs_created_id", "restore_jobs", ["created_at", "id"], unique=False)
    op.create_index("ix_restore_jobs_backup_created_id", "restore_jobs", ["backup_id", "created_at", "id"], unique=False)

    # --- Immutability Triggers: backups ---
    op.execute(
        """
        CREATE TRIGGER trg_backups_prevent_delete
        BEFORE DELETE ON backups
        BEGIN
            SELECT RAISE(ABORT, 'backups records are immutable: deletes are forbidden');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_backups_prevent_origin_mutation
        BEFORE UPDATE ON backups
        WHEN OLD.id IS NOT NEW.id
          OR OLD.group_id IS NOT NEW.group_id
          OR OLD.layer IS NOT NEW.layer
          OR OLD.trigger_type IS NOT NEW.trigger_type
          OR OLD.app_id IS NOT NEW.app_id
          OR OLD.repo_backend IS NOT NEW.repo_backend
          OR OLD.reason IS NOT NEW.reason
          OR OLD.created_at IS NOT NEW.created_at
          OR (OLD.schedule_id IS NOT NEW.schedule_id AND NEW.schedule_id IS NOT NULL)
          OR (OLD.app_row_id IS NOT NEW.app_row_id AND NEW.app_row_id IS NOT NULL)
          OR (OLD.hook_approval_id IS NOT NEW.hook_approval_id AND NEW.hook_approval_id IS NOT NULL)
          OR (OLD.created_by_user_id IS NOT NEW.created_by_user_id AND NEW.created_by_user_id IS NOT NULL)
        BEGIN
            SELECT RAISE(ABORT, 'backups origin columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_backups_prevent_status_regression
        BEFORE UPDATE OF status ON backups
        WHEN NOT (
            (OLD.status = 'queued' AND NEW.status IN ('queued', 'running', 'failed')) OR
            (OLD.status = 'running' AND NEW.status IN ('running', 'succeeded', 'failed')) OR
            (OLD.status = 'succeeded' AND NEW.status IN ('succeeded', 'pruned')) OR
            (OLD.status = 'failed' AND NEW.status = 'failed') OR
            (OLD.status = 'pruned' AND NEW.status = 'pruned')
        )
        BEGIN
            SELECT RAISE(ABORT, 'backups status transition is forbidden');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_backups_prevent_update_succeeded
        BEFORE UPDATE ON backups
        WHEN OLD.status = 'succeeded'
          AND (
              OLD.restic_snapshot_id IS NOT NEW.restic_snapshot_id
              OR OLD.tags_json IS NOT NEW.tags_json
              OR OLD.included_targets_json IS NOT NEW.included_targets_json
              OR OLD.hook_executed IS NOT NEW.hook_executed
              OR OLD.hook_exit_code IS NOT NEW.hook_exit_code
              OR OLD.hook_duration_ms IS NOT NEW.hook_duration_ms
              OR OLD.size_bytes IS NOT NEW.size_bytes
              OR OLD.files_count IS NOT NEW.files_count
              OR OLD.duration_ms IS NOT NEW.duration_ms
              OR OLD.error_code IS NOT NEW.error_code
              OR OLD.error_summary IS NOT NEW.error_summary
              OR OLD.started_at IS NOT NEW.started_at
              OR OLD.completed_at IS NOT NEW.completed_at
          )
        BEGIN
            SELECT RAISE(ABORT, 'succeeded backup columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_backups_prevent_update_terminal
        BEFORE UPDATE ON backups
        WHEN OLD.status IN ('failed', 'pruned')
          AND (
              OLD.restic_snapshot_id IS NOT NEW.restic_snapshot_id
              OR OLD.tags_json IS NOT NEW.tags_json
              OR OLD.included_targets_json IS NOT NEW.included_targets_json
              OR OLD.hook_executed IS NOT NEW.hook_executed
              OR OLD.hook_exit_code IS NOT NEW.hook_exit_code
              OR OLD.hook_duration_ms IS NOT NEW.hook_duration_ms
              OR OLD.status IS NOT NEW.status
              OR OLD.size_bytes IS NOT NEW.size_bytes
              OR OLD.files_count IS NOT NEW.files_count
              OR OLD.duration_ms IS NOT NEW.duration_ms
              OR OLD.error_code IS NOT NEW.error_code
              OR OLD.error_summary IS NOT NEW.error_summary
              OR OLD.started_at IS NOT NEW.started_at
              OR OLD.completed_at IS NOT NEW.completed_at
              OR OLD.last_verified_at IS NOT NEW.last_verified_at
              OR OLD.restore_verified_at IS NOT NEW.restore_verified_at
              OR OLD.pruned_at IS NOT NEW.pruned_at
          )
        BEGIN
            SELECT RAISE(ABORT, 'terminal backup records cannot be modified');
        END;
        """
    )

    # --- Immutability Triggers: app_backup_hook_approvals (NO DELETE trigger; CASCADE allowed) ---
    op.execute(
        """
        CREATE TRIGGER trg_hook_approvals_prevent_mutation
        BEFORE UPDATE ON app_backup_hook_approvals
        WHEN OLD.id IS NOT NEW.id
          OR OLD.app_row_id IS NOT NEW.app_row_id
          OR OLD.app_id IS NOT NEW.app_id
          OR OLD.service IS NOT NEW.service
          OR OLD.manifest_version IS NOT NEW.manifest_version
          OR OLD.hook_spec_json IS NOT NEW.hook_spec_json
          OR OLD.hook_spec_sha256 IS NOT NEW.hook_spec_sha256
          OR OLD.approved_by_user_id IS NOT NEW.approved_by_user_id
          OR OLD.reason IS NOT NEW.reason
          OR OLD.approved_at IS NOT NEW.approved_at
          OR OLD.created_at IS NOT NEW.created_at
        BEGIN
            SELECT RAISE(ABORT, 'app_backup_hook_approvals columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_hook_approvals_prevent_rerevoke
        BEFORE UPDATE OF revoked_at, revoked_by_user_id ON app_backup_hook_approvals
        WHEN OLD.revoked_at IS NOT NULL
          OR OLD.revoked_by_user_id IS NOT NULL
          OR NEW.revoked_at IS NULL
          OR NEW.revoked_by_user_id IS NULL
        BEGIN
            SELECT RAISE(ABORT, 'app_backup_hook_approvals revocation can only transition once from NULL to non-NULL');
        END;
        """
    )

    # --- Immutability Triggers: restore_jobs ---
    op.execute(
        """
        CREATE TRIGGER trg_restore_jobs_prevent_delete
        BEFORE DELETE ON restore_jobs
        BEGIN
            SELECT RAISE(ABORT, 'restore_jobs records are immutable: deletes are forbidden');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_restore_jobs_prevent_origin_mutation
        BEFORE UPDATE ON restore_jobs
        WHEN OLD.id IS NOT NEW.id
          OR OLD.backup_id IS NOT NEW.backup_id
          OR OLD.mode IS NOT NEW.mode
          OR OLD.target_layer IS NOT NEW.target_layer
          OR OLD.app_id IS NOT NEW.app_id
          OR OLD.reason IS NOT NEW.reason
          OR OLD.requested_by_user_id IS NOT NEW.requested_by_user_id
          OR OLD.created_at IS NOT NEW.created_at
          OR (OLD.app_row_id IS NOT NEW.app_row_id AND NEW.app_row_id IS NOT NULL)
          OR (OLD.safety_backup_id IS NOT NEW.safety_backup_id AND NEW.safety_backup_id IS NOT NULL)
        BEGIN
            SELECT RAISE(ABORT, 'restore_jobs origin columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_restore_jobs_prevent_status_regression
        BEFORE UPDATE OF status ON restore_jobs
        WHEN NOT (
            (OLD.status = 'queued' AND NEW.status IN ('queued', 'running', 'failed')) OR
            (OLD.status = 'running' AND NEW.status IN ('running', 'succeeded', 'failed')) OR
            (OLD.status = 'succeeded' AND NEW.status = 'succeeded') OR
            (OLD.status = 'failed' AND NEW.status = 'failed')
        )
        BEGIN
            SELECT RAISE(ABORT, 'restore_jobs status transition is forbidden');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_restore_jobs_prevent_update_terminal
        BEFORE UPDATE ON restore_jobs
        WHEN OLD.status IN ('succeeded', 'failed')
          AND (
              OLD.target_volumes_json IS NOT NEW.target_volumes_json
              OR OLD.status IS NOT NEW.status
              OR OLD.verification_json IS NOT NEW.verification_json
              OR OLD.duration_ms IS NOT NEW.duration_ms
              OR OLD.error_code IS NOT NEW.error_code
              OR OLD.error_summary IS NOT NEW.error_summary
              OR OLD.started_at IS NOT NEW.started_at
              OR OLD.completed_at IS NOT NEW.completed_at
          )
        BEGIN
            SELECT RAISE(ABORT, 'terminal restore_jobs records cannot be modified');
        END;
        """
    )


def downgrade() -> None:
    """Drop M5 triggers/tables and revert app_operation_locks CHECK constraint."""
    for trigger_name in (
        "trg_restore_jobs_prevent_update_terminal",
        "trg_restore_jobs_prevent_status_regression",
        "trg_restore_jobs_prevent_origin_mutation",
        "trg_restore_jobs_prevent_delete",
        "trg_hook_approvals_prevent_rerevoke",
        "trg_hook_approvals_prevent_mutation",
        "trg_backups_prevent_update_terminal",
        "trg_backups_prevent_update_succeeded",
        "trg_backups_prevent_status_regression",
        "trg_backups_prevent_origin_mutation",
        "trg_backups_prevent_delete",
    ):
        op.execute(f"DROP TRIGGER IF EXISTS {trigger_name};")

    op.drop_index("ix_restore_jobs_backup_created_id", table_name="restore_jobs")
    op.drop_index("ix_restore_jobs_created_id", table_name="restore_jobs")
    op.drop_table("restore_jobs")

    op.drop_index("ix_backups_group_id", table_name="backups")
    op.drop_index("ix_backups_status_created_id", table_name="backups")
    op.drop_index("ix_backups_app_created_id", table_name="backups")
    op.drop_index("ix_backups_created_id", table_name="backups")
    op.drop_index("uq_backups_restic_snapshot_id", table_name="backups")
    op.drop_table("backups")

    op.drop_index("ix_hook_approvals_created_id", table_name="app_backup_hook_approvals")
    op.drop_index("uq_hook_approvals_active_service", table_name="app_backup_hook_approvals")
    op.drop_table("app_backup_hook_approvals")

    op.drop_index("ix_backup_schedules_due", table_name="backup_schedules")
    op.drop_index("ix_backup_schedules_created_id", table_name="backup_schedules")
    op.drop_table("backup_schedules")

    with op.batch_alter_table(
        "app_operation_locks",
        recreate="always",
        copy_from=_app_operation_locks_table(_M5_OPS),
    ) as batch_op:
        batch_op.drop_constraint("ck_app_operation_locks_operation", type_="check")
        batch_op.create_check_constraint(
            "ck_app_operation_locks_operation",
            f"operation IN ({_M2_OPS})",
        )
