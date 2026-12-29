"""Authenticated M5 backup, restore, schedule, and Tier-1 hook approval routes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status

from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    get_client_ip,
    get_request_db,
    require_authenticated_admin,
)
from hub.api.middleware import get_request_id
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from hub.backups.service import (
    BackupCoordinator,
    approve_app_backup_hook,
    get_app_backup_hooks,
    revoke_app_backup_hook,
)
from hub.db.session import OrmSession
from hub.schemas.backups import (
    AppBackupHooksResponse,
    BackupAsyncAcceptedResponse,
    BackupCheckRequest,
    BackupCreateRequest,
    BackupDispatchResponse,
    BackupHookApprovalResponse,
    BackupHookApproveRequest,
    BackupOffsiteCheckRequest,
    BackupOffsiteInitRequest,
    BackupOffsitePruneRequest,
    BackupOffsiteSyncRequest,
    BackupPruneRequest,
    BackupRepoStatusResponse,
    BackupResponse,
    BackupScheduleCreateRequest,
    BackupScheduleResponse,
    BackupScheduleUpdateRequest,
    RepoInitRequest,
    RepoInitResponse,
    RestoreJobResponse,
    RestoreRequest,
)
from hub.schemas.common import CursorPage, PaginationMeta

router = APIRouter(tags=["backups"])

_NO_STORE = {"Cache-Control": "no-store"}


def _get_coordinator(request: Request) -> BackupCoordinator:
    coord = getattr(request.app.state, "backup_coordinator", None)
    if coord is None:
        raise RuntimeError("BackupCoordinator is not initialized on application state.")
    return coord


# --- Static /backups/* paths MUST be registered BEFORE /backups/{backup_id} ---


@router.get("/backups/status", response_model=BackupRepoStatusResponse)
def get_backups_status(
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupRepoStatusResponse:
    """Return probed-plus-cached backup status (degraded 200 when agent unreachable)."""
    response.headers.update(_NO_STORE)
    return _get_coordinator(request).get_status(
        db,
        request_id=get_request_id(request),
        actor_id=auth.user.id,
    )


@router.post("/backups/repo/init", response_model=RepoInitResponse)
def init_backup_repo(
    payload: RepoInitRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> RepoInitResponse:
    """Initialize the local Restic repository idempotently."""
    response.headers.update(_NO_STORE)
    res = _get_coordinator(request).init_repo(
        db,
        confirm_init=payload.confirm_init,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return RepoInitResponse.model_validate(res)


@router.post(
    "/backups/check",
    response_model=BackupAsyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def check_backup_repo(
    payload: BackupCheckRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
) -> BackupAsyncAcceptedResponse:
    """Schedule an asynchronous ``restic check`` against the repository."""
    response.headers.update(_NO_STORE)
    req_id = get_request_id(request)
    _get_coordinator(request).dispatch_check_repo(
        read_data_subset=payload.read_data_subset,
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return BackupAsyncAcceptedResponse(operation="check", request_id=req_id)


@router.post(
    "/backups/prune",
    response_model=BackupAsyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def prune_backups(
    payload: BackupPruneRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupAsyncAcceptedResponse:
    """Schedule an asynchronous retention ``restic forget``/``prune`` run."""
    response.headers.update(_NO_STORE)
    req_id = get_request_id(request)
    _get_coordinator(request).dispatch_prune_backups(
        db,
        keep_last=payload.keep_last,
        keep_daily=payload.keep_daily,
        keep_weekly=payload.keep_weekly,
        keep_monthly=payload.keep_monthly,
        dry_run=payload.dry_run,
        confirm_prune=payload.confirm_prune,
        tags=payload.tags,
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return BackupAsyncAcceptedResponse(operation="prune", request_id=req_id)


@router.post("/backups/offsite/init", response_model=RepoInitResponse)
def init_offsite_backup_repo(
    payload: BackupOffsiteInitRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> RepoInitResponse:
    """Initialize the S3 offsite Restic repository (``--copy-chunker-params``)."""
    response.headers.update(_NO_STORE)
    res = _get_coordinator(request).init_offsite_repo(
        db,
        confirm_init=payload.confirm_init,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return RepoInitResponse.model_validate(res)


@router.post(
    "/backups/offsite/sync",
    response_model=BackupAsyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def sync_backups_offsite(
    payload: BackupOffsiteSyncRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupAsyncAcceptedResponse:
    """Schedule an asynchronous ``restic copy`` of succeeded local snapshots to S3."""
    response.headers.update(_NO_STORE)
    req_id = get_request_id(request)
    _get_coordinator(request).dispatch_offsite_sync(
        db,
        snapshot_ids=payload.snapshot_ids,
        reason=payload.reason,
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return BackupAsyncAcceptedResponse(operation="offsite_sync", request_id=req_id)


@router.post(
    "/backups/offsite/check",
    response_model=BackupAsyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def check_offsite_backup_repo(
    payload: BackupOffsiteCheckRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
) -> BackupAsyncAcceptedResponse:
    """Schedule an asynchronous ``restic check`` against the S3 offsite repository."""
    response.headers.update(_NO_STORE)
    req_id = get_request_id(request)
    _get_coordinator(request).dispatch_offsite_check(
        read_data_subset=payload.read_data_subset,
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
    )
    return BackupAsyncAcceptedResponse(operation="offsite_check", request_id=req_id)


@router.post(
    "/backups/offsite/prune",
    response_model=BackupAsyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def prune_offsite_backups(
    payload: BackupOffsitePruneRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupAsyncAcceptedResponse:
    """Schedule an asynchronous retention ``restic forget``/``prune`` on the S3 repository."""
    response.headers.update(_NO_STORE)
    req_id = get_request_id(request)
    _get_coordinator(request).dispatch_prune_backups(
        db,
        keep_last=payload.keep_last,
        keep_daily=payload.keep_daily,
        keep_weekly=payload.keep_weekly,
        keep_monthly=payload.keep_monthly,
        dry_run=payload.dry_run,
        confirm_prune=payload.confirm_prune,
        tags=payload.tags,
        actor_user=auth.user,
        request_id=req_id,
        source_ip=get_client_ip(request),
        repo_backend="s3",
    )
    return BackupAsyncAcceptedResponse(operation="offsite_prune", request_id=req_id)


@router.get("/backups/restores", response_model=CursorPage[RestoreJobResponse])
def list_restore_jobs(
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
    backup_id: str | None = Query(default=None),
    app_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
) -> CursorPage[RestoreJobResponse]:
    """List restore and drill verification jobs ordered by ``(created_at, id)``."""
    response.headers.update(_NO_STORE)
    items, next_cursor, has_more = _get_coordinator(request).list_restores(
        db,
        limit=limit,
        cursor=cursor,
        backup_id=backup_id,
        app_id=app_id,
        mode=mode,
        status=status_filter,
    )
    return CursorPage[RestoreJobResponse](
        items=[RestoreJobResponse.from_model(r) for r in items],
        pagination=PaginationMeta(limit=limit, next_cursor=next_cursor, has_more=has_more),
    )


@router.get("/backups/restores/{restore_job_id}", response_model=RestoreJobResponse)
def get_restore_job(
    restore_job_id: str,
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> RestoreJobResponse:
    """Return one restore job record."""
    response.headers.update(_NO_STORE)
    row = _get_coordinator(request).get_restore(db, restore_job_id)
    return RestoreJobResponse.from_model(row)


@router.get("/backups/schedules", response_model=CursorPage[BackupScheduleResponse])
def list_backup_schedules(
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
) -> CursorPage[BackupScheduleResponse]:
    """List UTC backup schedules."""
    response.headers.update(_NO_STORE)
    items, next_cursor, has_more = _get_coordinator(request).list_schedules(
        db,
        limit=limit,
        cursor=cursor,
    )
    return CursorPage[BackupScheduleResponse](
        items=[BackupScheduleResponse.from_model(r) for r in items],
        pagination=PaginationMeta(limit=limit, next_cursor=next_cursor, has_more=has_more),
    )


@router.post(
    "/backups/schedules",
    response_model=BackupScheduleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_backup_schedule(
    payload: BackupScheduleCreateRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupScheduleResponse:
    """Create a UTC backup schedule."""
    response.headers.update(_NO_STORE)
    row = _get_coordinator(request).create_schedule(
        db,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return BackupScheduleResponse.from_model(row)


@router.patch("/backups/schedules/{schedule_id}", response_model=BackupScheduleResponse)
def update_backup_schedule(
    schedule_id: str,
    payload: BackupScheduleUpdateRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupScheduleResponse:
    """Update a UTC backup schedule."""
    response.headers.update(_NO_STORE)
    row = _get_coordinator(request).update_schedule(
        db,
        schedule_id=schedule_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return BackupScheduleResponse.from_model(row)


@router.delete(
    "/backups/schedules/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_backup_schedule(
    schedule_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> Response:
    """Delete a backup schedule (historical backup rows remain intact)."""
    _get_coordinator(request).delete_schedule(
        db,
        schedule_id=schedule_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=dict(_NO_STORE))


# --- Collection & parameterized /backups/{backup_id} routes ---


@router.get("/backups", response_model=CursorPage[BackupResponse])
def list_backups(
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(default=None),
    layer: str | None = Query(default=None),
    app_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    trigger_type: str | None = Query(default=None),
    group_id: str | None = Query(default=None),
    repo_backend: Literal["local", "s3"] | None = Query(default=None),
) -> CursorPage[BackupResponse]:
    """List backup catalog records ordered by ``(created_at, id)``."""
    response.headers.update(_NO_STORE)
    items, next_cursor, has_more = _get_coordinator(request).list_backups(
        db,
        limit=limit,
        cursor=cursor,
        layer=layer,
        app_id=app_id,
        status=status_filter,
        trigger_type=trigger_type,
        group_id=group_id,
        repo_backend=repo_backend,
    )
    return CursorPage[BackupResponse](
        items=[BackupResponse.from_model(r) for r in items],
        pagination=PaginationMeta(limit=limit, next_cursor=next_cursor, has_more=has_more),
    )


@router.post(
    "/backups",
    response_model=BackupDispatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_backup(
    payload: BackupCreateRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupDispatchResponse:
    """Dispatch a manual Layer 1, Layer 2, or full backup batch."""
    response.headers.update(_NO_STORE)
    group_id, rows = _get_coordinator(request).dispatch_manual_backup(
        db,
        layer=payload.layer,
        app_id=payload.app_id,
        reason=payload.reason,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return BackupDispatchResponse(
        group_id=group_id,
        backups=[BackupResponse.from_model(r) for r in rows],
    )


@router.get("/backups/{backup_id}", response_model=BackupResponse)
def get_backup(
    backup_id: str,
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupResponse:
    """Return a single backup record."""
    response.headers.update(_NO_STORE)
    row = _get_coordinator(request).get_backup(db, backup_id)
    return BackupResponse.from_model(row)


@router.post(
    "/backups/{backup_id}/restore",
    response_model=RestoreJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def restore_backup(
    backup_id: str,
    payload: RestoreRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> RestoreJobResponse:
    """Dispatch a Layer 1 drill/stage or Layer 2 drill/live restore job."""
    response.headers.update(_NO_STORE)
    row = _get_coordinator(request).dispatch_restore(
        db,
        backup_id=backup_id,
        payload=payload,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return RestoreJobResponse.from_model(row)


# --- Per-app Tier-1 pre_backup_hook approval endpoints ---


@router.get("/apps/{app_id}/backup-hooks", response_model=AppBackupHooksResponse)
def get_backup_hooks(
    app_id: str,
    request: Request,
    response: Response,
    _auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> AppBackupHooksResponse:
    """Inspect declared backup volumes, Tier-1 hook spec, approval, and drift."""
    response.headers.update(_NO_STORE)
    return get_app_backup_hooks(db, app_id=app_id, settings=get_app_settings(request))


@router.post(
    "/apps/{app_id}/backup-hooks/approve",
    response_model=BackupHookApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def approve_backup_hook(
    app_id: str,
    payload: BackupHookApproveRequest,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> BackupHookApprovalResponse:
    """Approve an application's current manifest ``pre_backup_hook`` matching ``expected_sha256``."""
    response.headers.update(_NO_STORE)
    row = approve_app_backup_hook(
        db,
        app_id=app_id,
        expected_sha256=payload.expected_sha256,
        reason=payload.reason,
        actor_user=auth.user,
        settings=get_app_settings(request),
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return BackupHookApprovalResponse.from_model(row)


@router.delete(
    "/apps/{app_id}/backup-hooks/{approval_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_backup_hook(
    app_id: str,
    approval_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
) -> Response:
    """Revoke an active hook approval (marks revoked_at; never deletes row)."""
    revoke_app_backup_hook(
        db,
        app_id=app_id,
        approval_id=approval_id,
        actor_user=auth.user,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=dict(_NO_STORE))
