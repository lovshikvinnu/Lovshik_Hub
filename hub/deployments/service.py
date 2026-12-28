"""Control-plane lifecycle orchestration, 3-tier config resolution, and port approvals.

Plane-separation rule: must NEVER import ``docker``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import logging
import math
from typing import Any
import uuid

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.agent.client import (
    AgentClient,
    AgentClientError,
    AgentUnavailableError,
    map_agent_error_to_hub_api_error,
)
from hub.agent.protocol import (
    AgentErrorCode,
    DeployStackParams,
    EffectiveConfig,
    GetTelemetryParams,
    InspectStackParams,
    PurgeStackParams,
    RollbackTarget,
    SourceSpec,
    StopStackParams,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, decode_cursor, encode_cursor
from hub.audit.service import record_event, record_failure_event
from hub.config.settings import Settings
from hub.db.models.app import App, AppActualState, AppDesiredState
from hub.db.models.app_operation_lock import AppLockOperation, AppOperationLock
from hub.db.models.app_port_approval import AppPortApproval
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.deployment import (
    Deployment,
    DeploymentAction,
    DeploymentFailurePhase,
    DeploymentStatus,
)
from hub.db.models.route import Route, RouteSyncStatus
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.overrides.service import (
    DEFAULT_CPUS,
    DEFAULT_LOG_MAX_FILE,
    DEFAULT_LOG_MAX_SIZE,
    DEFAULT_MEMORY_MB,
    resolve_effective_bundle,
)
from hub.schemas.deployments import DeclaredPortView, PortApprovalRequest, PortApprovalResponse, PurgeRequest
from hub.validation.exceptions import RegistrationValidationError
from hub.validation.service import validate_manifest_yaml

logger = logging.getLogger(__name__)

LOG_MAX_SIZE = DEFAULT_LOG_MAX_SIZE
LOG_MAX_FILE = DEFAULT_LOG_MAX_FILE
LOCK_TTL_SECONDS = 900
MAX_LOG_TAIL_BYTES = 65_536

_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_IPV6_ULA_NET = ipaddress.ip_network("fc00::/7")
_VPN_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_ALLOWED_START_STATES: dict[str, frozenset[str]] = {
    "deploy": frozenset(
        {
            AppActualState.REGISTERED.value,
            AppActualState.STOPPED.value,
            AppActualState.RUNNING_HEALTHY.value,
            AppActualState.DEGRADED.value,
            AppActualState.FAILED.value,
        }
    ),
    "start": frozenset({AppActualState.STOPPED.value}),
    "restart": frozenset(
        {
            AppActualState.RUNNING_HEALTHY.value,
            AppActualState.DEGRADED.value,
        }
    ),
    "rollback": frozenset(
        {
            AppActualState.FAILED.value,
            AppActualState.DEGRADED.value,
            AppActualState.RUNNING_HEALTHY.value,
            AppActualState.STOPPED.value,
        }
    ),
    "stop": frozenset(
        {
            AppActualState.RUNNING_HEALTHY.value,
            AppActualState.DEGRADED.value,
            AppActualState.FAILED.value,
            AppActualState.STOPPED.value,
            AppActualState.UNKNOWN.value,
        }
    ),
    "purge": frozenset(
        {
            AppActualState.REGISTERED.value,
            AppActualState.STOPPED.value,
            AppActualState.FAILED.value,
        }
    ),
}

_VALID_FAILURE_PHASES = frozenset(member.value for member in DeploymentFailurePhase)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _truncate_log_tail_utf8(text: str | None) -> str | None:
    if text is None:
        return None
    raw = text.encode("utf-8")
    if len(raw) <= MAX_LOG_TAIL_BYTES:
        return text
    tail = raw[-MAX_LOG_TAIL_BYTES:]
    while tail and (tail[0] & 0b1100_0000) == 0b1000_0000:
        tail = tail[1:]
    return tail.decode("utf-8", errors="ignore")


def _forbidden_host_ports(settings: Settings) -> frozenset[int]:
    return frozenset({22, 80, 443, settings.caddy_http_port, settings.caddy_https_port})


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


def _parse_app_manifest(app_row: App) -> Any:
    try:
        return validate_manifest_yaml(app_row.manifest_yaml)
    except RegistrationValidationError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, exc.detail) from exc


def resolve_effective_config(
    db: OrmSession,
    *,
    app_row: App,
    settings: Settings,
) -> EffectiveConfig:
    """Resolve 3-tier effective config (Tier 1 Hub > Tier 2 DB overrides/approvals/routes > Tier 3 manifest)."""
    return resolve_effective_bundle(db, app_row=app_row, settings=settings).effective_config


def _validate_bind_ip_for_scope(
    raw_ip: str,
    bind_scope: str,
    settings: Settings,
) -> str:
    try:
        addr = ipaddress.ip_address(raw_ip.strip())
    except ValueError as exc:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "host_bind_ip must be a valid IPv4 or IPv6 literal.",
        ) from exc

    if bind_scope == "loopback":
        if str(addr) not in ("127.0.0.1", "::1"):
            raise HubAPIError(
                ErrorCode.COMPOSE_SECURITY_VIOLATION,
                "loopback bind_scope strictly requires 127.0.0.1 or ::1.",
            )
    elif bind_scope == "lan":
        is_rfc1918 = isinstance(addr, ipaddress.IPv4Address) and any(
            addr in net for net in _RFC1918_NETS
        )
        is_ula = isinstance(addr, ipaddress.IPv6Address) and (addr in _IPV6_ULA_NET)
        if not (is_rfc1918 or is_ula) or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
            raise HubAPIError(
                ErrorCode.COMPOSE_SECURITY_VIOLATION,
                "lan bind_scope requires an RFC 1918 IPv4 or IPv6 ULA address.",
            )
    elif bind_scope == "vpn":
        if not (isinstance(addr, ipaddress.IPv4Address) and addr in _VPN_CGNAT_NET):
            raise HubAPIError(
                ErrorCode.COMPOSE_SECURITY_VIOLATION,
                "vpn bind_scope requires an address in 100.64.0.0/10.",
            )
    elif bind_scope == "all_interfaces":
        if str(addr) not in ("0.0.0.0", "::"):
            raise HubAPIError(
                ErrorCode.COMPOSE_SECURITY_VIOLATION,
                "all_interfaces bind_scope strictly requires 0.0.0.0 or ::.",
            )
        if settings.env == "development" or not settings.allow_wildcard_port_bind:
            raise HubAPIError(
                ErrorCode.COMPOSE_SECURITY_VIOLATION,
                "Wildcard interface port binding is disabled by Hub security policy.",
            )
    else:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Unsupported bind_scope.")

    return str(addr)


def _ips_conflict(ip_a: str, ip_b: str) -> bool:
    addr_a = ipaddress.ip_address(ip_a)
    addr_b = ipaddress.ip_address(ip_b)
    if addr_a.version != addr_b.version:
        return False
    if addr_a == addr_b:
        return True
    return addr_a.is_unspecified or addr_b.is_unspecified


def list_declared_ports(db: OrmSession, *, app_id: str) -> list[DeclaredPortView]:
    """List declared manifest ports merged with active Tier 2 approvals."""
    app_row = _get_live_app(db, app_id)
    manifest = _parse_app_manifest(app_row)
    approvals = list(
        db.scalars(
            select(AppPortApproval).where(
                AppPortApproval.app_row_id == app_row.id,
                AppPortApproval.revoked_at.is_(None),
            )
        ).all()
    )
    by_name = {a.port_name: a for a in approvals}
    result: list[DeclaredPortView] = []
    for port in manifest.runtime.ports:
        appr = by_name.get(port.name)
        result.append(
            DeclaredPortView(
                port_name=port.name,
                service=port.service,
                container_port=port.container_port,
                protocol=port.protocol,
                host_expose_requested=bool(port.host_expose_requested),
                approval=PortApprovalResponse.model_validate(appr) if appr is not None else None,
            )
        )
    return result


def upsert_port_approval(
    db: OrmSession,
    *,
    app_id: str,
    port_name: str,
    payload: PortApprovalRequest,
    settings: Settings,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> AppPortApproval:
    """Create or replace an active Tier 2 host port approval with IMP-ARC-02 checks."""
    app_row = _get_live_app(db, app_id)
    manifest = _parse_app_manifest(app_row)
    decl = next((p for p in manifest.runtime.ports if p.name == port_name), None)
    if decl is None:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"Port '{port_name}' is not declared in hub-app.yaml.",
        )

    if payload.host_port in _forbidden_host_ports(settings):
        raise HubAPIError(
            ErrorCode.COMPOSE_SECURITY_VIOLATION,
            f"Host port {payload.host_port} is reserved and cannot be approved.",
        )

    normalized_ip = _validate_bind_ip_for_scope(payload.host_bind_ip, payload.bind_scope, settings)

    # Existing active approval for this exact app/port target (replaced atomically by revoking old).
    existing_same_target = db.scalars(
        select(AppPortApproval).where(
            AppPortApproval.app_row_id == app_row.id,
            AppPortApproval.service == decl.service,
            AppPortApproval.container_port == decl.container_port,
            AppPortApproval.protocol == decl.protocol,
            AppPortApproval.revoked_at.is_(None),
        )
    ).first()

    # Cross-app (and other-port) overlap check including wildcard in same IP family.
    other_active = list(
        db.scalars(
            select(AppPortApproval).where(
                AppPortApproval.host_port == payload.host_port,
                AppPortApproval.protocol == decl.protocol,
                AppPortApproval.revoked_at.is_(None),
            )
        ).all()
    )
    for other in other_active:
        if existing_same_target is not None and other.id == existing_same_target.id:
            continue
        if _ips_conflict(normalized_ip, other.host_bind_ip):
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Requested host port binding overlaps with an existing active approval.",
            )

    now = _utcnow()
    if existing_same_target is not None:
        existing_same_target.revoked_at = now
        existing_same_target.updated_at = now
        db.flush()

    approval = AppPortApproval(
        app_row_id=app_row.id,
        port_name=decl.name,
        service=decl.service,
        container_port=decl.container_port,
        protocol=decl.protocol,
        host_port=payload.host_port,
        host_bind_ip=normalized_ip,
        bind_scope=payload.bind_scope,
        reason=payload.reason,
        approved_by_user_id=actor_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(approval)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Host port binding conflicts with an existing active approval.",
        ) from exc

    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.port.approved",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "port_name": decl.name,
            "service": decl.service,
            "container_port": decl.container_port,
            "host_port": payload.host_port,
            "protocol": decl.protocol,
            "host_bind_ip": normalized_ip,
            "bind_scope": payload.bind_scope,
        },
    )
    db.commit()
    db.refresh(approval)
    return approval


def revoke_port_approval(
    db: OrmSession,
    *,
    app_id: str,
    port_name: str,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Soft-revoke an active host port approval via ``revoked_at``."""
    app_row = _get_live_app(db, app_id)
    approval = db.scalars(
        select(AppPortApproval).where(
            AppPortApproval.app_row_id == app_row.id,
            AppPortApproval.port_name == port_name,
            AppPortApproval.revoked_at.is_(None),
        )
    ).first()
    if approval is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Active port approval was not found.")

    now = _utcnow()
    approval.revoked_at = now
    approval.updated_at = now

    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.port.revoked",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "port_name": approval.port_name,
            "host_port": approval.host_port,
            "protocol": approval.protocol,
        },
    )
    db.commit()


