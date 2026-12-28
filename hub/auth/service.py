"""Core authentication, session lifecycle, and admin bootstrap/rotation services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from hub.api.errors import ErrorCode, HubAPIError
from hub.audit.exceptions import AuditCleanupError
from hub.audit.service import record_event, record_failure_event
from hub.auth.exceptions import (
    AdminAlreadyExistsError,
    AdminNotFoundError,
    InactiveAdminError,
)
from hub.auth.password import (
    hash_password,
    validate_password,
    validate_username,
    verify_dummy_password,
    verify_password,
)
from hub.auth.tokens import (
    constant_time_hash_equals,
    derive_csrf_token,
    generate_opaque_token,
    hash_token,
)
from hub.config.settings import Settings
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.session import Session
from hub.db.models.user import User, UserRole
from hub.db.session import OrmSession

logger = logging.getLogger(__name__)

_CLI_ACTOR_ID = "local-cli"
_INVALID_CREDENTIALS_DETAIL = "Invalid username or password."


@dataclass(frozen=True)
class LoginSuccess:
    """Result of a successful administrator login."""

    user: User
    session: Session
    raw_session_token: str
    raw_csrf_token: str


def bootstrap_admin(
    db: OrmSession,
    *,
    username: str,
    password: str,
) -> User:
    """Stage first-admin creation and audit event in caller-owned ``db`` transaction."""
    valid_username = validate_username(username)
    valid_password = validate_password(password)

    existing_admin = db.scalars(
        select(User).where(User.role == UserRole.ADMIN.value)
    ).first()
    if existing_admin is not None:
        raise AdminAlreadyExistsError(
            "An admin user already exists. Use 'python -m hub.cli admin rotate-password "
            "--username <username>' to rotate its password."
        )

    admin_user = User(
        username=valid_username,
        password_hash=hash_password(valid_password),
        role=UserRole.ADMIN.value,
        is_active=True,
    )
    db.add(admin_user)
    db.flush()

    record_event(
        db,
        actor_type=AuditActorType.CLI,
        actor_id=_CLI_ACTOR_ID,
        action="auth.admin.bootstrapped",
        target_type="user",
        target_id=admin_user.id,
        outcome=AuditOutcome.SUCCESS,
        request_id=None,
        source_ip=None,
        details={"username": admin_user.username, "role": admin_user.role},
    )
    return admin_user


def rotate_admin_password(
    db: OrmSession,
    *,
    username: str,
    new_password: str,
) -> tuple[User, int]:
    """Rotate admin password, revoke all active sessions, and stage audit event atomically."""
    valid_username = validate_username(username)
    valid_password = validate_password(new_password)

    admin_user = db.scalars(
        select(User).where(
            User.username == valid_username,
            User.role == UserRole.ADMIN.value,
        )
    ).first()
    if admin_user is None:
        raise AdminNotFoundError("Target admin account was not found.")
    if not admin_user.is_active:
        raise InactiveAdminError("Target admin account is inactive.")

    now = datetime.now(timezone.utc)
    admin_user.password_hash = hash_password(valid_password)
    admin_user.updated_at = now

    revoke_result = db.execute(
        update(Session)
        .where(Session.user_id == admin_user.id, Session.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    revoked_count = int(revoke_result.rowcount or 0)
    db.flush()

    record_event(
        db,
        actor_type=AuditActorType.CLI,
        actor_id=_CLI_ACTOR_ID,
        action="auth.admin.password_rotated",
        target_type="user",
        target_id=admin_user.id,
        outcome=AuditOutcome.SUCCESS,
        request_id=None,
        source_ip=None,
        details={"username": admin_user.username, "revoked_sessions": revoked_count},
    )
    return admin_user, revoked_count


def _record_failed_login(
    *,
    audit_session_factory: sessionmaker[OrmSession] | None,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Persist an anonymous failed-login audit event in an independent transaction."""
    try:
        record_failure_event(
            session_factory=audit_session_factory,
            actor_type=AuditActorType.ANONYMOUS,
            actor_id=None,
            action="auth.login.failed",
            target_type="user",
            target_id="authentication",
            outcome=AuditOutcome.FAILURE,
            request_id=request_id,
            source_ip=source_ip,
            details={"reason": "invalid_credentials"},
        )
    except AuditCleanupError:
        # Failure audit event was committed; log session-close failure without exposing details.
        logger.warning(
            "Failed login audit event was committed, but audit session cleanup failed (request_id=%s).",
            request_id,
        )


