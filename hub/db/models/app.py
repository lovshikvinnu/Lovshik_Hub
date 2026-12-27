"""Registered application ORM model and lifecycle state contracts."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, Index, String, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class AppSourceType(StrEnum):
    """Supported application source kinds."""

    GIT = "git"
    OCI = "oci"


class AppDesiredState(StrEnum):
    """Contract-backed desired application states."""

    REGISTERED = "registered"
    RUNNING = "running"
    STOPPED = "stopped"
    UNREGISTERED = "unregistered"


class AppActualState(StrEnum):
    """Contract-backed actual application states."""

    REGISTERED = "registered"
    DEPLOYING = "deploying"
    RUNNING_HEALTHY = "running_healthy"
    DEGRADED = "degraded"
    STOPPED = "stopped"
    FAILED = "failed"
    UNKNOWN = "unknown"
    UNREGISTERED = "unregistered"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class App(Base):
    """Registered application record retaining raw contract documents."""

    __tablename__ = "apps"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('git', 'oci')",
            name="ck_apps_source_type",
        ),
        CheckConstraint(
            "desired_state IN ('registered', 'running', 'stopped', 'unregistered')",
            name="ck_apps_desired_state",
        ),
        CheckConstraint(
            "actual_state IN ('registered', 'deploying', 'running_healthy', "
            "'degraded', 'stopped', 'failed', 'unknown', 'unregistered')",
            name="ck_apps_actual_state",
        ),
        CheckConstraint(
            "routing_enabled = 0 OR (subdomain IS NOT NULL AND unregistered_at IS NULL AND purged_at IS NULL)",
            name="ck_apps_routing_requires_subdomain",
        ),
        Index(
            "uq_apps_active_app_id",
            "app_id",
            unique=True,
            sqlite_where=text("unregistered_at IS NULL"),
        ),
        Index(
            "uq_apps_active_subdomain",
            "subdomain",
            unique=True,
            sqlite_where=text("unregistered_at IS NULL AND subdomain IS NOT NULL"),
        ),
        Index("ix_apps_created_id", "created_at", "id"),
        Index("ix_apps_active_deployment_id", "active_deployment_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    app_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    manifest_version: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    compose_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    subdomain: Mapped[str | None] = mapped_column(
        String(63),
        nullable=True,
    )
    routing_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    desired_state: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=AppDesiredState.REGISTERED.value,
        server_default=text("'registered'"),
    )
    actual_state: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=AppActualState.REGISTERED.value,
        server_default=text("'registered'"),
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
    unregistered_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime,
        nullable=True,
    )
    active_deployment_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
    )
    last_inspected_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime,
        nullable=True,
    )
    purged_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime,
        nullable=True,
    )
