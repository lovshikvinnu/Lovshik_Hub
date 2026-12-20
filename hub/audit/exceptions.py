"""Exceptions raised by the Lovshik Hub audit-writing subsystem."""

from __future__ import annotations


class AuditError(RuntimeError):
    """Base error for audit validation and persistence failures."""


class AuditValidationError(AuditError, ValueError):
    """Raised when audit event fields or metadata violate contract rules."""


class AuditPersistenceError(AuditError):
    """Raised when persisting an audit event fails."""
