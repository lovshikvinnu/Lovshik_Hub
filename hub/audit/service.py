"""Transaction-aware audit writing service for Lovshik Hub.

Transaction Ownership Policy
----------------------------
1. **Successful operations** (`record_event`):
   - The caller owns the business transaction.
   - `record_event` adds the validated `AuditEvent` to the caller's existing
     `OrmSession` and never commits, rolls back, or closes that session.
   - Both the business mutation and the audit event commit or roll back together
     atomically when the caller finishes its transaction.

2. **Failed or denied operations** (`record_failure_event`):
   - The caller must first roll back its failed/rejected business transaction.
   - `record_failure_event` opens an independent `OrmSession` from the
     configured audit `session_factory`, writes only the failure/denied audit
     event, commits it explicitly, rolls back and closes the audit session on
     error, and never reuses or alters the caller's business session.
   - Any persistence error raises `AuditPersistenceError` so failed audit writes
     are never silently ignored.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import logging
from typing import Any
import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import sessionmaker

from hub.api.errors import ErrorCode, HubAPIError
from hub.api.middleware import get_request_id
from hub.api.pagination import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    decode_cursor,
    encode_cursor,
)
from hub.audit.exceptions import (
    AuditCleanupError,
    AuditPersistenceError,
    AuditValidationError,
)
from hub.audit.sanitizer import serialize_audit_details
from hub.db.models.audit_event import AuditActorType, AuditEvent, AuditOutcome
from hub.db.session import OrmSession, get_session_factory

logger = logging.getLogger(__name__)


class _UnsetType:
    """Sentinel distinguishing omitted request_id from explicit None."""


_UNSET = _UnsetType()


def _validate_required_str(value: str, field_name: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise AuditValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise AuditValidationError(f"{field_name} must not be empty.")
    if len(cleaned) > max_length:
        raise AuditValidationError(f"{field_name} exceeds maximum length of {max_length}.")
    return cleaned


def _validate_optional_str(
    value: str | None,
    field_name: str,
    *,
    max_length: int,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AuditValidationError(f"{field_name} must be a string or None.")
    cleaned = value.strip()
    if not cleaned:
        raise AuditValidationError(f"{field_name} must not be blank when provided.")
    if len(cleaned) > max_length:
        raise AuditValidationError(f"{field_name} exceeds maximum length of {max_length}.")
    return cleaned


def _validate_actor_type(actor_type: AuditActorType | str) -> AuditActorType:
    if isinstance(actor_type, AuditActorType):
        return actor_type
    if isinstance(actor_type, str):
        try:
            return AuditActorType(actor_type)
        except ValueError as exc:
            raise AuditValidationError(f"Unsupported audit actor_type: {actor_type!r}.") from exc
    raise AuditValidationError("actor_type must be an AuditActorType or valid string.")


def _validate_outcome(outcome: AuditOutcome | str) -> AuditOutcome:
    if isinstance(outcome, AuditOutcome):
        return outcome
    if isinstance(outcome, str):
        try:
            return AuditOutcome(outcome)
        except ValueError as exc:
            raise AuditValidationError(f"Unsupported audit outcome: {outcome!r}.") from exc
    raise AuditValidationError("outcome must be an AuditOutcome or valid string.")


def build_audit_event(
    *,
    actor_type: AuditActorType | str,
    actor_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    outcome: AuditOutcome | str,
    request_id: str | None | _UnsetType = _UNSET,
    source_ip: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """Validate audit inputs, sanitize metadata, and construct an ``AuditEvent``."""
    resolved_actor_type = _validate_actor_type(actor_type)
    resolved_outcome = _validate_outcome(outcome)

    if resolved_actor_type is AuditActorType.ANONYMOUS:
        if actor_id is not None:
            raise AuditValidationError("actor_id must be None when actor_type is 'anonymous'.")
        resolved_actor_id: str | None = None
    else:
        if actor_id is None:
            raise AuditValidationError(
                f"actor_id is required when actor_type is {resolved_actor_type.value!r}."
            )
        resolved_actor_id = _validate_required_str(actor_id, "actor_id", max_length=64)

    resolved_action = _validate_required_str(action, "action", max_length=64)
    resolved_target_type = _validate_required_str(target_type, "target_type", max_length=32)
    resolved_target_id = _validate_required_str(target_id, "target_id", max_length=64)

    raw_request_id = get_request_id() if isinstance(request_id, _UnsetType) else request_id
    resolved_request_id = _validate_optional_str(raw_request_id, "request_id", max_length=64)
    resolved_source_ip = _validate_optional_str(source_ip, "source_ip", max_length=45)
    details_json = serialize_audit_details(details)

    return AuditEvent(
        id=str(uuid.uuid4()),
        created_at=datetime.now(timezone.utc),
        request_id=resolved_request_id,
        actor_id=resolved_actor_id,
        actor_type=resolved_actor_type.value,
        source_ip=resolved_source_ip,
        action=resolved_action,
        target_type=resolved_target_type,
        target_id=resolved_target_id,
        outcome=resolved_outcome.value,
        details_json=details_json,
    )


def record_event(
    session: OrmSession,
    *,
    actor_type: AuditActorType | str,
    actor_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    outcome: AuditOutcome | str = AuditOutcome.SUCCESS,
    request_id: str | None | _UnsetType = _UNSET,
    source_ip: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """Attach a successful ``AuditEvent`` to the caller-owned ``session``.

    The caller owns commit/rollback/close lifecycle for atomic persistence with
    the associated business operation. Use ``record_failure_event()`` for
    ``failure`` or ``denied`` outcomes.
    """
    if not isinstance(session, OrmSession):
        raise AuditValidationError("session must be an active SQLAlchemy OrmSession.")

    resolved_outcome = _validate_outcome(outcome)
    if resolved_outcome is not AuditOutcome.SUCCESS:
        raise AuditValidationError(
            "record_event() only accepts outcome='success'; use record_failure_event() "
            "for failure or denied outcomes."
        )

    event = build_audit_event(
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=resolved_outcome,
        request_id=request_id,
        source_ip=source_ip,
        details=details,
    )
    session.add(event)
    return event


def record_failure_event(
    *,
    session_factory: sessionmaker[OrmSession] | None = None,
    actor_type: AuditActorType | str,
    actor_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    outcome: AuditOutcome | str = AuditOutcome.FAILURE,
    request_id: str | None | _UnsetType = _UNSET,
    source_ip: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """Persist a ``failure`` or ``denied`` ``AuditEvent`` in an independent audit transaction.

    The caller must roll back any failed business session before invoking this
    function. This function never reuses or alters any caller session.
    """
    resolved_outcome = _validate_outcome(outcome)
    if resolved_outcome not in (AuditOutcome.FAILURE, AuditOutcome.DENIED):
        raise AuditValidationError(
            "record_failure_event() only accepts 'failure' or 'denied' outcomes."
        )

    event = build_audit_event(
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=resolved_outcome,
        request_id=request_id,
        source_ip=source_ip,
        details=details,
    )

    audit_session: OrmSession | None = None
    committed = False
    try:
        active_factory = get_session_factory() if session_factory is None else session_factory
        audit_session = active_factory()
        audit_session.add(event)
        audit_session.commit()
        committed = True
    except Exception as exc:
        if audit_session is not None:
            try:
                audit_session.rollback()
            except Exception:
                logger.exception(
                    "Failed to roll back independent audit session after persistence error (action=%s)",
                    event.action,
                )
        logger.exception("Failed to persist failure/denied audit event (action=%s)", event.action)
        raise AuditPersistenceError("Failed to persist audit event.") from exc
    finally:
        if audit_session is not None:
            try:
                audit_session.close()
            except Exception as close_exc:
                logger.exception(
                    "Failed to close independent audit session (action=%s)",
                    event.action,
                )
                if committed:
                    raise AuditCleanupError(
                        "Audit event committed, but failed to close audit session.",
                        event=event,
                    ) from close_exc

    return event


class AuditWriter:
    """Injectable audit service wrapper binding an optional failure-audit session factory."""

    def __init__(self, session_factory: sessionmaker[OrmSession] | None = None) -> None:
        self._session_factory = session_factory

    def build_event(
        self,
        *,
        actor_type: AuditActorType | str,
        actor_id: str | None,
        action: str,
        target_type: str,
        target_id: str,
        outcome: AuditOutcome | str,
        request_id: str | None | _UnsetType = _UNSET,
        source_ip: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        """Build and validate an ``AuditEvent`` without persisting it."""
        return build_audit_event(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,
            request_id=request_id,
            source_ip=source_ip,
            details=details,
        )

    def record_event(
        self,
        session: OrmSession,
        *,
        actor_type: AuditActorType | str,
        actor_id: str | None,
        action: str,
        target_type: str,
        target_id: str,
        outcome: AuditOutcome | str = AuditOutcome.SUCCESS,
        request_id: str | None | _UnsetType = _UNSET,
        source_ip: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        """Stage a successful ``AuditEvent`` inside the caller-owned ``session``."""
        return record_event(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,
            request_id=request_id,
            source_ip=source_ip,
            details=details,
        )

    def record_failure_event(
        self,
        *,
        actor_type: AuditActorType | str,
        actor_id: str | None,
        action: str,
        target_type: str,
        target_id: str,
        outcome: AuditOutcome | str = AuditOutcome.FAILURE,
        request_id: str | None | _UnsetType = _UNSET,
        source_ip: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        """Persist a failure/denied ``AuditEvent`` in an independent audit transaction."""
        return record_failure_event(
            session_factory=self._session_factory,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,
            request_id=request_id,
            source_ip=source_ip,
            details=details,
        )


_VALID_OUTCOME_VALUES = frozenset(member.value for member in AuditOutcome)


def _validate_filter_str(value: str, field_name: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise HubAPIError(ErrorCode.INVALID_REQUEST, f"Invalid {field_name} filter.")
    if not value.strip() or "\x00" in value or len(value) > max_length:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, f"Invalid {field_name} filter.")
    return value


def list_audit_events(
    db: OrmSession,
    *,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    outcome: str | None = None,
) -> tuple[list[AuditEvent], str | None, bool]:
    """List append-only audit events ordered by ``(created_at, id)`` ascending."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_PAGE_LIMIT:
        raise HubAPIError(
            ErrorCode.INVALID_REQUEST,
            f"limit must be an integer between 1 and {MAX_PAGE_LIMIT}.",
        )

    stmt = select(AuditEvent)

    if action is not None:
        validated_action = _validate_filter_str(action, "action", max_length=64)
        stmt = stmt.where(AuditEvent.action == validated_action)

    if target_type is not None:
        validated_target_type = _validate_filter_str(target_type, "target_type", max_length=32)
        stmt = stmt.where(AuditEvent.target_type == validated_target_type)

    if target_id is not None:
        validated_target_id = _validate_filter_str(target_id, "target_id", max_length=64)
        stmt = stmt.where(AuditEvent.target_id == validated_target_id)

    if outcome is not None:
        if not isinstance(outcome, str) or outcome not in _VALID_OUTCOME_VALUES:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid outcome filter.")
        stmt = stmt.where(AuditEvent.outcome == outcome)

    if cursor is not None:
        decoded = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                AuditEvent.created_at > decoded.created_at,
                (AuditEvent.created_at == decoded.created_at) & (AuditEvent.id > decoded.id),
            )
        )

    rows = list(
        db.scalars(
            stmt.order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc()).limit(limit + 1)
        ).all()
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = (
        encode_cursor(items[-1].created_at, items[-1].id)
        if has_more and items
        else None
    )
    return items, next_cursor, has_more
