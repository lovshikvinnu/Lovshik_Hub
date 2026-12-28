"""Database-layer exceptions for Lovshik Hub."""


class DatabaseInitializationError(RuntimeError):
    """Raised when SQLite path validation, opening, or WAL initialization fails."""


class AuditImmutabilityError(RuntimeError):
    """Raised when an operation attempts to modify or delete an audit event."""


class DeploymentImmutabilityError(RuntimeError):
    """Raised when an operation violates deployment provenance immutability or transitions."""


class OverrideImmutabilityError(RuntimeError):
    """Raised when an operation violates app_config_overrides immutability."""


class BackupImmutabilityError(RuntimeError):
    """Raised when an operation violates backup, hook approval, or restore job immutability."""
