"""M1 read-only audit log query endpoint (`/api/v1/audit-logs`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_request_db,
    require_authenticated_admin,
)
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from hub.audit.service import list_audit_events
from hub.db.session import OrmSession
from hub.schemas.audit import AuditEventResponse
from hub.schemas.common import CursorPage, PaginationMeta

router = APIRouter(prefix="/audit-logs", tags=["audit"])


@router.get("", response_model=CursorPage[AuditEventResponse])
def list_audit_logs(
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
    action: str | None = Query(default=None, min_length=1, max_length=64),
    target_type: str | None = Query(default=None, min_length=1, max_length=32),
    target_id: str | None = Query(default=None, min_length=1, max_length=64),
    outcome: str | None = Query(default=None, min_length=1, max_length=16),
) -> CursorPage[AuditEventResponse]:
    """List append-only audit events ordered by ``(created_at, id)``."""
    items, next_cursor, has_more = list_audit_events(
        db,
        limit=limit,
        cursor=cursor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome,
    )
    return CursorPage[AuditEventResponse](
        items=[AuditEventResponse.from_audit_event(item) for item in items],
        pagination=PaginationMeta(
            limit=limit,
            next_cursor=next_cursor,
            has_more=has_more,
        ),
    )
