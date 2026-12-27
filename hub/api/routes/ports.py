"""M2 declared port listing and Tier 2 host port approval endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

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
from hub.deployments.service import (
    list_declared_ports,
    revoke_port_approval,
    upsert_port_approval,
)
from hub.schemas.deployments import (
    DeclaredPortView,
    PortApprovalRequest,
    PortApprovalResponse,
)

router = APIRouter(prefix="/apps/{app_id}/ports", tags=["ports"])


@router.get("", response_model=list[DeclaredPortView])
def get_app_ports(
    app_id: str,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> list[DeclaredPortView]:
    return list_declared_ports(db, app_id=app_id)


@router.put("/{port_name}/approval", response_model=PortApprovalResponse)
def put_port_approval(
    app_id: str,
    port_name: str,
    payload: PortApprovalRequest,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> PortApprovalResponse:
    approval = upsert_port_approval(
        db,
        app_id=app_id,
        port_name=port_name,
        payload=payload,
        settings=settings,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return PortApprovalResponse.model_validate(approval)


@router.delete("/{port_name}/approval", status_code=status.HTTP_204_NO_CONTENT)
def delete_port_approval(
    app_id: str,
    port_name: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> Response:
    revoke_port_approval(
        db,
        app_id=app_id,
        port_name=port_name,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
