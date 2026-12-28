"""Database foundation exports for Lovshik Hub."""

from hub.db.base import Base
from hub.db.engine import create_db_engine, ensure_wal_mode, resolve_sqlite_db_path
from hub.db.exceptions import (
    AuditImmutabilityError,
    BackupImmutabilityError,
    DatabaseInitializationError,
    DeploymentImmutabilityError,
    OverrideImmutabilityError,
)
from hub.db.guards import (
    register_audit_immutability_guards,
    register_backup_immutability_guards,
    register_deployment_immutability_guards,
    register_override_immutability_guards,
)
from hub.db.session import (
    OrmSession,
    configure_session_factory,
    create_session_factory,
    get_db,
    get_session_factory,
    reset_session_factory,
    yield_db_session,
)
from hub.db.types import UTCDateTime

__all__ = [
    "AuditImmutabilityError",
    "BackupImmutabilityError",
    "Base",
    "DatabaseInitializationError",
    "DeploymentImmutabilityError",
    "OrmSession",
    "OverrideImmutabilityError",
    "UTCDateTime",
    "configure_session_factory",
    "create_db_engine",
    "create_session_factory",
    "ensure_wal_mode",
    "get_db",
    "get_session_factory",
    "register_audit_immutability_guards",
    "register_backup_immutability_guards",
    "register_deployment_immutability_guards",
    "register_override_immutability_guards",
    "reset_session_factory",
    "resolve_sqlite_db_path",
    "yield_db_session",
]
