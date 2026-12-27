"""M2 authoritative ingress routes management endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from hub.agent.client import AgentClient
from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    get_client_ip,
    get_request_db,
    require_authenticated_admin,
    resolve_session_factory,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.middleware import get_request_id
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from hub.config.settings import Settings
from hub.db.session import OrmSession
from hub.ingress.service import list_routes, sync_all_routes, update_app_route
from hub.schemas.common import CursorPage, PaginationMeta
from hub.schemas.routes import RouteResponse, RoutesSyncResponse, RouteUpdateRequest

router = APIRouter(tags=["routes"])


def _resolve_agent_client(request: Request, settings: Settings) -> AgentClient:
    override = getattr(request.app.state, "agent_client", None)
    if override is not None:
        return override
    return AgentClient.from_settings(settings)


def _require_session_factory(request: Request) -> Any:
    factory = resolve_session_factory(request)
    if factory is None:
        raise HubAPIError(ErrorCode.INTERNAL_ERROR, "Database session factory is unavailable.")
    return factory


@router.get("/routes", response_model=CursorPage[RouteResponse])
def get_routes(
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
    enabled: bool | None = Query(default=None),
    sync_status: str | None = Query(default=None, min_length=1, max_length=16),
) -> CursorPage[RouteResponse]:
    items, next_cursor, has_more = list_routes(
        db,
        limit=limit,
        cursor=cursor,
        enabled=enabled,
        sync_status=sync_status,
    )
    return CursorPage[RouteResponse](
        items=[RouteResponse.model_validate(item) for item in items],
        pagination=PaginationMeta(
            limit=limit,
            next_cursor=next_cursor,
            has_more=has_more,
        ),
    )


@router.put("/apps/{app_id}/route", response_model=RouteResponse)
def put_app_route(
    app_id: str,
    payload: RouteUpdateRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RouteResponse:
    route_row = update_app_route(
        db,
        session_factory=_require_session_factory(request),
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return RouteResponse.model_validate(route_row)


@router.post("/routes/sync", response_model=RoutesSyncResponse)
def post_routes_sync(
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RoutesSyncResponse:
    result = sync_all_routes(
        db,
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return RoutesSyncResponse.model_validate(result)