def _preflight_ping(agent_client: AgentClient, *, request_id: str, actor_id: str) -> None:
    try:
        ping_res = agent_client.ping(request_id=request_id, actor_id=actor_id)
    except AgentClientError as exc:
        raise map_agent_error_to_hub_api_error(exc) from exc

    if not ping_res.get("docker_reachable") or not ping_res.get("compose_available"):
        raise HubAPIError(
            ErrorCode.AGENT_UNAVAILABLE,
            "Execution backend (Docker or Compose v2) is unavailable.",
        )


def _acquire_operation_lock(
    db: OrmSession,
    *,
    app_row_id: str,
    operation: AppLockOperation,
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

    lock = AppOperationLock(
        app_row_id=app_row_id,
        operation=operation.value,
        owner_request_id=owner_request_id,
        acquired_at=now,
        expires_at=now + timedelta(seconds=LOCK_TTL_SECONDS),
    )
    db.add(lock)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Another operation is currently active for this application.",
        ) from exc


def _release_operation_lock(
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
        logger.exception(
            "Failed to release app_operation_lock (app_row_id=%s, owner=%s).",
            app_row_id,
            owner_request_id,
        )


def _run_deployment_worker(
    *,
    session_factory: sessionmaker[OrmSession],
    agent_client: AgentClient,
    settings: Settings,
    app_row_id: str,
    app_id: str,
    deployment_id: str,
    action: str,
    owner_request_id: str,
    actor_id: str,
    source_ip: str | None,
    params: DeployStackParams,
) -> None:
    """Background worker executing deploy/start/restart/rollback with fresh OrmSession."""
    try:
        # Phase 1: mark running + deploying and COMMIT before IPC call.
        with session_factory() as db:
            dep = db.get(Deployment, deployment_id)
            app_row = db.get(App, app_row_id)
            if dep is None or app_row is None:
                return
            dep.status = DeploymentStatus.RUNNING.value
            dep.started_at = _utcnow()
            app_row.actual_state = AppActualState.DEPLOYING.value
            app_row.updated_at = _utcnow()
            db.commit()

        # Phase 2: execute IPC call outside any DB transaction.
        ipc_error: AgentClientError | None = None
        ipc_result: dict[str, Any] | None = None
        try:
            ipc_result = agent_client.deploy_stack(
                params,
                request_id=owner_request_id,
                actor_id=actor_id,
            )
        except AgentClientError as exc:
            ipc_error = exc
        except Exception:
            logger.exception("Unexpected worker error during deploy_stack (deployment=%s).", deployment_id)
            ipc_error = AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="agent_error",
                retryable=False,
                detail="Unexpected execution error.",
            )

        # Phase 3: persist terminal state in a fresh transaction.
        now = _utcnow()
        if ipc_error is None and ipc_result is not None:
            with session_factory() as db:
                dep = db.get(Deployment, deployment_id)
                app_row = db.get(App, app_row_id)
                if dep is not None and app_row is not None:
                    dep.status = DeploymentStatus.SUCCEEDED.value
                    dep.source_revision = ipc_result.get("source_revision") or dep.source_revision
                    dep.override_sha256 = ipc_result.get("override_sha256")
                    dep.override_yaml = ipc_result.get("override_yaml")
                    if "image_tags" in ipc_result:
                        dep.image_tags_json = json.dumps(ipc_result["image_tags"], sort_keys=True)
                    dep.log_tail = _truncate_log_tail_utf8(ipc_result.get("log_tail"))
                    dep.finished_at = now
                    app_row.actual_state = AppActualState.RUNNING_HEALTHY.value
                    app_row.active_deployment_id = deployment_id
                    app_row.last_inspected_at = now
                    app_row.updated_at = now
                    record_event(
                        db,
                        actor_type=AuditActorType.ADMIN,
                        actor_id=actor_id,
                        action=f"app.{action}.succeeded",
                        target_type="app",
                        target_id=app_id,
                        outcome=AuditOutcome.SUCCESS,
                        request_id=owner_request_id,
                        source_ip=source_ip,
                        details={
                            "deployment_id": deployment_id,
                            "source_revision": dep.source_revision,
                        },
                    )
                    db.commit()
        else:
            assert ipc_error is not None
            err_details = ipc_error.details or {}
            phase = ipc_error.phase if ipc_error.phase in _VALID_FAILURE_PHASES else DeploymentFailurePhase.AGENT_ERROR.value
            with session_factory() as db:
                dep = db.get(Deployment, deployment_id)
                app_row = db.get(App, app_row_id)
                if dep is not None and app_row is not None:
                    dep.status = DeploymentStatus.FAILED.value
                    dep.failure_phase = phase
                    dep.error_code = ipc_error.code.value
                    dep.error_summary = str(ipc_error.detail)[:512]
                    if err_details.get("source_revision"):
                        dep.source_revision = str(err_details["source_revision"])[:71]
                    if err_details.get("override_sha256"):
                        dep.override_sha256 = str(err_details["override_sha256"])[:64]
                    if err_details.get("override_yaml"):
                        dep.override_yaml = str(err_details["override_yaml"])
                    if err_details.get("image_tags"):
                        dep.image_tags_json = json.dumps(err_details["image_tags"], sort_keys=True)
                    dep.log_tail = _truncate_log_tail_utf8(
                        str(err_details["log_tail"]) if err_details.get("log_tail") is not None else None
                    )
                    dep.finished_at = now
                    app_row.actual_state = AppActualState.FAILED.value
                    app_row.updated_at = now
                    db.commit()

            # No automatic rollback on failure (IMP-LC-01).
            record_failure_event(
                session_factory=session_factory,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_id,
                action=f"app.{action}.failed",
                target_type="app",
                target_id=app_id,
                outcome=AuditOutcome.FAILURE,
                request_id=owner_request_id,
                source_ip=source_ip,
                details={
                    "deployment_id": deployment_id,
                    "failure_phase": phase,
                    "error_code": ipc_error.code.value,
                },
            )
    finally:
        _release_operation_lock(
            session_factory,
            app_row_id=app_row_id,
            owner_request_id=owner_request_id,
        )


