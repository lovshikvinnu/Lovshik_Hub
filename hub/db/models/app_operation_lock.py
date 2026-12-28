"""Per-application SQLite operation lock ORM model and enumeration."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class AppLockOperation(StrEnum):
    """Mutually exclusive lifecycle and ingress operations per application."""

    DEPLOY = "deploy"
    START = "start"
    STOP = "stop"
    RESTART = "restart"
    ROLLBACK = "rollback"
    PURGE = "purge"
    ROUTE_SYNC = "route_sync"
    BACKUP = "backup"
    RESTORE = "restore"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AppOperationLock(Base):
    """Exclusive per-app operation lease coordinating lifecycle mutations."""

    __tablename__ = "app_operation_locks"
    __table_args__ = (
        CheckConstraint(
            "operation IN ('deploy', 'start', 'stop', 'restart', 'rollback', 'purge', 'route_sync', 'backup', 'restore')",
            name="ck_app_operation_locks_operation",
        ),
        CheckConstraint(
            "expires_at > acquired_at",
            name="ck_app_operation_locks_expiry",
        ),
    )

    app_row_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("apps.id", ondelete="CASCADE"),
        primary_key=True,
    )
    operation: Mapped[str] = mapped_column(String(24), nullable=False)
    owner_request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