def authenticate_login(
    db: OrmSession,
    *,
    username: str,
    password: str,
    settings: Settings,
    request_id: str | None,
    source_ip: str | None,
    user_agent: str | None,
    audit_session_factory: sessionmaker[OrmSession] | None = None,
) -> LoginSuccess:
    """Authenticate an admin login and issue an opaque session + CSRF token."""
    cleaned_username = username.strip() if isinstance(username, str) else ""
    user = (
        db.scalars(
            select(User).where(
                User.username == cleaned_username,
                User.role == UserRole.ADMIN.value,
            )
        ).first()
        if cleaned_username
        else None
    )

    if user is None or not user.is_active:
        verify_dummy_password(password)
        db.rollback()
        _record_failed_login(
            audit_session_factory=audit_session_factory,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise HubAPIError(ErrorCode.AUTH_INVALID_CREDENTIALS, _INVALID_CREDENTIALS_DETAIL)

    if not verify_password(password, user.password_hash):
        db.rollback()
        _record_failed_login(
            audit_session_factory=audit_session_factory,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise HubAPIError(ErrorCode.AUTH_INVALID_CREDENTIALS, _INVALID_CREDENTIALS_DETAIL)

    session_id = str(uuid.uuid4())
    raw_session_token = generate_opaque_token()
    raw_csrf_token = derive_csrf_token(raw_session_token, session_id)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=settings.session_absolute_hours)
    trimmed_ua = user_agent[:255] if isinstance(user_agent, str) and user_agent else None

    session_record = Session(
        id=session_id,
        user_id=user.id,
        token_hash=hash_token(raw_session_token),
        csrf_token_hash=hash_token(raw_csrf_token),
        created_at=now,
        last_seen_at=now,
        expires_at=expires_at,
        ip_address=source_ip,
        user_agent=trimmed_ua,
    )
    try:
        db.add(session_record)
        db.flush()

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=user.id,
            action="auth.login.success",
            target_type="user",
            target_id=user.id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={"session_id": session_record.id, "username": user.username},
        )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            logger.exception(
                "Failed to roll back login session after persistence failure (request_id=%s).",
                request_id,
            )
        raise

    return LoginSuccess(
        user=user,
        session=session_record,
        raw_session_token=raw_session_token,
        raw_csrf_token=raw_csrf_token,
    )


def validate_session_and_csrf(
    db: OrmSession,
    *,
    raw_session_token: str | None,
    raw_csrf_token: str | None,
    require_csrf: bool,
    settings: Settings,
    now: datetime | None = None,
) -> tuple[User, Session]:
    """Validate an active admin session cookie and CSRF header, updating ``last_seen_at``."""
    if not isinstance(raw_session_token, str) or not raw_session_token.strip():
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    token_digest = hash_token(raw_session_token)
    session_record = db.scalars(
        select(Session).where(Session.token_hash == token_digest)
    ).first()
    if session_record is None:
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    current_time = datetime.now(timezone.utc) if now is None else now
    if session_record.revoked_at is not None:
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    if current_time >= session_record.expires_at:
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    idle_deadline = session_record.last_seen_at + timedelta(
        minutes=settings.session_idle_minutes
    )
    if current_time >= idle_deadline:
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    user = db.get(User, session_record.user_id)
    if user is None or not user.is_active or user.role != UserRole.ADMIN.value:
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    if require_csrf:
        if not isinstance(raw_csrf_token, str) or not raw_csrf_token:
            raise HubAPIError(
                ErrorCode.CSRF_VALIDATION_FAILED,
                "Missing or invalid CSRF token.",
            )
        submitted_csrf_hash = hash_token(raw_csrf_token)
        if not constant_time_hash_equals(submitted_csrf_hash, session_record.csrf_token_hash):
            raise HubAPIError(
                ErrorCode.CSRF_VALIDATION_FAILED,
                "Missing or invalid CSRF token.",
            )

    # Update sliding idle activity without ever extending absolute expires_at.
    session_record.last_seen_at = current_time
    db.commit()

    return user, session_record


def recover_csrf_token_for_session(
    *,
    raw_session_token: str | None,
    session_record: Session,
) -> str:
    """Re-derive and verify the session's CSRF token against its stored SHA-256 hash.

    Fails closed with ``401 AUTH_REQUIRED`` if the cookie is absent or the derived
    digest does not match ``session_record.csrf_token_hash`` (e.g., pre-M3 sessions).
    """
    if not isinstance(raw_session_token, str) or not raw_session_token.strip():
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")

    derived = derive_csrf_token(raw_session_token, session_record.id)
    if not constant_time_hash_equals(hash_token(derived), session_record.csrf_token_hash):
        raise HubAPIError(ErrorCode.AUTH_REQUIRED, "Authentication required.")
    return derived


def revoke_session_logout(
    db: OrmSession,
    *,
    user: User,
    session_record: Session,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Revoke the current server-side session and emit an atomic logout audit event."""
    session_record.revoked_at = datetime.now(timezone.utc)
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=user.id,
        action="auth.logout",
        target_type="session",
        target_id=session_record.id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={"session_id": session_record.id, "username": user.username},
    )
    db.commit()