def _run_stop_worker(
    *,
    session_factory: sessionmaker[OrmSession],
    agent_client: AgentClient,
    app_row_id: str,
    app_id: str,
    owner_request_id: str,
    actor_id: str,
    source_ip: str | None,
) -> None:
    try:
        try:
            agent_client.stop_stack(
                StopStackParams(app_row_id=app_row_id, app_id=app_id),
                request_id=owner_request_id,
                actor_id=actor_id,
            )
        except Exception:
            logger.exception("Stop worker failed for app=%s.", app_id)
            with session_factory() as db:
                app_row = db.get(App, app_row_id)
                if app_row is not None:
                    app_row.actual_state = AppActualState.UNKNOWN.value
                    app_row.updated_at = _utcnow()
                    db.commit()
            record_failure_event(
                session_factory=session_factory,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_id,
                action="app.stop.failed",
                target_type="app",
                target_id=app_id,
                outcome=AuditOutcome.FAILURE,
                request_id=owner_request_id,
                source_ip=source_ip,
                details={"reason": "agent_error"},
            )
            return

        now = _utcnow()
        with session_factory() as db:
            app_row = db.get(App, app_row_id)
            if app_row is not None:
                app_row.actual_state = AppActualState.STOPPED.value
                app_row.desired_state = AppDesiredState.STOPPED.value
                app_row.active_deployment_id = None
                app_row.last_inspected_at = now
                app_row.updated_at = now
                record_event(
                    db,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_id,
                    action="app.stop.completed",
                    target_type="app",
                    target_id=app_id,
                    outcome=AuditOutcome.SUCCESS,
                    request_id=owner_request_id,
                    source_ip=source_ip,
                )
                db.commit()
    finally:
        _release_operation_lock(
            session_factory,
            app_row_id=app_row_id,
            owner_request_id=owner_request_id,
        )


