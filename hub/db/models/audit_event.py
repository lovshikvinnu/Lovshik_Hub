"""Append-only audit event ORM model and actor/outcome contracts."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from hub.db.base import Base
from hub.db.types import UTCDateTime


class AuditActorType(StrEnum):
    """Contract-backed audit actor classifications."""

    ADMIN = "admin"
    USER = "user"
    API_TOKEN = "api_token"
    CLI = "cli"
    SYSTEM = "system"
    ANONYMOUS = "anonymous"


class AuditOutcome(StrEnum):
    """Contract-backed audit outcome values."""

    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AuditEvent(Base):
    """Immutable security and administrative audit event record."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('admin', 'user', 'api_token', 'cli', 'system', 'anonymous')",
            name="ck_audit_events_actor_type",
        ),
        CheckConstraint(
            "outcome IN ('success', 'failure', 'denied')",
            name="ck_audit_events_outcome",
        ),
        CheckConstraint(
            "(actor_type = 'anonymous' AND actor_id IS NULL) OR "
            "(actor_type != 'anonymous' AND actor_id IS NOT NULL)",
            name="ck_audit_events_actor_consistency",
        ),
        Index("ix_audit_created_id", "created_at", "id"),
        Index("ix_audit_action", "action"),
        Index("ix_audit_target", "target_type", "target_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
    )
    request_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    actor_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(
        String(45),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    details_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default=text("'{}'"),
    )
