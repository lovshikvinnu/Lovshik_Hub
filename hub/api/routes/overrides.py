"""M3 Tier-2 operator configuration overrides endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    get_client_ip,
    get_request_db,
    require_authenticated_admin,
)
from hub.api.middleware import get_request_id
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from hub.config.settings import Settings
from hub.db.session import OrmSession
from hub.overrides.service import (
    get_app_overrides,
    list_override_history,
    put_app_overrides,
    reset_app_overrides,
)
from hub.schemas.common import CursorPage, PaginationMeta
from hub.schemas.overrides import (
    AppOverridesViewResponse,
    AppOverrideVersionResponse,
    OverridePutRequest,
)

router = APIRouter(prefix="/apps/{app_id}/overrides", tags=["overrides"])


@router.get("", response_model=AppOverridesViewResponse)
def read_app_overrides(
    app_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AppOverridesViewResponse:
    """Return active overrides, Tier-1 ceilings, effective config, and field diff."""
    return get_app_overrides(db, app_id=app_id, settings=settings)


@router.put("", response_model=AppOverridesViewResponse)
def replace_app_overrides(
    app_id: str,
    payload: OverridePutRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AppOverridesViewResponse:
    """Validate and append a new active Tier-2 operator override version."""
    return put_app_overrides(
        db,
        app_id=app_id,
        payload=payload,
        settings=settings,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def delete_app_overrides(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    reason: str | None = Query(default=None, min_length=1, max_length=500),
) -> None:
    """Idempotently clear active overrides back to manifest defaults."""
    reset_app_overrides(
        db,
        app_id=app_id,
        reason=reason,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )


@router.get("/history", response_model=CursorPage[AppOverrideVersionResponse])
def read_override_history(
    app_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
) -> CursorPage[AppOverrideVersionResponse]:
    """Return cursor-paginated immutable override version history."""
    items, next_cursor, has_more = list_override_history(
        db,
        app_id=app_id,
        limit=limit,
        cursor=cursor,
    )
    return CursorPage[AppOverrideVersionResponse](
        items=[AppOverrideVersionResponse.from_model(item) for item in items],
        pagination=PaginationMeta(
            limit=limit,
            next_cursor=next_cursor,
            has_more=has_more,
        ),
    )
