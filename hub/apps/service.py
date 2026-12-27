"""Transactional application registration, query, metadata update, and unregistration."""

from __future__ import annotations

from datetime import datetime, timezone
import logging

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import decode_cursor, encode_cursor
from hub.audit.exceptions import AuditCleanupError
from hub.audit.service import record_event, record_failure_event
from hub.config.settings import Settings
from hub.db.models.app import App, AppActualState, AppDesiredState, AppSourceType
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.route import Route, RouteSyncStatus
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.schemas.apps import AppUpdateRequest
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.service import validate_registration_against_projects_root

logger = logging.getLogger(__name__)

_UNREGISTERABLE_ACTUAL_STATES = frozenset(
    {
        AppActualState.REGISTERED.value,
        AppActualState.STOPPED.value,
    }
)


def _record_app_failure_audit(
    *,
    audit_session_factory: sessionmaker[OrmSession] | None,
    actor_user: User,
    action: str,
    target_id: str,
    request_id: str | None,
    source_ip: str | None,
    details: dict[str, str],
) -> None:
    try:
        record_failure_event(
            session_factory=audit_session_factory,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action=action,
            target_type="app",
            target_id=target_id[:64] if target_id else "unknown",
            outcome=AuditOutcome.FAILURE,
            request_id=request_id,
            source_ip=source_ip,
            details=details,
        )
    except AuditCleanupError:
        # Failure audit event was committed; never retry or duplicate it on close failure.
        logger.warning(
            "App failure audit event was committed, but audit session cleanup failed (action=%s, request_id=%s).",
            action,
            request_id,
        )


def _rollback_quietly(
    db: OrmSession,
    *,
    action: str,
    request_id: str | None,
) -> None:
    try:
        db.rollback()
    except Exception:
        logger.exception(
            "Failed to roll back business session after mutation error (action=%s, request_id=%s).",
            action,
            request_id,
        )


