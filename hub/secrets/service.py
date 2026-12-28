"""Control-plane orchestration for write-only SOPS + age secrets (delegates to hub-agent).

Plane-separation rule: must NEVER touch ``keys.txt``, invoke ``sops``, or import ``docker``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid

from sqlalchemy import select

from hub.agent.client import (
    AgentClient,
    AgentClientError,
    map_agent_error_to_hub_api_error,
)
from hub.agent.protocol import DeleteSecretParams, UpsertSecretsParams
from hub.agent.secrets_provider import (
    validate_secret_key_name,
    validate_secrets_map,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.audit.service import record_event
from hub.config.settings import Settings
from hub.db.models.app import App
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.deployment import Deployment, DeploymentStatus
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.schemas.secrets import (
    AppSecretsViewResponse,
    SecretKeyStatus,
    SecretUpsertRequest,
)
from hub.validation.exceptions import RegistrationValidationError
from hub.validation.service import validate_manifest_yaml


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


def _required_secret_names(app_row: App) -> list[str]:
    try:
        manifest = validate_manifest_yaml(app_row.manifest_yaml)
    except RegistrationValidationError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, exc.detail) from exc
    if manifest.env is None:
        return []
    return sorted({item.name for item in manifest.env.required_secrets})


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _compute_pending_redeploy(
    db: OrmSession,
    *,
    app_row: App,
    last_modified_at: datetime | None,
    file_exists: bool,
    deleted_post_deploy: bool = False,
) -> bool:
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

    if prior_dep is None:
        return False

    if deleted_post_deploy and not file_exists:
        return True

    if last_modified_at is None:
        return False

    ref_time = prior_dep.started_at or prior_dep.created_at
    if ref_time.tzinfo is None:
        ref_time = ref_time.replace(tzinfo=timezone.utc)
    return last_modified_at > ref_time


def _sops_is_configured(settings: Settings) -> bool:
    return bool(settings.sops_age_key_file is not None and settings.sops_age_recipients)


def _build_view_response(
    db: OrmSession,
    *,
    app_row: App,
    settings: Settings,
    agent_meta: dict[str, object],
    deleted_post_deploy: bool = False,
) -> AppSecretsViewResponse:
    required = _required_secret_names(app_row)
    configured = sorted(str(k) for k in (agent_meta.get("configured_keys") or []))
    required_set = set(required)
    configured_set = set(configured)
    missing_required = sorted(required_set - configured_set)
    extra_keys = sorted(configured_set - required_set)
    file_exists = bool(agent_meta.get("file_exists", False))
    last_modified_at = _parse_iso_utc(
        agent_meta.get("last_modified_at") if isinstance(agent_meta.get("last_modified_at"), str) else None
    )
    pending_redeploy = _compute_pending_redeploy(
        db,
        app_row=app_row,
        last_modified_at=last_modified_at,
        file_exists=file_exists,
        deleted_post_deploy=deleted_post_deploy,
    )
    return AppSecretsViewResponse(
        app_id=app_row.app_id,
        sops_configured=_sops_is_configured(settings),
        sops_available=bool(agent_meta.get("sops_available", False)),
        age_key_ready=bool(agent_meta.get("age_key_ready", False)),
        file_exists=file_exists,
        required_secrets=required,
        configured_keys=configured,
        missing_required=missing_required,
        extra_keys=extra_keys,
        last_modified_at=last_modified_at,
        pending_redeploy=pending_redeploy,
        secrets=[SecretKeyStatus(key=key, is_required=(key in required_set)) for key in configured],
    )


def get_app_secrets(
    db: OrmSession,
    *,
    agent_client: AgentClient,
    settings: Settings,
    app_id: str,
    actor_user: User,
    request_id: str | None,
) -> AppSecretsViewResponse:
    """Fetch metadata-only encrypted secret status via the execution agent."""
    app_row = _get_live_app(db, app_id)
    req_id = request_id or f"req_{uuid.uuid4().hex}"
    try:
        meta = agent_client.list_secret_keys(
            app_row.app_id,
            request_id=req_id,
            actor_id=actor_user.id,
        )
    except AgentClientError as exc:
        raise map_agent_error_to_hub_api_error(exc) from exc

    return _build_view_response(db, app_row=app_row, settings=settings, agent_meta=meta)


def upsert_app_secrets(
    db: OrmSession,
    *,
    agent_client: AgentClient,
    settings: Settings,
    app_id: str,
    payload: SecretUpsertRequest,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> AppSecretsViewResponse:
    """Validate and bulk merge-upsert write-only secrets via ``hub-agent``."""
    app_row = _get_live_app(db, app_id)
    try:
        validated = validate_secrets_map(payload.secrets, allow_empty=False)
    except ValueError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, str(exc)) from exc

    req_id = request_id or f"req_{uuid.uuid4().hex}"
    try:
        upsert_meta = agent_client.upsert_secrets(
            UpsertSecretsParams(app_id=app_row.app_id, secrets=validated),
            request_id=req_id,
            actor_id=actor_user.id,
        )
    except AgentClientError as exc:
        raise map_agent_error_to_hub_api_error(exc) from exc
    finally:
        validated.clear()

    sorted_keys = sorted(payload.secrets.keys())
    # Re-read status flags cleanly without decrypting.
    try:
        status_meta = agent_client.list_secret_keys(
            app_row.app_id,
            request_id=f"{req_id}_ls"[:64],
            actor_id=actor_user.id,
        )
    except AgentClientError:
        status_meta = {
            **upsert_meta,
            "sops_available": True,
            "age_key_ready": True,
        }

    view = _build_view_response(db, app_row=app_row, settings=settings, agent_meta=status_meta)
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.secret.upserted",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=req_id,
        source_ip=source_ip,
        details={
            "keys": sorted_keys,
            "count": len(sorted_keys),
            "reason": payload.reason,
            "pending_redeploy": view.pending_redeploy,
        },
    )
    db.commit()
    return view


def delete_app_secret(
    db: OrmSession,
    *,
    agent_client: AgentClient,
    app_id: str,
    key_name: str,
    reason: str | None,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Idempotently delete one secret key via ``hub-agent`` and audit only when deleted."""
    app_row = _get_live_app(db, app_id)
    try:
        valid_key = validate_secret_key_name(key_name)
    except ValueError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, str(exc)) from exc

    if reason is not None:
        if "\x00" in reason or not reason.strip() or len(reason.strip()) > 500:
            raise HubAPIError(
                ErrorCode.INVALID_REQUEST,
                "reason must be a non-empty string up to 500 characters.",
            )
        clean_reason = reason.strip()
    else:
        clean_reason = "Operator deleted encrypted secret key."

    req_id = request_id or f"req_{uuid.uuid4().hex}"
    try:
        del_meta = agent_client.delete_secret(
            DeleteSecretParams(app_id=app_row.app_id, key_name=valid_key),
            request_id=req_id,
            actor_id=actor_user.id,
        )
    except AgentClientError as exc:
        raise map_agent_error_to_hub_api_error(exc) from exc

    if del_meta.get("deleted"):
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="app.secret.deleted",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=req_id,
            source_ip=source_ip,
            details={
                "key": valid_key,
                "reason": clean_reason,
                "file_deleted": not bool(del_meta.get("file_exists", False)),
            },
        )
        db.commit()