def _run_purge_worker(
    *,
    session_factory: sessionmaker[OrmSession],
    agent_client: AgentClient,
    app_row_id: str,
    app_id: str,
    owner_request_id: str,
    actor_id: str,
    source_ip: str | None,
    params: PurgeStackParams,
) -> None:
    try:
        try:
            purge_res = agent_client.purge_stack(
                params,
                request_id=owner_request_id,
                actor_id=actor_id,
            )
        except Exception:
            logger.exception("Purge worker failed for app=%s.", app_id)
            with session_factory() as db:
                app_row = db.get(App, app_row_id)
                if app_row is not None:
                    app_row.actual_state = AppActualState.UNKNOWN.value
                    app_row.updated_at = _utcnow()
                    db.commit()
            record_failure_event(
                session_factory=session_factory,
                actor_type=AuditActorType.ADMIN,
                actor_id=actor_id,
                action="app.purge.failed",
                target_type="app",
                target_id=app_id,
                outcome=AuditOutcome.FAILURE,
                request_id=owner_request_id,
                source_ip=source_ip,
                details={"reason": "agent_error"},
            )
            return

        now = _utcnow()
        with session_factory() as db:
            app_row = db.get(App, app_row_id)
            if app_row is not None:
                app_row.purged_at = now
                app_row.unregistered_at = now
                app_row.routing_enabled = False
                app_row.desired_state = AppDesiredState.UNREGISTERED.value
                app_row.actual_state = AppActualState.UNREGISTERED.value
                app_row.active_deployment_id = None
                app_row.updated_at = now

                route_row = db.scalars(select(Route).where(Route.app_row_id == app_row.id)).first()
                if route_row is not None:
                    route_row.enabled = False
                    route_row.sync_status = RouteSyncStatus.REMOVED.value
                    route_row.last_synced_at = now
                    route_row.updated_at = now

                record_event(
                    db,
                    actor_type=AuditActorType.ADMIN,
                    actor_id=actor_id,
                    action="app.purge.completed",
                    target_type="app",
                    target_id=app_id,
                    outcome=AuditOutcome.SUCCESS,
                    request_id=owner_request_id,
                    source_ip=source_ip,
                    details={
                        "removed_containers": purge_res.get("removed_containers", []),
                        "removed_volumes": purge_res.get("removed_volumes", []),
                        "removed_networks": purge_res.get("removed_networks", []),
                        "removed_images": purge_res.get("removed_images", []),
                        "removed_project_dir": bool(purge_res.get("removed_project_dir", False)),
                        "removed_secrets_file": bool(purge_res.get("removed_secrets_file", False)),
                    },
                )
                db.commit()
    finally:
        _release_operation_lock(
            session_factory,
            app_row_id=app_row_id,
            owner_request_id=owner_request_id,
        )


