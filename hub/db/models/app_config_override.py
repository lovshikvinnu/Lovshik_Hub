"""Append-only versioned operator configuration override ORM model."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AppConfigOverride(Base):
    """Immutable versioned Tier-2 operator overrides for an application."""

    __tablename__ = "app_config_overrides"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_app_overrides_version"),
        CheckConstraint(
            "length(overrides_sha256) = 64 AND overrides_sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_app_overrides_sha256",
        ),
        CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_app_overrides_reason_nonempty",
        ),
        UniqueConstraint("app_row_id", "version", name="uq_app_overrides_app_version"),
        Index(
            "uq_app_overrides_active",
            "app_row_id",
            unique=True,
            sqlite_where=text("superseded_at IS NULL"),
        ),
        Index("ix_app_overrides_created_id", "created_at", "id"),
        Index("ix_app_overrides_app_created_id", "app_row_id", "created_at", "id"),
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
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    overrides_json: Mapped[str] = mapped_column(Text, nullable=False)
    overrides_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    changed_fields_json: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime,
        nullable=True,
    )
