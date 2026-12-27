"""Database-layer exceptions for Lovshik Hub."""


class DatabaseInitializationError(RuntimeError):
    """Raised when SQLite path validation, opening, or WAL initialization fails."""


class AuditImmutabilityError(RuntimeError):
    """Raised when an operation attempts to modify or delete an audit event."""