def dispatch_deployment(
    db: OrmSession,
    *,
    session_factory: sessionmaker[OrmSession],
    executor: ThreadPoolExecutor,
    agent_client: AgentClient,
    settings: Settings,
    app_id: str,
    action: str,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
    source_ref_override: str | None = None,
    target_deployment_id: str | None = None,
) -> Deployment:
    """Validate pre-flight, acquire lock, persist queued Deployment, and submit worker."""
    app_row = _get_live_app(db, app_id)
    allowed = _ALLOWED_START_STATES[action]
    if app_row.actual_state not in allowed:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            f"Cannot perform '{action}' while application is in state '{app_row.actual_state}'.",
        )

    owner_req_id = request_id or f"req_{uuid.uuid4().hex}"
    _preflight_ping(agent_client, request_id=owner_req_id, actor_id=actor_user.id)

    manifest = _parse_app_manifest(app_row)
    required_keys = (
        sorted({item.name for item in manifest.env.required_secrets})
        if manifest.env is not None
        else []
    )
    if required_keys:
        try:
            secret_meta = agent_client.list_secret_keys(
                app_row.app_id,
                request_id=f"{owner_req_id}_sec"[:64],
                actor_id=actor_user.id,
            )
        except AgentClientError as exc:
            raise map_agent_error_to_hub_api_error(exc) from exc
        if not secret_meta.get("sops_available") or not secret_meta.get("age_key_ready"):
            raise HubAPIError(
                ErrorCode.AGENT_UNAVAILABLE,
                "Encrypted secrets backend (SOPS/age) is unavailable.",
            )
        configured = {str(k) for k in (secret_meta.get("configured_keys") or [])}
        missing = sorted(set(required_keys) - configured)
        if missing:
            raise HubAPIError(
                ErrorCode.MANIFEST_VALIDATION_FAILED,
                f"Missing required secret(s): {', '.join(missing)}.",
            )

    if app_row.source_type == "oci" and source_ref_override is not None:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "source_ref override is not supported for digest-pinned OCI applications.",
        )

    rollback_target: RollbackTarget | None = None
    rollback_of_id: str | None = None
    pinned_image_tags: dict[str, str] | None = None
    effective_source_ref = source_ref_override or app_row.source_ref
    pinned_rev: str | None = app_row.source_ref if app_row.source_type == "oci" else None

    if action in ("start", "restart"):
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
                "No prior succeeded deployment available to start/restart; run deploy first.",
            )
        try:
            prior_tags = json.loads(prior_dep.image_tags_json)
        except Exception as exc:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "No prior succeeded deployment available to start/restart; run deploy first.",
            ) from exc
        if not isinstance(prior_tags, dict) or not prior_tags:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "No prior succeeded deployment available to start/restart; run deploy first.",
            )
        pinned_rev = prior_dep.source_revision
        pinned_image_tags = prior_tags
    elif action == "rollback":
        if not target_deployment_id:
            raise HubAPIError(ErrorCode.INVALID_REQUEST, "target_deployment_id is required.")
        target_dep = db.get(Deployment, target_deployment_id)
        if target_dep is None or target_dep.app_row_id != app_row.id:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Target deployment was not found.")
        if target_dep.status != DeploymentStatus.SUCCEEDED.value:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Rollback target deployment must have status 'succeeded'.",
            )
        if not target_dep.source_revision:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Rollback target deployment lacks an immutable source revision.",
            )
        try:
            parsed_tags = json.loads(target_dep.image_tags_json)
        except Exception as exc:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Rollback target deployment image tags are unreadable.",
            ) from exc
        if not isinstance(parsed_tags, dict) or not parsed_tags:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                "Rollback target deployment lacks immutable image tags.",
            )
        rollback_target = RollbackTarget(
            source_revision=target_dep.source_revision,
            image_tags=parsed_tags,
        )
        rollback_of_id = target_dep.id
        pinned_rev = target_dep.source_revision

    eff_bundle = resolve_effective_bundle(db, app_row=app_row, settings=settings)
    eff_cfg = eff_bundle.effective_config
    eff_snapshot = eff_cfg.model_dump(mode="json")
    eff_snapshot["config_override_version"] = eff_bundle.override_version
    eff_snapshot["config_override_sha256"] = eff_bundle.override_sha256
    eff_snapshot["clamped_fields"] = list(eff_bundle.clamped_fields)
    eff_snapshot["healthcheck"] = {
        "wait_timeout_s": eff_bundle.health_wait_timeout_s,
        "poll_interval_s": eff_bundle.health_poll_interval_s,
    }

    if settings.memory_budget_mode == "enforce" and action in ("deploy", "start"):
        try:
            telemetry = agent_client.get_telemetry(
                GetTelemetryParams(include_apps=True),
                request_id=f"{owner_req_id}_mem"[:64],
                actor_id=actor_user.id,
            )
        except AgentClientError as exc:
            raise map_agent_error_to_hub_api_error(exc) from exc

        budget = telemetry.get("memory_budget") or {}
        reserve_mb = int(budget.get("reserve_mb", settings.host_memory_reserve_mb))
        allocatable_mb = int(budget.get("allocatable_mb", 0))
        available_mb = int(budget.get("available_mb", 0))
        allocated_limits_mb = int(budget.get("allocated_limits_mb", 0))

        # Avoid double-counting this app's existing running container limits on redeploy.
        existing_app_bytes = 0
        for app_entry in telemetry.get("apps") or []:
            if app_entry.get("app_id") == app_row.app_id:
                for cont in app_entry.get("containers") or []:
                    if cont.get("state") == "running" and isinstance(cont.get("mem_limit_bytes"), int):
                        existing_app_bytes += int(cont["mem_limit_bytes"])
        existing_app_mb = existing_app_bytes // (1024 * 1024)
        requested_mb = math.ceil(float(eff_cfg.memory_mb))
        projected_allocated_mb = max(0, allocated_limits_mb - existing_app_mb) + requested_mb

        if available_mb < reserve_mb or projected_allocated_mb > allocatable_mb:
            raise HubAPIError(
                ErrorCode.STATE_OR_LOCK_CONFLICT,
                (
                    f"Host memory budget exceeded in enforce mode "
                    f"(available={available_mb} MB, reserve={reserve_mb} MB, "
                    f"projected={projected_allocated_mb} MB, allocatable={allocatable_mb} MB)."
                ),
            )

    _acquire_operation_lock(
        db,
        app_row_id=app_row.id,
        operation=AppLockOperation(action),
        owner_request_id=owner_req_id,
    )

    now = _utcnow()
    deployment = Deployment(
        id=str(uuid.uuid4()),
        app_row_id=app_row.id,
        app_id=app_row.app_id,
        action=DeploymentAction(action).value,
        status=DeploymentStatus.QUEUED.value,
        trigger_actor_id=actor_user.id,
        source_type=app_row.source_type,
        source_url=app_row.source_url,
        source_ref=effective_source_ref,
        source_revision=pinned_rev,
        manifest_version=app_row.manifest_version,
        manifest_sha256=_sha256_text(app_row.manifest_yaml),
        compose_sha256=_sha256_text(app_row.compose_yaml),
        effective_config_json=json.dumps(eff_snapshot, sort_keys=True),
        rollback_of_deployment_id=rollback_of_id,
        created_at=now,
    )
    app_row.desired_state = AppDesiredState.RUNNING.value
    app_row.updated_at = now
    db.add(deployment)
    db.flush()

    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action=f"app.{action}",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=owner_req_id,
        source_ip=source_ip,
        details={"deployment_id": deployment.id, "source_ref": effective_source_ref},
    )
    db.commit()
    db.refresh(deployment)

    params = DeployStackParams(
        action=action,  # type: ignore[arg-type]
        app_row_id=app_row.id,
        app_id=app_row.app_id,
        deployment_id=deployment.id,
        source=SourceSpec(
            type=app_row.source_type,  # type: ignore[arg-type]
            source_url=app_row.source_url,
            source_ref=effective_source_ref,
            pinned_revision=pinned_rev,
        ),
        manifest_yaml=app_row.manifest_yaml,
        compose_yaml=app_row.compose_yaml,
        effective_config=eff_cfg,
        rollback_target=rollback_target,
        pinned_image_tags=pinned_image_tags,
        health_wait_timeout_s=eff_bundle.health_wait_timeout_s,
        health_poll_interval_s=eff_bundle.health_poll_interval_s,
        retain_image_tags=settings.retained_image_tags,
    )

    try:
        executor.submit(
            _run_deployment_worker,
            session_factory=session_factory,
            agent_client=agent_client,
            settings=settings,
            app_row_id=app_row.id,
            app_id=app_row.app_id,
            deployment_id=deployment.id,
            action=action,
            owner_request_id=owner_req_id,
            actor_id=actor_user.id,
            source_ip=source_ip,
            params=params,
        )
    except Exception as exc:
        with session_factory() as fail_db:
            dep_fail = fail_db.get(Deployment, deployment.id)
            if dep_fail is not None:
                dep_fail.status = DeploymentStatus.FAILED.value
                dep_fail.failure_phase = DeploymentFailurePhase.AGENT_ERROR.value
                dep_fail.error_code = ErrorCode.AGENT_UNAVAILABLE.value
                dep_fail.error_summary = "Lifecycle executor unavailable."
                dep_fail.finished_at = _utcnow()
                fail_db.commit()
        _release_operation_lock(
            session_factory,
            app_row_id=app_row.id,
            owner_request_id=owner_req_id,
        )
        raise HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Lifecycle executor unavailable.") from exc

    return deployment


