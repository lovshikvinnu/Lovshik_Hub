"""Exceptions raised by the Lovshik Hub audit-writing subsystem."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hub.db.models.audit_event import AuditEvent


class AuditError(RuntimeError):
    """Base error for audit validation, persistence, and cleanup failures."""


class AuditValidationError(AuditError, ValueError):
    """Raised when audit event fields or metadata violate contract rules."""


class AuditPersistenceError(AuditError):
    """Raised when persisting an audit event fails."""


class AuditCleanupError(AuditError):
    """Raised when an audit event was committed, but session cleanup failed."""

    def __init__(self, message: str, *, event: AuditEvent) -> None:
        super().__init__(message)
        self.event = event
