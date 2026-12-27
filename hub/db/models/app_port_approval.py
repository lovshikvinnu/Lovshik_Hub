"""Admin-approved host port binding ORM model and enumerations."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class PortProtocol(StrEnum):
    """Supported transport protocols for host port bindings."""

    TCP = "tcp"
    UDP = "udp"


class PortBindScope(StrEnum):
    """Explicit exposure scope for an approved host port binding."""

    LOOPBACK = "loopback"
    LAN = "lan"
    VPN = "vpn"
    ALL_INTERFACES = "all_interfaces"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AppPortApproval(Base):
    """Explicit admin approval allowing an application to publish a host port."""

    __tablename__ = "app_port_approvals"
    __table_args__ = (
        CheckConstraint(
            "container_port BETWEEN 1 AND 65535",
            name="ck_port_approvals_container_port",
        ),
        CheckConstraint(
            "protocol IN ('tcp', 'udp')",
            name="ck_port_approvals_protocol",
        ),
        CheckConstraint(
            "host_port BETWEEN 1 AND 65535 AND host_port NOT IN (80, 443)",
            name="ck_port_approvals_host_port",
        ),
        CheckConstraint(
            "bind_scope IN ('loopback', 'lan', 'vpn', 'all_interfaces')",
            name="ck_port_approvals_bind_scope",
        ),
        Index(
            "uq_port_approvals_active_target",
            "app_row_id",
            "service",
            "container_port",
            "protocol",
            unique=True,
            sqlite_where=text("revoked_at IS NULL"),
        ),
        Index(
            "uq_port_approvals_active_host_bind",
            "host_bind_ip",
            "host_port",
            "protocol",
            unique=True,
            sqlite_where=text("revoked_at IS NULL"),
        ),
        Index("ix_port_approvals_created_id", "created_at", "id"),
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
    port_name: Mapped[str] = mapped_column(String(64), nullable=False)
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    container_port: Mapped[int] = mapped_column(Integer, nullable=False)
    protocol: Mapped[str] = mapped_column(String(8), nullable=False)
    host_port: Mapped[int] = mapped_column(Integer, nullable=False)
    host_bind_ip: Mapped[str] = mapped_column(
        String(45),
        nullable=False,
        default="127.0.0.1",
        server_default=text("'127.0.0.1'"),
    )
    bind_scope: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=PortBindScope.LOOPBACK.value,
        server_default=text("'loopback'"),
    )
    reason: Mapped[str] = mapped_column(String(256), nullable=False)
    approved_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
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