def dispatch_stop(
    db: OrmSession,
    *,
    session_factory: sessionmaker[OrmSession],
    executor: ThreadPoolExecutor,
    agent_client: AgentClient,
    app_id: str,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> str:
    """Validate pre-flight, acquire lock, update desired_state=stopped, submit stop worker."""
    app_row = _get_live_app(db, app_id)
    if app_row.actual_state not in _ALLOWED_START_STATES["stop"]:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            f"Cannot stop application while in state '{app_row.actual_state}'.",
        )
    owner_req_id = request_id or f"req_{uuid.uuid4().hex}"
    _preflight_ping(agent_client, request_id=owner_req_id, actor_id=actor_user.id)

    _acquire_operation_lock(
        db,
        app_row_id=app_row.id,
        operation=AppLockOperation.STOP,
        owner_request_id=owner_req_id,
    )
    app_row.desired_state = AppDesiredState.STOPPED.value
    app_row.updated_at = _utcnow()
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.stop",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=owner_req_id,
        source_ip=source_ip,
    )
    db.commit()

    try:
        executor.submit(
            _run_stop_worker,
            session_factory=session_factory,
            agent_client=agent_client,
            app_row_id=app_row.id,
            app_id=app_row.app_id,
            owner_request_id=owner_req_id,
            actor_id=actor_user.id,
            source_ip=source_ip,
        )
    except Exception as exc:
        _release_operation_lock(
            session_factory,
            app_row_id=app_row.id,
            owner_request_id=owner_req_id,
        )
        raise HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Lifecycle executor unavailable.") from exc

    return owner_req_id


