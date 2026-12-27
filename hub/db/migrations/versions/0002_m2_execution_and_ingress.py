"""M2 execution, ingress routes, port approvals, locks, and deployment provenance triggers.

Revision ID: 0002_m2_execution_and_ingress
Revises: 0001_initial_schema
Create Date: 2026-12-27 22:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0002_m2_execution_and_ingress"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _m1_apps_table_definition() -> sa.Table:
    metadata = sa.MetaData()
    return sa.Table(
        "apps",
        metadata,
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
        sa.CheckConstraint("source_type IN ('git', 'oci')", name="ck_apps_source_type"),
        sa.CheckConstraint(
            "desired_state IN ('registered', 'running', 'stopped', 'unregistered')",
            name="ck_apps_desired_state",
        ),
        sa.CheckConstraint(
            "actual_state IN ('registered', 'deploying', 'running_healthy', "
            "'degraded', 'stopped', 'failed', 'unknown', 'unregistered')",
            name="ck_apps_actual_state",
        ),
        sa.CheckConstraint("routing_enabled = 0", name="ck_apps_routing_disabled_m1"),
        sa.PrimaryKeyConstraint("id"),
    )


def _m2_apps_table_definition() -> sa.Table:
    metadata = sa.MetaData()
    return sa.Table(
        "apps",
        metadata,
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
        sa.Column("active_deployment_id", sa.String(length=36), nullable=True),
        sa.Column("last_inspected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("source_type IN ('git', 'oci')", name="ck_apps_source_type"),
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
            "routing_enabled = 0 OR (subdomain IS NOT NULL AND unregistered_at IS NULL AND purged_at IS NULL)",
            name="ck_apps_routing_requires_subdomain",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def upgrade() -> None:
    """Apply M2 schema updates, new tables, partial indexes, and provenance triggers."""
    op.drop_index("uq_apps_active_subdomain", table_name="apps")
    op.drop_index("uq_apps_active_app_id", table_name="apps")
    op.drop_index("ix_apps_created_id", table_name="apps")

    with op.batch_alter_table(
        "apps",
        recreate="always",
        copy_from=_m1_apps_table_definition(),
    ) as batch_op:
        batch_op.drop_constraint("ck_apps_routing_disabled_m1", type_="check")
        batch_op.add_column(sa.Column("active_deployment_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("last_inspected_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_check_constraint(
            "ck_apps_routing_requires_subdomain",
            "routing_enabled = 0 OR (subdomain IS NOT NULL AND unregistered_at IS NULL AND purged_at IS NULL)",
        )

    op.create_index("ix_apps_created_id", "apps", ["created_at", "id"], unique=False)
    op.create_index(
        "ix_apps_active_deployment_id",
        "apps",
        ["active_deployment_id"],
        unique=False,
    )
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
        "deployments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'queued'"),
            nullable=False,
        ),
        sa.Column("trigger_actor_id", sa.String(length=36), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.String(length=512), nullable=False),
        sa.Column("source_ref", sa.String(length=128), nullable=False),
        sa.Column("source_revision", sa.String(length=71), nullable=True),
        sa.Column("manifest_version", sa.String(length=16), nullable=False),
        sa.Column("manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("compose_sha256", sa.String(length=64), nullable=False),
        sa.Column("override_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "effective_config_json",
            sa.Text(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("override_yaml", sa.Text(), nullable=True),
        sa.Column(
            "image_tags_json",
            sa.Text(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("rollback_of_deployment_id", sa.String(length=36), nullable=True),
        sa.Column("failure_phase", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.String(length=512), nullable=True),
        sa.Column("log_tail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "action IN ('deploy', 'start', 'restart', 'rollback')",
            name="ck_deployments_action",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_deployments_status",
        ),
        sa.CheckConstraint(
            "source_type IN ('git', 'oci')",
            name="ck_deployments_source_type",
        ),
        sa.CheckConstraint(
            "failure_phase IS NULL OR failure_phase IN ("
            "'preflight', 'validation', 'source', 'secrets', 'override', "
            "'compose_config', 'build', 'pull', 'up', 'healthcheck', 'caddy', 'agent_error')",
            name="ck_deployments_failure_phase",
        ),
        sa.CheckConstraint(
            "(action = 'rollback' AND rollback_of_deployment_id IS NOT NULL) OR "
            "(action != 'rollback' AND rollback_of_deployment_id IS NULL)",
            name="ck_deployments_rollback_ref",
        ),
        sa.CheckConstraint(
            "length(manifest_sha256) = 64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_deployments_manifest_sha256",
        ),
        sa.CheckConstraint(
            "length(compose_sha256) = 64 AND compose_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_deployments_compose_sha256",
        ),
        sa.CheckConstraint(
            "override_sha256 IS NULL OR "
            "(length(override_sha256) = 64 AND override_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_deployments_override_sha256",
        ),
        sa.CheckConstraint(
            "source_revision IS NULL OR "
            "(length(source_revision) = 40 AND source_revision NOT GLOB '*[^0-9a-f]*') OR "
            "(length(source_revision) = 71 AND substr(source_revision, 1, 7) = 'sha256:' "
            "AND substr(source_revision, 8) NOT GLOB '*[^0-9a-f]*')",
            name="ck_deployments_source_revision",
        ),
        sa.CheckConstraint(
            "log_tail IS NULL OR length(CAST(log_tail AS BLOB)) <= 65536",
            name="ck_deployments_log_tail_size",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["rollback_of_deployment_id"],
            ["deployments.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["trigger_actor_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_deployments_active_per_app",
        "deployments",
        ["app_row_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_deployments_created_id",
        "deployments",
        ["created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_deployments_app_created_id",
        "deployments",
        ["app_row_id", "created_at", "id"],
        unique=False,
    )

    op.create_table(
        "routes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("subdomain", sa.String(length=63), nullable=False),
        sa.Column("hostname", sa.String(length=253), nullable=False),
        sa.Column("upstream_service", sa.String(length=64), nullable=False),
        sa.Column("upstream_host", sa.String(length=64), nullable=False),
        sa.Column("internal_port", sa.Integer(), nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "tls_mode",
            sa.String(length=16),
            server_default=sa.text("'internal'"),
            nullable=False,
        ),
        sa.Column(
            "sync_status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("snippet_sha256", sa.String(length=64), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "internal_port BETWEEN 1 AND 65535",
            name="ck_routes_internal_port",
        ),
        sa.CheckConstraint(
            "tls_mode IN ('internal', 'acme', 'http_only')",
            name="ck_routes_tls_mode",
        ),
        sa.CheckConstraint(
            "sync_status IN ('pending', 'synced', 'removed', 'error')",
            name="ck_routes_sync_status",
        ),
        sa.CheckConstraint(
            "snippet_sha256 IS NULL OR "
            "(length(snippet_sha256) = 64 AND snippet_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_routes_snippet_sha256",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("app_row_id", name="uq_routes_app_row_id"),
    )
    op.create_index(
        "uq_routes_active_hostname",
        "routes",
        ["hostname"],
        unique=True,
        sqlite_where=sa.text("enabled = 1"),
    )
    op.create_index("ix_routes_created_id", "routes", ["created_at", "id"], unique=False)

    op.create_table(
        "app_port_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("port_name", sa.String(length=64), nullable=False),
        sa.Column("service", sa.String(length=64), nullable=False),
        sa.Column("container_port", sa.Integer(), nullable=False),
        sa.Column("protocol", sa.String(length=8), nullable=False),
        sa.Column("host_port", sa.Integer(), nullable=False),
        sa.Column(
            "host_bind_ip",
            sa.String(length=45),
            server_default=sa.text("'127.0.0.1'"),
            nullable=False,
        ),
        sa.Column(
            "bind_scope",
            sa.String(length=20),
            server_default=sa.text("'loopback'"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("approved_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "container_port BETWEEN 1 AND 65535",
            name="ck_port_approvals_container_port",
        ),
        sa.CheckConstraint(
            "protocol IN ('tcp', 'udp')",
            name="ck_port_approvals_protocol",
        ),
        sa.CheckConstraint(
            "host_port BETWEEN 1 AND 65535 AND host_port NOT IN (80, 443)",
            name="ck_port_approvals_host_port",
        ),
        sa.CheckConstraint(
            "bind_scope IN ('loopback', 'lan', 'vpn', 'all_interfaces')",
            name="ck_port_approvals_bind_scope",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_port_approvals_active_target",
        "app_port_approvals",
        ["app_row_id", "service", "container_port", "protocol"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index(
        "uq_port_approvals_active_host_bind",
        "app_port_approvals",
        ["host_bind_ip", "host_port", "protocol"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index(
        "ix_port_approvals_created_id",
        "app_port_approvals",
        ["created_at", "id"],
        unique=False,
    )

    op.create_table(
        "app_operation_locks",
        sa.Column("app_row_id", sa.String(length=36), nullable=False),
        sa.Column("operation", sa.String(length=24), nullable=False),
        sa.Column("owner_request_id", sa.String(length=64), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "operation IN ('deploy', 'start', 'stop', 'restart', 'rollback', 'purge', 'route_sync')",
            name="ck_app_operation_locks_operation",
        ),
        sa.CheckConstraint(
            "expires_at > acquired_at",
            name="ck_app_operation_locks_expiry",
        ),
        sa.ForeignKeyConstraint(["app_row_id"], ["apps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("app_row_id"),
    )

    op.execute(
        """
        CREATE TRIGGER trg_deployments_prevent_update_terminal
        BEFORE UPDATE ON deployments
        WHEN OLD.status IN ('succeeded', 'failed')
        BEGIN
            SELECT RAISE(ABORT, 'deployments in terminal status are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_deployments_prevent_origin_mutation
        BEFORE UPDATE ON deployments
        WHEN OLD.id IS NOT NEW.id
          OR OLD.app_row_id IS NOT NEW.app_row_id
          OR OLD.app_id IS NOT NEW.app_id
          OR OLD.action IS NOT NEW.action
          OR OLD.trigger_actor_id IS NOT NEW.trigger_actor_id
          OR OLD.source_type IS NOT NEW.source_type
          OR OLD.source_url IS NOT NEW.source_url
          OR OLD.source_ref IS NOT NEW.source_ref
          OR OLD.manifest_version IS NOT NEW.manifest_version
          OR OLD.manifest_sha256 IS NOT NEW.manifest_sha256
          OR OLD.compose_sha256 IS NOT NEW.compose_sha256
          OR OLD.rollback_of_deployment_id IS NOT NEW.rollback_of_deployment_id
          OR OLD.created_at IS NOT NEW.created_at
        BEGIN
            SELECT RAISE(ABORT, 'deployments origin columns are immutable');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_deployments_prevent_status_regression
        BEFORE UPDATE OF status ON deployments
        WHEN NOT (
            (OLD.status = 'queued' AND NEW.status IN ('queued', 'running', 'failed'))
            OR (OLD.status = 'running' AND NEW.status IN ('running', 'succeeded', 'failed'))
        )
        BEGIN
            SELECT RAISE(ABORT, 'deployments status transition is invalid');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_deployments_prevent_delete
        BEFORE DELETE ON deployments
        BEGIN
            SELECT RAISE(ABORT, 'deployments records are immutable: deletes are forbidden');
        END;
        """
    )


def downgrade() -> None:
    """Revert M2 schema objects and restore the exact M1 apps schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_deployments_prevent_delete;")
    op.execute("DROP TRIGGER IF EXISTS trg_deployments_prevent_status_regression;")
    op.execute("DROP TRIGGER IF EXISTS trg_deployments_prevent_origin_mutation;")
    op.execute("DROP TRIGGER IF EXISTS trg_deployments_prevent_update_terminal;")

    op.drop_table("app_operation_locks")

    op.drop_index("ix_port_approvals_created_id", table_name="app_port_approvals")
    op.drop_index("uq_port_approvals_active_host_bind", table_name="app_port_approvals")
    op.drop_index("uq_port_approvals_active_target", table_name="app_port_approvals")
    op.drop_table("app_port_approvals")

    op.drop_index("ix_routes_created_id", table_name="routes")
    op.drop_index("uq_routes_active_hostname", table_name="routes")
    op.drop_table("routes")

    op.drop_index("ix_deployments_app_created_id", table_name="deployments")
    op.drop_index("ix_deployments_created_id", table_name="deployments")
    op.drop_index("uq_deployments_active_per_app", table_name="deployments")
    op.drop_table("deployments")

    op.drop_index("uq_apps_active_subdomain", table_name="apps")
    op.drop_index("uq_apps_active_app_id", table_name="apps")
    op.drop_index("ix_apps_active_deployment_id", table_name="apps")
    op.drop_index("ix_apps_created_id", table_name="apps")

    with op.batch_alter_table(
        "apps",
        recreate="always",
        copy_from=_m2_apps_table_definition(),
    ) as batch_op:
        batch_op.drop_constraint("ck_apps_routing_requires_subdomain", type_="check")
        batch_op.drop_column("purged_at")
        batch_op.drop_column("last_inspected_at")
        batch_op.drop_column("active_deployment_id")
        batch_op.create_check_constraint("ck_apps_routing_disabled_m1", "routing_enabled = 0")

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
