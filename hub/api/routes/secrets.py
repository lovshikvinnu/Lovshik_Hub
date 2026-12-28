"""Write-only M3 encrypted secrets endpoints (delegated strictly to hub-agent)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from hub.agent.client import AgentClient
from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    get_client_ip,
    get_request_db,
    require_authenticated_admin,
)
from hub.api.middleware import get_request_id
from hub.config.settings import Settings
from hub.db.session import OrmSession
from hub.schemas.secrets import AppSecretsViewResponse, SecretUpsertRequest
from hub.secrets.service import (
    delete_app_secret,
    get_app_secrets,
    upsert_app_secrets,
)

router = APIRouter(prefix="/apps/{app_id}/secrets", tags=["secrets"])


def _resolve_agent_client(request: Request, settings: Settings) -> AgentClient:
    override = getattr(request.app.state, "agent_client", None)
    if override is not None:
        return override
    return AgentClient.from_settings(settings)


@router.get("", response_model=AppSecretsViewResponse)
def read_app_secrets(
    app_id: str,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AppSecretsViewResponse:
    """Return metadata-only encrypted secret status (never decrypts or returns values)."""
    response.headers["Cache-Control"] = "no-store"
    return get_app_secrets(
        db,
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
    )


@router.put("", response_model=AppSecretsViewResponse)
def put_app_secrets(
    app_id: str,
    payload: SecretUpsertRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AppSecretsViewResponse:
    """Bulk merge-upsert write-only secrets via ``hub-agent`` and return metadata only."""
    response.headers["Cache-Control"] = "no-store"
    return upsert_app_secrets(
        db,
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )


@router.delete("/{key_name}", status_code=status.HTTP_204_NO_CONTENT)
def remove_app_secret(
    app_id: str,
    key_name: str,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    reason: str | None = Query(default=None, min_length=1, max_length=500),
) -> None:
    """Idempotently delete a single secret key via ``hub-agent``."""
    response.headers["Cache-Control"] = "no-store"
    delete_app_secret(
        db,
        agent_client=_resolve_agent_client(request, settings),
        app_id=app_id,
        key_name=key_name,
        reason=reason,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
