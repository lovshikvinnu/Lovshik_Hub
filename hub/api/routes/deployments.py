"""M2 lifecycle, deployment history, and live runtime inspection endpoints."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status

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
from hub.deployments.service import (
    dispatch_deployment,
    dispatch_purge,
    dispatch_stop,
    get_deployment_detail,
    inspect_app_runtime,
    list_app_deployments,
)
from hub.schemas.common import CursorPage, PaginationMeta
from hub.schemas.deployments import (
    DeployRequest,
    DeploymentDetailResponse,
    DeploymentSummaryResponse,
    LifecycleAcceptedResponse,
    PurgeRequest,
    RollbackRequest,
)

router = APIRouter(tags=["deployments"])


def _resolve_agent_client(request: Request, settings: Settings) -> AgentClient:
    override = getattr(request.app.state, "agent_client", None)
    if override is not None:
        return override
    return AgentClient.from_settings(settings)


def _resolve_executor(request: Request) -> ThreadPoolExecutor:
    executor = getattr(request.app.state, "lifecycle_executor", None)
    if executor is None:
        raise HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Lifecycle executor is not initialized.")
    return executor


def _require_session_factory(request: Request) -> Any:
    factory = resolve_session_factory(request)
    if factory is None:
        raise HubAPIError(ErrorCode.INTERNAL_ERROR, "Database session factory is unavailable.")
    return factory


@router.post(
    "/apps/{app_id}/deploy",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def deploy_app(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: DeployRequest | None = None,
) -> LifecycleAcceptedResponse:
    req_id = get_request_id(request)
    dep = dispatch_deployment(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        action="deploy",
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
        source_ref_override=payload.source_ref if payload is not None else None,
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="deploy",
        status=dep.status,
        request_id=req_id or dep.id,
        deployment_id=dep.id,
    )


@router.post(
    "/apps/{app_id}/start",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def start_app(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LifecycleAcceptedResponse:
    req_id = get_request_id(request)
    dep = dispatch_deployment(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        action="start",
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="start",
        status=dep.status,
        request_id=req_id or dep.id,
        deployment_id=dep.id,
    )


@router.post(
    "/apps/{app_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def stop_app(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LifecycleAcceptedResponse:
    req_id = dispatch_stop(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        app_id=app_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="stop",
        status="queued",
        request_id=req_id,
    )


@router.post(
    "/apps/{app_id}/restart",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def restart_app(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LifecycleAcceptedResponse:
    req_id = get_request_id(request)
    dep = dispatch_deployment(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        action="restart",
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="restart",
        status=dep.status,
        request_id=req_id or dep.id,
        deployment_id=dep.id,
    )


@router.post(
    "/apps/{app_id}/rollback",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def rollback_app(
    app_id: str,
    payload: RollbackRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LifecycleAcceptedResponse:
    req_id = get_request_id(request)
    dep = dispatch_deployment(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        settings=settings,
        app_id=app_id,
        action="rollback",
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
        target_deployment_id=payload.target_deployment_id,
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="rollback",
        status=dep.status,
        request_id=req_id or dep.id,
        deployment_id=dep.id,
    )


@router.post(
    "/apps/{app_id}/purge",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=LifecycleAcceptedResponse,
)
def purge_app(
    app_id: str,
    payload: PurgeRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LifecycleAcceptedResponse:
    req_id = dispatch_purge(
        db,
        session_factory=_require_session_factory(request),
        executor=_resolve_executor(request),
        agent_client=_resolve_agent_client(request, settings),
        app_id=app_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return LifecycleAcceptedResponse(
        app_id=app_id,
        operation="purge",
        status="queued",
        request_id=req_id,
    )


@router.get(
    "/apps/{app_id}/deployments",
    response_model=CursorPage[DeploymentSummaryResponse],
)
def get_app_deployments(
    app_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
) -> CursorPage[DeploymentSummaryResponse]:
    items, next_cursor, has_more = list_app_deployments(
        db,
        app_id=app_id,
        limit=limit,
        cursor=cursor,
    )
    return CursorPage[DeploymentSummaryResponse](
        items=[DeploymentSummaryResponse.model_validate(item) for item in items],
        pagination=PaginationMeta(
            limit=limit,
            next_cursor=next_cursor,
            has_more=has_more,
        ),
    )


@router.get(
    "/deployments/{deployment_id}",
    response_model=DeploymentDetailResponse,
)
def get_one_deployment(
    deployment_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> DeploymentDetailResponse:
    dep = get_deployment_detail(db, deployment_id=deployment_id)
    return DeploymentDetailResponse.from_deployment(dep)


@router.get("/apps/{app_id}/runtime")
def get_app_runtime(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> dict[str, Any]:
    return inspect_app_runtime(
        db,
        agent_client=_resolve_agent_client(request, settings),
        app_id=app_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
    )
