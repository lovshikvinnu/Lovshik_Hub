"""Control-plane authoritative ingress route management and Caddy synchronization.

Plane-separation rule: must NEVER import ``docker``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.agent.client import (
    AgentClient,
    AgentClientError,
    map_agent_error_to_hub_api_error,
)
from hub.agent.protocol import (
    DeployStackParams,
    SourceSpec,
    SyncCaddyRouteParams,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, decode_cursor, encode_cursor
from hub.audit.service import record_event, record_failure_event
from hub.config.settings import Settings
from hub.db.models.app import App, AppActualState
from hub.db.models.app_operation_lock import AppLockOperation, AppOperationLock
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.deployment import Deployment, DeploymentStatus
from hub.db.models.route import Route, RouteSyncStatus, RouteTlsMode
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.deployments.service import resolve_effective_config
from hub.schemas.routes import RESERVED_SUBDOMAINS, RouteUpdateRequest
from hub.validation.exceptions import RegistrationValidationError
from hub.validation.service import validate_manifest_yaml

logger = logging.getLogger(__name__)

_DNS_LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_VALID_SYNC_STATUSES = frozenset(m.value for m in RouteSyncStatus)
_ROUTE_LOCK_TTL_S = 120


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _get_live_app(db: OrmSession, app_id: str) -> App:
    app_row = db.scalars(
        select(App).where(
            App.app_id == app_id,
            App.unregistered_at.is_(None),
            App.purged_at.is_(None),
        )
    ).first()
    if app_row is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested application was not found.")
    return app_row


def _parse_manifest(app_row: App) -> Any:
    try:
        return validate_manifest_yaml(app_row.manifest_yaml)
    except RegistrationValidationError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, exc.detail) from exc


def _resolve_tls_mode(settings: Settings) -> str:
    if settings.env == "production" and settings.ingress_domain_suffix != "localhost":
        return RouteTlsMode.ACME.value
    return RouteTlsMode.INTERNAL.value


def _find_prior_succeeded_deployment(
    db: OrmSession,
    app_row: App,
) -> tuple[Deployment, dict[str, str]]:
    prior_dep: Deployment | None = None
    if app_row.active_deployment_id:
        candidate = db.get(Deployment, app_row.active_deployment_id)
        if (
            candidate is not None
            and candidate.app_row_id == app_row.id
            and candidate.status == DeploymentStatus.SUCCEEDED.value
        ):
            prior_dep = candidate
    if prior_dep is None:
        prior_dep = db.scalars(
            select(Deployment)
            .where(
                Deployment.app_row_id == app_row.id,
                Deployment.status == DeploymentStatus.SUCCEEDED.value,
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        ).first()
    if prior_dep is None or not prior_dep.source_revision:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "No prior succeeded deployment available to attach ingress; run deploy first.",
        )
    try:
        tags = json.loads(prior_dep.image_tags_json)
    except Exception as exc:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Prior succeeded deployment lacks valid image tags.",
        ) from exc
    if not isinstance(tags, dict) or not tags:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Prior succeeded deployment lacks immutable image tags.",
        )
    return prior_dep, tags


def _acquire_route_lock(
    db: OrmSession,
    *,
    app_row_id: str,
    owner_request_id: str,
) -> None:
    now = _utcnow()
    existing = db.get(AppOperationLock, app_row_id)
    if existing is not None:
        if existing.expires_at > now:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                f"Another operation ({existing.operation}) is currently active for this application.",
            )
        db.delete(existing)
        db.flush()

    db.add(
        AppOperationLock(
            app_row_id=app_row_id,
            operation=AppLockOperation.ROUTE_SYNC.value,
            owner_request_id=owner_request_id,
            acquired_at=now,
            expires_at=now + timedelta(seconds=_ROUTE_LOCK_TTL_S),
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Another operation is currently active for this application.",
        ) from exc


def _release_route_lock(
    session_factory: sessionmaker[OrmSession],
    *,
    app_row_id: str,
    owner_request_id: str,
) -> None:
    try:
        with session_factory() as db:
            lock = db.get(AppOperationLock, app_row_id)
            if lock is not None and lock.owner_request_id == owner_request_id:
                db.delete(lock)
                db.commit()
    except Exception:
        logger.exception("Failed to release route_sync lock (app_row_id=%s).", app_row_id)


def list_routes(
    db: OrmSession,
    *,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    enabled: bool | None = None,
    sync_status: str | None = None,
) -> tuple[list[Route], str | None, bool]:
    """List ingress routes ordered by ``(created_at ASC, id ASC)``."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_PAGE_LIMIT:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid limit parameter.")

    stmt = select(Route)
    if enabled is not None:
        stmt = stmt.where(Route.enabled == enabled)
    if sync_status is not None:
        if sync_status not in _VALID_SYNC_STATUSES:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid sync_status filter.")
        stmt = stmt.where(Route.sync_status == sync_status)

    if cursor is not None:
        decoded = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Route.created_at > decoded.created_at,
                (Route.created_at == decoded.created_at) & (Route.id > decoded.id),
            )
        )
    rows = list(
        db.scalars(
            stmt.order_by(Route.created_at.asc(), Route.id.asc()).limit(limit + 1)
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


def update_app_route(
    db: OrmSession,
    *,
    session_factory: sessionmaker[OrmSession],
    agent_client: AgentClient,
    settings: Settings,
    app_id: str,
    payload: RouteUpdateRequest,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> Route:
    """Enable or disable an app's authoritative route and sync ``hub-caddy``."""
    app_row = _get_live_app(db, app_id)
    manifest = _parse_manifest(app_row)
    existing_route = db.scalars(select(Route).where(Route.app_row_id == app_row.id)).first()

    subdomain = (
        payload.subdomain
        or (existing_route.subdomain if existing_route is not None else None)
        or app_row.subdomain
        or app_row.app_id
    )
    if not _DNS_LABEL_RE.fullmatch(subdomain) or subdomain in RESERVED_SUBDOMAINS:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"Subdomain '{subdomain}' is invalid or reserved.",
        )
    hostname = f"{subdomain}.{settings.ingress_domain_suffix}"
    if len(hostname) > 253:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "Constructed hostname exceeds maximum DNS length of 253 characters.",
        )

    tls_mode = _resolve_tls_mode(settings)
    upstream_service = manifest.runtime.entrypoint_service
    upstream_host = f"hub-{app_row.app_id}"
    internal_port = manifest.runtime.internal_port
    health_path = manifest.healthcheck.path
    owner_req_id = request_id or f"req_{uuid.uuid4().hex}"

    if payload.enabled:
        if app_row.actual_state != AppActualState.RUNNING_HEALTHY.value:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                f"Application must be running_healthy before enabling ingress (current: '{app_row.actual_state}').",
            )

        # Active hostname conflict in routes table.
        dup_route = db.scalars(
            select(Route).where(
                Route.hostname == hostname,
                Route.enabled.is_(True),
                Route.app_row_id != app_row.id,
            )
        ).first()
        if dup_route is not None:
            raise HubAPIError(
                ErrorCode.DUPLICATE_APP_ID,
                "Another active route already reserves this hostname.",
            )

        # Active subdomain conflict in apps table.
        dup_app = db.scalars(
            select(App).where(
                App.subdomain == subdomain,
                App.unregistered_at.is_(None),
                App.purged_at.is_(None),
                App.id != app_row.id,
            )
        ).first()
        if dup_app is not None:
            raise HubAPIError(
                ErrorCode.DUPLICATE_APP_ID,
                "Another active application already reserves this subdomain.",
            )

        prior_dep, prior_tags = _find_prior_succeeded_deployment(db, app_row)
        eff_cfg = resolve_effective_config(db, app_row=app_row, settings=settings).model_copy(
            update={"routing_enabled": True, "subdomain": subdomain}
        )

        # Snapshot fields needed outside transaction before acquiring lock/calling IPC.
        app_row_id = app_row.id
        app_id_val = app_row.app_id
        source_type = app_row.source_type
        source_url = app_row.source_url
        source_ref = app_row.source_ref
        manifest_yaml = app_row.manifest_yaml
        compose_yaml = app_row.compose_yaml
        prior_dep_id = prior_dep.id
        prior_source_rev = prior_dep.source_revision

        _acquire_route_lock(db, app_row_id=app_row_id, owner_request_id=owner_req_id)
        try:
            # 1. Attach entrypoint service to hub_ingress with alias hub-<app_id>.
            try:
                agent_client.deploy_stack(
                    DeployStackParams(
                        action="start",
                        app_row_id=app_row_id,
                        app_id=app_id_val,
                        deployment_id=prior_dep_id,
                        source=SourceSpec(
                            type=source_type,  # type: ignore[arg-type]
                            source_url=source_url,
                            source_ref=source_ref,
                            pinned_revision=prior_source_rev,
                        ),
                        manifest_yaml=manifest_yaml,
                        compose_yaml=compose_yaml,
                        effective_config=eff_cfg,
                        pinned_image_tags=prior_tags,
                        health_wait_timeout_s=settings.deploy_health_timeout_max_s,
                        health_poll_interval_s=2,
                        retain_image_tags=settings.retained_image_tags,
                    ),
                    request_id=owner_req_id,
                    actor_id=actor_user.id,
                )
            except AgentClientError as exc:
                raise map_agent_error_to_hub_api_error(exc) from exc

            # 2. Atomically stage, validate, swap, and reload Caddy route snippet.
            try:
                caddy_res = agent_client.sync_caddy_route(
                    SyncCaddyRouteParams(
                        app_row_id=app_row_id,
                        app_id=app_id_val,
                        action="upsert",
                        subdomain=subdomain,
                        domain_suffix=settings.ingress_domain_suffix,
                        internal_port=internal_port,
                        tls_mode=tls_mode,  # type: ignore[arg-type]
                        health_path=health_path,
                        deployment_id=prior_dep_id,
                    ),
                    request_id=owner_req_id,
                    actor_id=actor_user.id,
                )
            except AgentClientError as exc:
                now = _utcnow()
                err_msg = str(exc)[:512]
                with session_factory() as err_db:
                    r_row = err_db.scalars(select(Route).where(Route.app_row_id == app_row_id)).first()
                    a_row = err_db.get(App, app_row_id)
                    if r_row is None:
                        r_row = Route(
                            app_row_id=app_row_id,
                            app_id=app_id_val,
                            subdomain=subdomain,
                            hostname=hostname,
                            upstream_service=upstream_service,
                            upstream_host=upstream_host,
                            internal_port=internal_port,
                            enabled=False,
                            tls_mode=tls_mode,
                            sync_status=RouteSyncStatus.ERROR.value,
                            snippet_sha256=None,
                            last_error=err_msg,
                            created_at=now,
                            updated_at=now,
                        )
                        err_db.add(r_row)
                    else:
                        r_row.subdomain = subdomain
                        r_row.hostname = hostname
                        r_row.enabled = False
                        r_row.sync_status = RouteSyncStatus.ERROR.value
                        r_row.last_error = err_msg
                        r_row.updated_at = now
                    if a_row is not None:
                        a_row.routing_enabled = False
                        a_row.updated_at = now
                    err_db.commit()

                record_failure_event(
                    session_factory=session_factory,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_user.id,
                    action="route.updated",
                    target_type="app",
                    target_id=app_id_val,
                    outcome=AuditOutcome.FAILURE,
                    request_id=owner_req_id,
                    source_ip=source_ip,
                    details={"hostname": hostname, "error_code": exc.code.value},
                )
                raise map_agent_error_to_hub_api_error(exc) from exc

            # 3. Persist enabled Route + synced apps.routing_enabled/subdomain + audit atomically.
            now = _utcnow()
            snippet_sha = caddy_res.get("snippet_sha256")
            with session_factory() as ok_db:
                r_row = ok_db.scalars(select(Route).where(Route.app_row_id == app_row_id)).first()
                a_row = ok_db.get(App, app_row_id)
                if r_row is None:
                    r_row = Route(
                        app_row_id=app_row_id,
                        app_id=app_id_val,
                        subdomain=subdomain,
                        hostname=hostname,
                        upstream_service=upstream_service,
                        upstream_host=upstream_host,
                        internal_port=internal_port,
                        enabled=True,
                        tls_mode=tls_mode,
                        sync_status=RouteSyncStatus.SYNCED.value,
                        snippet_sha256=snippet_sha,
                        last_synced_at=now,
                        last_error=None,
                        created_at=now,
                        updated_at=now,
                    )
                    ok_db.add(r_row)
                else:
                    r_row.subdomain = subdomain
                    r_row.hostname = hostname
                    r_row.upstream_service = upstream_service
                    r_row.upstream_host = upstream_host
                    r_row.internal_port = internal_port
                    r_row.enabled = True
                    r_row.tls_mode = tls_mode
                    r_row.sync_status = RouteSyncStatus.SYNCED.value
                    r_row.snippet_sha256 = snippet_sha
                    r_row.last_synced_at = now
                    r_row.last_error = None
                    r_row.updated_at = now

                if a_row is not None:
                    a_row.routing_enabled = True
                    a_row.subdomain = subdomain
                    a_row.updated_at = now

                record_event(
                    ok_db,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_user.id,
                    action="route.updated",
                    target_type="app",
                    target_id=app_id_val,
                    outcome=AuditOutcome.SUCCESS,
                    request_id=owner_req_id,
                    source_ip=source_ip,
                    details={
                        "enabled": True,
                        "hostname": hostname,
                        "tls_mode": tls_mode,
                        "snippet_sha256": snippet_sha,
                    },
                )
                try:
                    ok_db.commit()
                except IntegrityError as exc:
                    ok_db.rollback()
                    raise HubAPIError(
                        ErrorCode.DUPLICATE_APP_ID,
                        "Another active application or route already reserves this subdomain/hostname.",
                    ) from exc
                ok_db.refresh(r_row)
                return r_row
        finally:
            _release_route_lock(
                session_factory,
                app_row_id=app_row_id,
                owner_request_id=owner_req_id,
            )

    # Disabling route (enabled=False).
    app_row_id = app_row.id
    app_id_val = app_row.app_id
    was_enabled = bool(existing_route is not None and existing_route.enabled)
    app_actual_state = app_row.actual_state
    prior_info: tuple[Deployment, dict[str, str]] | None = None
    if app_actual_state in (AppActualState.RUNNING_HEALTHY.value, AppActualState.DEGRADED.value):
        try:
            prior_info = _find_prior_succeeded_deployment(db, app_row)
        except HubAPIError:
            prior_info = None
    eff_cfg_disabled = resolve_effective_config(db, app_row=app_row, settings=settings).model_copy(
        update={"routing_enabled": False, "subdomain": subdomain}
    )
    source_type = app_row.source_type
    source_url = app_row.source_url
    source_ref = app_row.source_ref
    manifest_yaml = app_row.manifest_yaml
    compose_yaml = app_row.compose_yaml

    _acquire_route_lock(db, app_row_id=app_row_id, owner_request_id=owner_req_id)
    try:
        try:
            agent_client.sync_caddy_route(
                SyncCaddyRouteParams(
                    app_row_id=app_row_id,
                    app_id=app_id_val,
                    action="remove",
                ),
                request_id=owner_req_id,
                actor_id=actor_user.id,
            )
        except AgentClientError as exc:
            if was_enabled:
                raise map_agent_error_to_hub_api_error(exc) from exc
            logger.warning("Caddy unreachable while removing already-disabled route for %s.", app_id_val)

        if prior_info is not None:
            prior_dep, prior_tags = prior_info
            try:
                agent_client.deploy_stack(
                    DeployStackParams(
                        action="start",
                        app_row_id=app_row_id,
                        app_id=app_id_val,
                        deployment_id=prior_dep.id,
                        source=SourceSpec(
                            type=source_type,  # type: ignore[arg-type]
                            source_url=source_url,
                            source_ref=source_ref,
                            pinned_revision=prior_dep.source_revision,
                        ),
                        manifest_yaml=manifest_yaml,
                        compose_yaml=compose_yaml,
                        effective_config=eff_cfg_disabled,
                        pinned_image_tags=prior_tags,
                        health_wait_timeout_s=settings.deploy_health_timeout_max_s,
                        health_poll_interval_s=2,
                        retain_image_tags=settings.retained_image_tags,
                    ),
                    request_id=owner_req_id,
                    actor_id=actor_user.id,
                )
            except Exception:
                logger.warning("Best-effort hub_ingress detach failed for app=%s.", app_id_val)

        now = _utcnow()
        with session_factory() as off_db:
            r_row = off_db.scalars(select(Route).where(Route.app_row_id == app_row_id)).first()
            a_row = off_db.get(App, app_row_id)
            if r_row is None:
                r_row = Route(
                    app_row_id=app_row_id,
                    app_id=app_id_val,
                    subdomain=subdomain,
                    hostname=hostname,
                    upstream_service=upstream_service,
                    upstream_host=upstream_host,
                    internal_port=internal_port,
                    enabled=False,
                    tls_mode=tls_mode,
                    sync_status=RouteSyncStatus.REMOVED.value,
                    snippet_sha256=None,
                    last_synced_at=now,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
                off_db.add(r_row)
            else:
                r_row.subdomain = subdomain
                r_row.hostname = hostname
                r_row.enabled = False
                r_row.sync_status = RouteSyncStatus.REMOVED.value
                r_row.snippet_sha256 = None
                r_row.last_synced_at = now
                r_row.last_error = None
                r_row.updated_at = now

            if a_row is not None:
                a_row.routing_enabled = False
                a_row.subdomain = subdomain
                a_row.updated_at = now

            record_event(
                off_db,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_user.id,
                action="route.updated",
                target_type="app",
                target_id=app_id_val,
                outcome=AuditOutcome.SUCCESS,
                request_id=owner_req_id,
                source_ip=source_ip,
                details={"enabled": False, "hostname": hostname},
            )
            off_db.commit()
            off_db.refresh(r_row)
            return r_row
    finally:
        _release_route_lock(
            session_factory,
            app_row_id=app_row_id,
            owner_request_id=owner_req_id,
        )


def sync_all_routes(
    db: OrmSession,
    *,
    agent_client: AgentClient,
    settings: Settings,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> dict[str, Any]:
    """Reconcile all enabled routes with ``hub-caddy``."""
    routes = list(db.scalars(select(Route).where(Route.enabled.is_(True))).all())
    synced_count = 0
    error_count = 0
    results: list[dict[str, Any]] = []
    req_id = request_id or f"req_{uuid.uuid4().hex}"

    for r_row in routes:
        app_row = db.get(App, r_row.app_row_id)
        health_path = "/health"
        dep_id: str | None = app_row.active_deployment_id if app_row is not None else None
        if app_row is not None:
            try:
                manifest = validate_manifest_yaml(app_row.manifest_yaml)
                health_path = manifest.healthcheck.path
            except RegistrationValidationError:
                pass

        now = _utcnow()
        try:
            res = agent_client.sync_caddy_route(
                SyncCaddyRouteParams(
                    app_row_id=r_row.app_row_id,
                    app_id=r_row.app_id,
                    action="upsert",
                    subdomain=r_row.subdomain,
                    domain_suffix=settings.ingress_domain_suffix,
                    internal_port=r_row.internal_port,
                    tls_mode=r_row.tls_mode,  # type: ignore[arg-type]
                    health_path=health_path,
                    deployment_id=dep_id,
                ),
                request_id=req_id,
                actor_id=actor_user.id,
            )
            r_row.sync_status = RouteSyncStatus.SYNCED.value
            r_row.snippet_sha256 = res.get("snippet_sha256")
            r_row.last_synced_at = now
            r_row.last_error = None
            r_row.updated_at = now
            synced_count += 1
            results.append({"app_id": r_row.app_id, "hostname": r_row.hostname, "status": "synced"})
        except AgentClientError as exc:
            r_row.sync_status = RouteSyncStatus.ERROR.value
            r_row.last_error = str(exc)[:512]
            r_row.updated_at = now
            error_count += 1
            results.append(
                {
                    "app_id": r_row.app_id,
                    "hostname": r_row.hostname,
                    "status": "error",
                    "error_code": exc.code.value,
                }
            )

    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="route.sync",
        target_type="system",
        target_id="hub-caddy",
        outcome=AuditOutcome.SUCCESS,
        request_id=req_id,
        source_ip=source_ip,
        details={"synced_count": synced_count, "error_count": error_count},
    )
    db.commit()
    return {
        "synced_count": synced_count,
        "error_count": error_count,
        "results": results,
    }