def _record_unexpected_mutation_failure(
    db: OrmSession,
    *,
    audit_session_factory: sessionmaker[OrmSession] | None,
    actor_user: User,
    action: str,
    target_id: str,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Roll back ``db`` first and record an independent failure audit event before bare re-raise."""
    _rollback_quietly(db, action=action, request_id=request_id)
    _record_app_failure_audit(
        audit_session_factory=audit_session_factory,
        actor_user=actor_user,
        action=action,
        target_id=target_id,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "reason": "unexpected_failure",
            "error_code": ErrorCode.INTERNAL_ERROR.value,
        },
    )


def _classify_duplicate_app_integrity_error(exc: IntegrityError) -> tuple[str, str] | None:
    """Return ``(reason, detail)`` only for active app_id/subdomain uniqueness violations."""
    parts: list[str] = []
    if exc.orig is not None:
        parts.append(str(exc.orig))
    parts.append(str(exc))
    combined = " ".join(parts).lower()

    if "unique constraint failed" not in combined and "uq_apps_active_" not in combined:
        return None

    if "apps.app_id" in combined or "uq_apps_active_app_id" in combined:
        return (
            "duplicate_app_id",
            "An active application with this identifier already exists.",
        )
    if "apps.subdomain" in combined or "uq_apps_active_subdomain" in combined:
        return (
            "duplicate_subdomain",
            "An active application already reserves this subdomain.",
        )
    return None


def register_app(
    db: OrmSession,
    *,
    manifest_yaml: str,
    compose_yaml: str,
    settings: Settings,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
    audit_session_factory: sessionmaker[OrmSession] | None = None,
) -> App:
    """Statically validate and register an application atomically with an audit event."""
    try:
        validated = validate_registration_against_projects_root(
            manifest_yaml=manifest_yaml,
            compose_yaml=compose_yaml,
            projects_root=settings.projects_root,
        )
    except RegistrationValidationError as exc:
        _rollback_quietly(db, action="app.register", request_id=request_id)
        if exc.code == ValidationErrorCode.INVALID_REQUEST and any(
            err.field == "projects_root" for err in exc.errors
        ):
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.register",
                target_id="registration",
                request_id=request_id,
                source_ip=source_ip,
                details={"error_code": ErrorCode.INTERNAL_ERROR.value},
            )
            raise HubAPIError(
                ErrorCode.INTERNAL_ERROR,
                "Server projects root configuration is unavailable.",
            ) from exc

        _record_app_failure_audit(
            audit_session_factory=audit_session_factory,
            actor_user=actor_user,
            action="app.register",
            target_id="registration",
            request_id=request_id,
            source_ip=source_ip,
            details={"error_code": exc.code.value},
        )
        raise HubAPIError(
            ErrorCode(exc.code.value),
            exc.detail,
            errors=list(exc.errors),
        ) from exc

    manifest = validated.manifest
    app_id = manifest.app.id
    subdomain = manifest.routing.subdomain if manifest.routing is not None else None

    if manifest.app.source.type == "git":
        source_type = AppSourceType.GIT.value
        source_url = manifest.app.source.repository_url
        source_ref = manifest.app.source.default_ref
    else:
        source_type = AppSourceType.OCI.value
        source_url = manifest.app.source.image
        source_ref = manifest.app.source.digest

    try:
        existing_id = db.scalar(
            select(App.id).where(App.app_id == app_id, App.unregistered_at.is_(None))
        )
        if existing_id is not None:
            _rollback_quietly(db, action="app.register", request_id=request_id)
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.register",
                target_id=app_id,
                request_id=request_id,
                source_ip=source_ip,
                details={"reason": "duplicate_app_id"},
            )
            raise HubAPIError(
                ErrorCode.DUPLICATE_APP_ID,
                "An active application with this identifier already exists.",
            )

        if subdomain is not None:
            existing_sub = db.scalar(
                select(App.id).where(App.subdomain == subdomain, App.unregistered_at.is_(None))
            )
            if existing_sub is not None:
                _rollback_quietly(db, action="app.register", request_id=request_id)
                _record_app_failure_audit(
                    audit_session_factory=audit_session_factory,
                    actor_user=actor_user,
                    action="app.register",
                    target_id=app_id,
                    request_id=request_id,
                    source_ip=source_ip,
                    details={"reason": "duplicate_subdomain"},
                )
                raise HubAPIError(
                    ErrorCode.DUPLICATE_APP_ID,
                    "An active application already reserves this subdomain.",
                )

        now = datetime.now(timezone.utc)
        app_row = App(
            app_id=app_id,
            name=manifest.app.name,
            description=manifest.app.description,
            source_type=source_type,
            source_url=source_url,
            source_ref=source_ref,
            manifest_version=manifest.schema_version,
            manifest_yaml=manifest_yaml,
            compose_yaml=compose_yaml,
            subdomain=subdomain,
            routing_enabled=False,
            desired_state=AppDesiredState.REGISTERED.value,
            actual_state=AppActualState.REGISTERED.value,
            created_at=now,
            updated_at=now,
            unregistered_at=None,
        )

        db.add(app_row)
        db.flush()
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="app.register",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "manifest_version": app_row.manifest_version,
                "source_type": app_row.source_type,
                "subdomain": app_row.subdomain,
                "routing_enabled": False,
            },
        )
        db.commit()
    except HubAPIError:
        raise
    except IntegrityError as exc:
        dup_info = _classify_duplicate_app_integrity_error(exc)
        if dup_info is not None:
            reason, detail = dup_info
            _rollback_quietly(db, action="app.register", request_id=request_id)
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.register",
                target_id=app_id,
                request_id=request_id,
                source_ip=source_ip,
                details={"reason": reason},
            )
            raise HubAPIError(ErrorCode.DUPLICATE_APP_ID, detail) from exc
        _record_unexpected_mutation_failure(
            db,
            audit_session_factory=audit_session_factory,
            actor_user=actor_user,
            action="app.register",
            target_id=app_id,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise
    except Exception:
        _record_unexpected_mutation_failure(
            db,
            audit_session_factory=audit_session_factory,
            actor_user=actor_user,
            action="app.register",
            target_id=app_id,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise

    db.refresh(app_row)
    return app_row


def list_active_apps(
    db: OrmSession,
    *,
    limit: int,
    cursor: str | None,
) -> tuple[list[App], str | None, bool]:
    """List active registered applications ordered by ``(created_at, id)``."""
    stmt = select(App).where(App.unregistered_at.is_(None))
    if cursor is not None:
        decoded = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                App.created_at > decoded.created_at,
                (App.created_at == decoded.created_at) & (App.id > decoded.id),
            )
        )

    rows = list(
        db.scalars(
            stmt.order_by(App.created_at.asc(), App.id.asc()).limit(limit + 1)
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


def get_active_app(db: OrmSession, *, app_id: str) -> App:
    """Return an active registered application or raise 404 RESOURCE_NOT_FOUND."""
    app_row = db.scalars(
        select(App).where(App.app_id == app_id, App.unregistered_at.is_(None))
    ).first()
    if app_row is None:
        raise HubAPIError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Requested application was not found.",
        )
    return app_row


def update_app_metadata(
    db: OrmSession,
    *,
    app_id: str,
    payload: AppUpdateRequest,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
    audit_session_factory: sessionmaker[OrmSession] | None = None,
) -> App:
    """Update M1-permitted registration metadata (name and/or description) atomically."""
    try:
        app_row = db.scalars(
            select(App).where(App.app_id == app_id, App.unregistered_at.is_(None))
        ).first()
        if app_row is None:
            _rollback_quietly(db, action="app.update", request_id=request_id)
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.update",
                target_id=app_id,
                request_id=request_id,
                source_ip=source_ip,
                details={"reason": "not_found"},
            )
            raise HubAPIError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "Requested application was not found.",
            )

        updated_fields: list[str] = []
        if "name" in payload.model_fields_set and payload.name is not None:
            app_row.name = payload.name
            updated_fields.append("name")
        if "description" in payload.model_fields_set:
            app_row.description = payload.description
            updated_fields.append("description")
        app_row.updated_at = datetime.now(timezone.utc)

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="app.update",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={"updated_fields": sorted(updated_fields)},
        )
        db.commit()
    except HubAPIError:
        raise
    except Exception:
        _record_unexpected_mutation_failure(
            db,
            audit_session_factory=audit_session_factory,
            actor_user=actor_user,
            action="app.update",
            target_id=app_id,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise

    db.refresh(app_row)
    return app_row


def unregister_app(
    db: OrmSession,
    *,
    app_id: str,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
    audit_session_factory: sessionmaker[OrmSession] | None = None,
    agent_client: object | None = None,
) -> None:
    """Non-destructively unregister an application and record an atomic audit event."""
    try:
        app_row = db.scalars(
            select(App).where(App.app_id == app_id, App.unregistered_at.is_(None))
        ).first()
        if app_row is None:
            _rollback_quietly(db, action="app.unregister", request_id=request_id)
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.unregister",
                target_id=app_id,
                request_id=request_id,
                source_ip=source_ip,
                details={"reason": "not_found"},
            )
            raise HubAPIError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "Requested application was not found.",
            )

        if app_row.actual_state not in _UNREGISTERABLE_ACTUAL_STATES:
            _rollback_quietly(db, action="app.unregister", request_id=request_id)
            _record_app_failure_audit(
                audit_session_factory=audit_session_factory,
                actor_user=actor_user,
                action="app.unregister",
                target_id=app_row.app_id,
                request_id=request_id,
                source_ip=source_ip,
                details={
                    "reason": "invalid_state",
                    "actual_state": app_row.actual_state,
                },
            )
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Application must be in registered or stopped state before unregistering.",
            )

        route_row = db.scalars(select(Route).where(Route.app_row_id == app_row.id)).first()
        caddy_remove_failed = False
        if route_row is not None and route_row.enabled and agent_client is not None:
            # Remove Caddy route BEFORE mutating rows so SQLite does not hold a write lock across IPC.
            from hub.agent.protocol import SyncCaddyRouteParams

            try:
                agent_client.sync_caddy_route(  # type: ignore[attr-defined]
                    SyncCaddyRouteParams(
                        app_row_id=app_row.id,
                        app_id=app_row.app_id,
                        action="remove",
                    ),
                    request_id=request_id or f"req-unreg-{app_row.id[:12]}",
                    actor_id=actor_user.id,
                )
            except Exception as caddy_exc:
                logger.warning(
                    "Best-effort Caddy route removal failed during unregister (app=%s).",
                    app_row.app_id,
                )
                caddy_remove_failed = True
                del caddy_exc

        previous_state = app_row.actual_state
        now = datetime.now(timezone.utc)
        app_row.desired_state = AppDesiredState.UNREGISTERED.value
        app_row.actual_state = AppActualState.UNREGISTERED.value
        app_row.routing_enabled = False
        app_row.unregistered_at = now
        app_row.updated_at = now

        if route_row is not None:
            route_row.enabled = False
            route_row.snippet_sha256 = None
            route_row.sync_status = (
                RouteSyncStatus.ERROR.value
                if caddy_remove_failed
                else RouteSyncStatus.REMOVED.value
            )
            route_row.last_synced_at = now
            route_row.last_error = (
                "Failed to remove Caddy route during unregister."
                if caddy_remove_failed
                else None
            )
            route_row.updated_at = now

        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="app.unregister",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "previous_state": previous_state,
                "preserved_volumes": True,
            },
        )
        db.commit()
    except HubAPIError:
        raise
    except Exception:
        _record_unexpected_mutation_failure(
            db,
            audit_session_factory=audit_session_factory,
            actor_user=actor_user,
            action="app.unregister",
            target_id=app_id,
            request_id=request_id,
            source_ip=source_ip,
        )
        raise
