"""Managed Caddy ingress route ORM model and enumerations."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class RouteTlsMode(StrEnum):
    """Supported Caddy TLS termination modes."""

    INTERNAL = "internal"
    ACME = "acme"
    HTTP_ONLY = "http_only"


class RouteSyncStatus(StrEnum):
    """Reconciliation state of a managed ingress route snippet."""

    PENDING = "pending"
    SYNCED = "synced"
    REMOVED = "removed"
    ERROR = "error"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Route(Base):
    """Ingress hostname route mapped to a single registered application."""

    __tablename__ = "routes"
    __table_args__ = (
        UniqueConstraint("app_row_id", name="uq_routes_app_row_id"),
        CheckConstraint(
            "internal_port BETWEEN 1 AND 65535",
            name="ck_routes_internal_port",
        ),
        CheckConstraint(
            "tls_mode IN ('internal', 'acme', 'http_only')",
            name="ck_routes_tls_mode",
        ),
        CheckConstraint(
            "sync_status IN ('pending', 'synced', 'removed', 'error')",
            name="ck_routes_sync_status",
        ),
        CheckConstraint(
            "snippet_sha256 IS NULL OR "
            "(length(snippet_sha256) = 64 AND snippet_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_routes_snippet_sha256",
        ),
        Index(
            "uq_routes_active_hostname",
            "hostname",
            unique=True,
            sqlite_where=text("enabled = 1"),
        ),
        Index("ix_routes_created_id", "created_at", "id"),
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
    subdomain: Mapped[str] = mapped_column(String(63), nullable=False)
    hostname: Mapped[str] = mapped_column(String(253), nullable=False)
    upstream_service: Mapped[str] = mapped_column(String(64), nullable=False)
    upstream_host: Mapped[str] = mapped_column(String(64), nullable=False)
    internal_port: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    tls_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RouteTlsMode.INTERNAL.value,
        server_default=text("'internal'"),
    )
    sync_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RouteSyncStatus.PENDING.value,
        server_default=text("'pending'"),
    )
    snippet_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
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
