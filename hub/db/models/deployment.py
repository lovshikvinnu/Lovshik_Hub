"""Immutable deployment provenance ORM model and lifecycle enumerations."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class DeploymentAction(StrEnum):
    """Supported deployment lifecycle actions."""

    DEPLOY = "deploy"
    START = "start"
    RESTART = "restart"
    ROLLBACK = "rollback"


class DeploymentStatus(StrEnum):
    """Monotonic deployment execution statuses."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class DeploymentFailurePhase(StrEnum):
    """Classified phase where a deployment failed."""

    PREFLIGHT = "preflight"
    VALIDATION = "validation"
    SOURCE = "source"
    SECRETS = "secrets"
    OVERRIDE = "override"
    COMPOSE_CONFIG = "compose_config"
    BUILD = "build"
    PULL = "pull"
    UP = "up"
    HEALTHCHECK = "healthcheck"
    CADDY = "caddy"
    AGENT_ERROR = "agent_error"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Deployment(Base):
    """Append/transition-only deployment record retaining origin provenance."""

    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(
            "action IN ('deploy', 'start', 'restart', 'rollback')",
            name="ck_deployments_action",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_deployments_status",
        ),
        CheckConstraint(
            "source_type IN ('git', 'oci')",
            name="ck_deployments_source_type",
        ),
        CheckConstraint(
            "failure_phase IS NULL OR failure_phase IN ("
            "'preflight', 'validation', 'source', 'secrets', 'override', "
            "'compose_config', 'build', 'pull', 'up', 'healthcheck', 'caddy', 'agent_error')",
            name="ck_deployments_failure_phase",
        ),
        CheckConstraint(
            "(action = 'rollback' AND rollback_of_deployment_id IS NOT NULL) OR "
            "(action != 'rollback' AND rollback_of_deployment_id IS NULL)",
            name="ck_deployments_rollback_ref",
        ),
        CheckConstraint(
            "length(manifest_sha256) = 64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_deployments_manifest_sha256",
        ),
        CheckConstraint(
            "length(compose_sha256) = 64 AND compose_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_deployments_compose_sha256",
        ),
        CheckConstraint(
            "override_sha256 IS NULL OR "
            "(length(override_sha256) = 64 AND override_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_deployments_override_sha256",
        ),
        CheckConstraint(
            "source_revision IS NULL OR "
            "(length(source_revision) = 40 AND source_revision NOT GLOB '*[^0-9a-f]*') OR "
            "(length(source_revision) = 71 AND substr(source_revision, 1, 7) = 'sha256:' "
            "AND substr(source_revision, 8) NOT GLOB '*[^0-9a-f]*')",
            name="ck_deployments_source_revision",
        ),
        CheckConstraint(
            "log_tail IS NULL OR length(CAST(log_tail AS BLOB)) <= 65536",
            name="ck_deployments_log_tail_size",
        ),
        Index(
            "uq_deployments_active_per_app",
            "app_row_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_deployments_created_id", "created_at", "id"),
        Index("ix_deployments_app_created_id", "app_row_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    app_row_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="RESTRICT"),
        nullable=False,
    )
    app_id: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=DeploymentStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    trigger_actor_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    source_revision: Mapped[str | None] = mapped_column(String(71), nullable=True)
    manifest_version: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    compose_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    override_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    effective_config_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default=text("'{}'"),
    )
    override_yaml: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_tags_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default=text("'[]'"),
    )
    rollback_of_deployment_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("deployments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    failure_phase: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(512), nullable=True)
    log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
