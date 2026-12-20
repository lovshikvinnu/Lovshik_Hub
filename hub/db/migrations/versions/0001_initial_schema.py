"""Initial M1 database schema and SQLite audit immutability triggers.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-20 03:15:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create M1 tables, constraints, indexes, and append-only audit triggers."""
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            sa.String(length=16),
            server_default=sa.text("'admin'"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('admin')", name="ck_users_role_m1"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role", name="uq_users_single_admin_m1"),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )

    op.create_table(
        "sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index(
        "ix_sessions_user_revoked",
        "sessions",
        ["user_id", "revoked_at"],
        unique=False,
    )

    op.create_table(
        "apps",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.String(length=512), nullable=False),
        sa.Column("source_ref", sa.String(length=128), nullable=False),
        sa.Column("manifest_version", sa.String(length=16), nullable=False),
        sa.Column("manifest_yaml", sa.Text(), nullable=False),
        sa.Column("compose_yaml", sa.Text(), nullable=False),
        sa.Column("subdomain", sa.String(length=63), nullable=True),
        sa.Column(
            "routing_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "desired_state",
            sa.String(length=24),
            server_default=sa.text("'registered'"),
            nullable=False,
        ),
        sa.Column(
            "actual_state",
            sa.String(length=24),
            server_default=sa.text("'registered'"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unregistered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source_type IN ('git', 'oci')",
            name="ck_apps_source_type",
        ),
        sa.CheckConstraint(
            "desired_state IN ('registered', 'running', 'stopped', 'unregistered')",
            name="ck_apps_desired_state",
        ),
        sa.CheckConstraint(
            "actual_state IN ('registered', 'deploying', 'running_healthy', "
            "'degraded', 'stopped', 'failed', 'unknown', 'unregistered')",
            name="ck_apps_actual_state",
        ),
        sa.CheckConstraint(
            "routing_enabled = 0",
            name="ck_apps_routing_disabled_m1",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_apps_created_id", "apps", ["created_at", "id"], unique=False)
    op.create_index(
        "uq_apps_active_app_id",
        "apps",
        ["app_id"],
        unique=True,
        sqlite_where=sa.text("unregistered_at IS NULL"),
    )
    op.create_index(
        "uq_apps_active_subdomain",
        "apps",
        ["subdomain"],
        unique=True,
        sqlite_where=sa.text("unregistered_at IS NULL AND subdomain IS NOT NULL"),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("actor_type", sa.String(length=24), nullable=False),
        sa.Column("source_ip", sa.String(length=45), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column(
            "details_json",
            sa.Text(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('admin', 'user', 'api_token', 'cli', 'system', 'anonymous')",
            name="ck_audit_events_actor_type",
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure', 'denied')",
            name="ck_audit_events_outcome",
        ),
        sa.CheckConstraint(
            "(actor_type = 'anonymous' AND actor_id IS NULL) OR "
            "(actor_type != 'anonymous' AND actor_id IS NOT NULL)",
            name="ck_audit_events_actor_consistency",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_created_id",
        "audit_events",
        ["created_at", "id"],
        unique=False,
    )
    op.create_index("ix_audit_action", "audit_events", ["action"], unique=False)
    op.create_index(
        "ix_audit_target",
        "audit_events",
        ["target_type", "target_id"],
        unique=False,
    )

    op.execute(
        """
        CREATE TRIGGER trg_audit_events_prevent_update
        BEFORE UPDATE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only: updates are forbidden');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_prevent_delete
        BEFORE DELETE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only: deletes are forbidden');
        END;
        """
    )


def downgrade() -> None:
    """Remove append-only triggers and M1 tables created by this migration."""
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_prevent_delete;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_prevent_update;")

    op.drop_index("ix_audit_target", table_name="audit_events")
    op.drop_index("ix_audit_action", table_name="audit_events")
    op.drop_index("ix_audit_created_id", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("uq_apps_active_subdomain", table_name="apps")
    op.drop_index("uq_apps_active_app_id", table_name="apps")
    op.drop_index("ix_apps_created_id", table_name="apps")
    op.drop_table("apps")

    op.drop_index("ix_sessions_user_revoked", table_name="sessions")
    op.drop_table("sessions")

    op.drop_table("users")
