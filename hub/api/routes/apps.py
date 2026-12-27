"""M1 Application registration and registry endpoints (`/api/v1/apps`)."""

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
    resolve_session_factory,
)
from hub.api.middleware import get_request_id
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from hub.apps.service import (
    get_active_app,
    list_active_apps,
    register_app,
    unregister_app,
    update_app_metadata,
)
from hub.config.settings import Settings
from hub.db.session import OrmSession
from hub.schemas.apps import (
    AppDetailResponse,
    AppRegisterRequest,
    AppSummaryResponse,
    AppUpdateRequest,
)
from hub.schemas.common import CursorPage, PaginationMeta

router = APIRouter(prefix="/apps", tags=["apps"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AppDetailResponse,
)
def create_app_registration(
    payload: AppRegisterRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AppDetailResponse:
    """Validate and register an application statically without deploying or routing."""
    app_row = register_app(
        db,
        manifest_yaml=payload.manifest_yaml,
        compose_yaml=payload.compose_yaml,
        settings=settings,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
        audit_session_factory=resolve_session_factory(request),
    )
    return AppDetailResponse.model_validate(app_row)


@router.get("", response_model=CursorPage[AppSummaryResponse])
def list_apps(
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
) -> CursorPage[AppSummaryResponse]:
    """List active registered applications ordered by ``(created_at, id)``."""
    items, next_cursor, has_more = list_active_apps(db, limit=limit, cursor=cursor)
    return CursorPage[AppSummaryResponse](
        items=[AppSummaryResponse.model_validate(item) for item in items],
        pagination=PaginationMeta(
            limit=limit,
            next_cursor=next_cursor,
            has_more=has_more,
        ),
    )


@router.get("/{app_id}", response_model=AppDetailResponse)
def get_app_detail(
    app_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> AppDetailResponse:
    """Retrieve metadata and configuration state for one active registered application."""
    app_row = get_active_app(db, app_id=app_id)
    return AppDetailResponse.model_validate(app_row)


@router.patch("/{app_id}", response_model=AppDetailResponse)
def patch_app_metadata(
    app_id: str,
    payload: AppUpdateRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> AppDetailResponse:
    """Update M1-permitted application metadata (`name` and/or `description`)."""
    app_row = update_app_metadata(
        db,
        app_id=app_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
        audit_session_factory=resolve_session_factory(request),
    )
    return AppDetailResponse.model_validate(app_row)


@router.delete("/{app_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_app_registration(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> Response:
    """Non-destructively unregister an application without purging data or volumes."""
    agent_client = getattr(request.app.state, "agent_client", None) or AgentClient.from_settings(
        settings
    )
    unregister_app(
        db,
        app_id=app_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
        audit_session_factory=resolve_session_factory(request),
        agent_client=agent_client,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
