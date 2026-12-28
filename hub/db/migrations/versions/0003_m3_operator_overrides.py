"""M3 append-only versioned operator configuration overrides table and triggers.

Revision ID: 0003_m3_operator_overrides
Revises: 0002_m2_execution_and_ingress
Create Date: 2026-12-28 09:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0003_m3_operator_overrides"
down_revision: str | Sequence[str] | None = "0002_m2_execution_and_ingress"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create app_config_overrides, partial unique index, cursor indexes, and triggers."""
    op.create_table(
        "app_config_overrides",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("overrides_json", sa.Text(), nullable=False),
        sa.Column("overrides_sha256", sa.String(length=64), nullable=False),
        sa.Column("changed_fields_json", sa.Text(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("version >= 1", name="ck_app_overrides_version"),
        sa.CheckConstraint(
            "length(overrides_sha256) = 64 AND overrides_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_app_overrides_sha256",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_app_overrides_reason_nonempty",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("app_row_id", "version", name="uq_app_overrides_app_version"),
    )
    op.create_index(
        "uq_app_overrides_active",
        "app_config_overrides",
        ["app_row_id"],
        unique=True,
        sqlite_where=sa.text("superseded_at IS NULL"),
    )
    op.create_index(
        "ix_app_overrides_created_id",
        "app_config_overrides",
        ["created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_app_overrides_app_created_id",
        "app_config_overrides",
        ["app_row_id", "created_at", "id"],
        unique=False,
    )

    op.execute(
        """
        CREATE TRIGGER trg_app_overrides_prevent_mutation
        BEFORE UPDATE ON app_config_overrides
        WHEN OLD.id IS NOT NEW.id
          OR OLD.app_row_id IS NOT NEW.app_row_id
          OR OLD.app_id IS NOT NEW.app_id
          OR OLD.version IS NOT NEW.version
          OR OLD.overrides_json IS NOT NEW.overrides_json
          OR OLD.overrides_sha256 IS NOT NEW.overrides_sha256
          OR OLD.changed_fields_json IS NOT NEW.changed_fields_json
          OR OLD.reason IS NOT NEW.reason
          OR OLD.created_by_user_id IS NOT NEW.created_by_user_id
          OR OLD.created_at IS NOT NEW.created_at
        BEGIN
            SELECT RAISE(ABORT, 'app_config_overrides columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_app_overrides_prevent_resupersede
        BEFORE UPDATE OF superseded_at ON app_config_overrides
        WHEN OLD.superseded_at IS NOT NULL OR NEW.superseded_at IS NULL
        BEGIN
            SELECT RAISE(ABORT, 'app_config_overrides superseded_at can only transition once from NULL to non-NULL');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_app_overrides_prevent_delete
        BEFORE DELETE ON app_config_overrides
        BEGIN
            SELECT RAISE(ABORT, 'app_config_overrides records are immutable: deletes are forbidden');
        END;
        """
    )


def downgrade() -> None:
    """Drop app_config_overrides triggers, indexes, and table."""
    op.execute("DROP TRIGGER IF EXISTS trg_app_overrides_prevent_delete;")
    op.execute("DROP TRIGGER IF EXISTS trg_app_overrides_prevent_resupersede;")
    op.execute("DROP TRIGGER IF EXISTS trg_app_overrides_prevent_mutation;")

    op.drop_index("ix_app_overrides_app_created_id", table_name="app_config_overrides")
    op.drop_index("ix_app_overrides_created_id", table_name="app_config_overrides")
    op.drop_index("uq_app_overrides_active", table_name="app_config_overrides")
    op.drop_table("app_config_overrides")