def dispatch_purge(
    db: OrmSession,
    *,
    session_factory: sessionmaker[OrmSession],
    executor: ThreadPoolExecutor,
    agent_client: AgentClient,
    app_id: str,
    payload: PurgeRequest,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> str:
    """Validate double-confirmation and state, acquire lock, and submit purge worker."""
    app_row = _get_live_app(db, app_id)
    if payload.confirm_app_id != app_row.app_id or payload.confirm_destroy_volumes is not True:
        raise HubAPIError(
            ErrorCode.PURGE_CONFIRMATION_REQUIRED,
            "Explicit confirm_app_id match and confirm_destroy_volumes=true are required.",
        )

    if app_row.actual_state not in _ALLOWED_START_STATES["purge"]:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            f"Application must be stopped/registered/failed before purge (current: '{app_row.actual_state}').",
        )

    owner_req_id = request_id or f"req_{uuid.uuid4().hex}"
    _preflight_ping(agent_client, request_id=owner_req_id, actor_id=actor_user.id)

    _acquire_operation_lock(
        db,
        app_row_id=app_row.id,
        operation=AppLockOperation.PURGE,
        owner_request_id=owner_req_id,
    )
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.purge",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=owner_req_id,
        source_ip=source_ip,
        details={
            "reason": payload.reason,
            "remove_images": payload.remove_images,
            "remove_project_dir": payload.remove_project_dir,
            "remove_secrets": payload.remove_secrets,
        },
    )
    db.commit()

    params = PurgeStackParams(
        app_row_id=app_row.id,
        app_id=app_row.app_id,
        remove_volumes=True,
        remove_images=payload.remove_images,
        remove_project_dir=payload.remove_project_dir,
        remove_secrets=payload.remove_secrets,
    )
    try:
        executor.submit(
            _run_purge_worker,
            session_factory=session_factory,
            agent_client=agent_client,
            app_row_id=app_row.id,
            app_id=app_row.app_id,
            owner_request_id=owner_req_id,
            actor_id=actor_user.id,
            source_ip=source_ip,
            params=params,
        )
    except Exception as exc:
        _release_operation_lock(
            session_factory,
            app_row_id=app_row.id,
            owner_request_id=owner_req_id,
        )
        raise HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Lifecycle executor unavailable.") from exc

    return owner_req_id


