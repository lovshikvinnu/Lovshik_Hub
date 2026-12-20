"""User ORM model and M1 role contract."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, String, UniqueConstraint, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from hub.db.base import Base
from hub.db.types import UTCDateTime

if TYPE_CHECKING:
    from hub.db.models.session import Session


class UserRole(StrEnum):
    """Contract-backed user roles permitted in M1."""

    ADMIN = "admin"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """Local administrative user account."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin')", name="ck_users_role_m1"),
        UniqueConstraint("username", name="uq_users_username"),
        UniqueConstraint("role", name="uq_users_single_admin_m1"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=UserRole.ADMIN.value,
        server_default=text("'admin'"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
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

    sessions: Mapped[list[Session]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