def list_app_deployments(
    db: OrmSession,
    *,
    app_id: str,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
) -> tuple[list[Deployment], str | None, bool]:
    """List deployments for an app ordered by ``(created_at ASC, id ASC)``."""
    app_row = _get_live_app(db, app_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_PAGE_LIMIT:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid limit parameter.")

    stmt = select(Deployment).where(Deployment.app_row_id == app_row.id)
    if cursor is not None:
        decoded = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Deployment.created_at > decoded.created_at,
                (Deployment.created_at == decoded.created_at) & (Deployment.id > decoded.id),
            )
        )
    rows = list(
        db.scalars(
            stmt.order_by(Deployment.created_at.asc(), Deployment.id.asc()).limit(limit + 1)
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


def get_deployment_detail(db: OrmSession, *, deployment_id: str) -> Deployment:
    """Return one deployment provenance record or raise 404."""
    dep = db.get(Deployment, deployment_id)
    if dep is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested deployment was not found.")
    return dep


def inspect_app_runtime(
    db: OrmSession,
    *,
    agent_client: AgentClient,
    app_id: str,
    actor_user: User,
    request_id: str | None,
) -> dict[str, Any]:
    """Fetch live runtime container state via the agent without altering desired_state."""
    app_row = _get_live_app(db, app_id)
    req_id = request_id or f"req_{uuid.uuid4().hex}"
    try:
        res = agent_client.inspect_stack(
            InspectStackParams(app_id=app_row.app_id, app_row_id=app_row.id),
            request_id=req_id,
            actor_id=actor_user.id,
        )
    except AgentClientError as exc:
        raise map_agent_error_to_hub_api_error(exc) from exc

    apps = res.get("apps") or []
    entry = apps[0] if apps else {
        "app_id": app_row.app_id,
        "app_row_id": app_row.id,
        "derived_actual_state": AppActualState.STOPPED.value,
        "containers": [],
    }
    return {
        "app_id": app_row.app_id,
        "desired_state": app_row.desired_state,
        "actual_state": entry.get("derived_actual_state", AppActualState.UNKNOWN.value),
        "deployment_id": entry.get("deployment_id"),
        "source_rev": entry.get("source_rev"),
        "containers": entry.get("containers", []),
    }


def reconcile_stale_deployments(
    session_factory: sessionmaker[OrmSession],
    agent_client: AgentClient,
) -> None:
    """Best-effort startup reconciliation for orphaned queued/running deployments & expired locks."""
    try:
        now = _utcnow()
        with session_factory() as db:
            # Clean up expired locks.
            expired_locks = list(
                db.scalars(
                    select(AppOperationLock).where(AppOperationLock.expires_at <= now)
                ).all()
            )
            for lock in expired_locks:
                db.delete(lock)

            stale_deps = list(
                db.scalars(
                    select(Deployment).where(
                        Deployment.status.in_(
                            [DeploymentStatus.QUEUED.value, DeploymentStatus.RUNNING.value]
                        )
                    )
                ).all()
            )
            db.commit()

        for dep in stale_deps:
            try:
                inspect_res = agent_client.inspect_stack(
                    InspectStackParams(app_id=dep.app_id, app_row_id=dep.app_row_id),
                    request_id=f"req_reconcile_{uuid.uuid4().hex[:16]}",
                )
                apps = inspect_res.get("apps") or []
                derived = (
                    apps[0].get("derived_actual_state", AppActualState.UNKNOWN.value)
                    if apps
                    else AppActualState.STOPPED.value
                )
                with session_factory() as db:
                    loaded_dep = db.get(Deployment, dep.id)
                    loaded_app = db.get(App, dep.app_row_id)
                    if loaded_dep is not None and loaded_dep.status in (
                        DeploymentStatus.QUEUED.value,
                        DeploymentStatus.RUNNING.value,
                    ):
                        loaded_dep.status = DeploymentStatus.FAILED.value
                        loaded_dep.failure_phase = DeploymentFailurePhase.AGENT_ERROR.value
                        loaded_dep.error_code = "AGENT_RESTARTED"
                        loaded_dep.error_summary = "Interrupted by Hub restart; reconciled with runtime."
                        loaded_dep.finished_at = _utcnow()
                    if loaded_app is not None:
                        loaded_app.actual_state = derived
                        loaded_app.last_inspected_at = _utcnow()
                        loaded_app.updated_at = _utcnow()
                    db.commit()
            except Exception:
                with session_factory() as db:
                    loaded_app = db.get(App, dep.app_row_id)
                    if loaded_app is not None:
                        loaded_app.actual_state = AppActualState.UNKNOWN.value
                        loaded_app.updated_at = _utcnow()
                    db.commit()
    except Exception:
        logger.warning("Best-effort stale deployment reconciliation skipped due to startup error.")
