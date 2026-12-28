"""Authenticated observability routes: logs, SSE log stream, system status, and app metrics."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timezone
import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from hub.agent.client import (
    AgentClient,
    AgentClientError,
    AgentTimeoutError,
    AgentUnavailableError,
)
from hub.agent.protocol import (
    AgentErrorCode,
    GetTelemetryParams,
    ProtocolError,
    ReadLogsParams,
    StreamLogsParams,
)
from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    require_authenticated_admin,
    resolve_session_factory,
)
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.middleware import get_request_id
from hub.config.settings import Settings
from hub.db.models.app import App
from hub.db.session import yield_db_session
from hub.schemas.observability import (
    AppLogsResponse,
    AppMetricsResponse,
    AppTelemetrySummaryResponse,
    BackupStatusSummaryResponse,
    CaddyStatusResponse,
    ContainerMetricResponse,
    ContainersSummaryResponse,
    DockerStatusResponse,
    LogEntryResponse,
    MemoryBudgetResponse,
    SystemStatusResponse,
    TelemetryWarningResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["observability"])

_NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_SSE_HEADERS = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-store, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _resolve_agent_client(request: Request, settings: Settings) -> Any:
    override = getattr(request.app.state, "agent_client", None)
    if override is not None:
        return override
    return AgentClient.from_settings(settings)


def _assert_app_exists_sync(request: Request, app_id: str) -> None:
    """Verify app exists and is live inside a worker thread, closing OrmSession immediately."""
    factory = resolve_session_factory(request)
    if factory is None:
        from hub.db.session import get_db

        db_gen = get_db()
    else:
        db_gen = yield_db_session(factory)

    db = next(db_gen)
    try:
        app_row = db.scalars(
            select(App).where(
                App.app_id == app_id,
                App.unregistered_at.is_(None),
                App.purged_at.is_(None),
            )
        ).first()
        if app_row is None:
            raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested application was not found.")
    finally:
        db_gen.close()


def _translate_agent_error(exc: Exception) -> HubAPIError:
    if isinstance(exc, AgentClientError):
        if exc.code is AgentErrorCode.LOCK_HELD:
            retry_after = exc.details.get("retry_after_s", 5)
            return HubAPIError(
                ErrorCode.AGENT_UNAVAILABLE,
                exc.detail,
                headers={"Retry-After": str(retry_after)},
            )
        if exc.code in (
            AgentErrorCode.SOPS_UNAVAILABLE,
            AgentErrorCode.DOCKER_UNAVAILABLE,
            AgentErrorCode.CADDY_UNREACHABLE,
        ) or isinstance(exc, AgentUnavailableError):
            return HubAPIError(ErrorCode.AGENT_UNAVAILABLE, exc.detail)
        if exc.code is AgentErrorCode.INVALID_REQUEST:
            return HubAPIError(ErrorCode.INVALID_REQUEST, exc.detail)
        return HubAPIError(ErrorCode.INTERNAL_ERROR, "Execution agent request failed.")
    if isinstance(exc, AgentTimeoutError):
        return HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Execution agent request timed out.")
    return HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Execution agent is unavailable.")


def _sanitize_last_event_id_header(raw_header: str | None) -> str | None:
    if raw_header is None:
        return None
    cleaned = raw_header.strip()
    if not cleaned:
        return None
    if len(cleaned) > 160 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        logger.warning("Ignoring malformed Last-Event-ID request header.")
        return None
    return cleaned


def _format_sse_event(
    event_type: str,
    data: dict[str, Any],
    *,
    event_id: str | None = None,
) -> bytes:
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    lines = [f"event: {event_type}"]
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"data: {payload}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


@router.get("/apps/{app_id}/logs", response_model=AppLogsResponse)
async def get_app_logs(
    app_id: str,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    service: str | None = None,
    tail: int = 200,
    since: str | None = None,
    stream: str = "all",
) -> AppLogsResponse:
    """Return bounded, redacted historical logs for a managed application."""
    response.headers.update(_NO_STORE_HEADERS)
    try:
        params = ReadLogsParams(
            app_id=app_id,
            service=service,
            tail=tail,
            since=since,
            stream=stream,  # type: ignore[arg-type]
        )
    except ValidationError as exc:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid log query parameter.") from exc

    await run_in_threadpool(_assert_app_exists_sync, request, app_id)
    settings = get_app_settings(request)
    agent_client = _resolve_agent_client(request, settings)
    req_id = get_request_id(request) or "logs_read"
    try:
        result = await run_in_threadpool(
            lambda: agent_client.read_logs(
                params,
                request_id=req_id,
                actor_id=auth.user.id,
            )
        )
    except (AgentClientError, AgentTimeoutError) as exc:
        raise _translate_agent_error(exc) from exc

    raw_entries = result.get("entries") or []
    entries = [
        LogEntryResponse(
            id=str(item.get("event_id", "")),
            timestamp=str(item.get("timestamp", "")),
            service=str(item.get("service", "")),
            container_id=str(item.get("container_id", "")),
            stream=item.get("stream", "stdout"),
            message=str(item.get("message", "")),
            truncated=bool(item.get("truncated", False)),
        )
        for item in raw_entries
    ]
    return AppLogsResponse(
        app_id=str(result.get("app_id", app_id)),
        service=result.get("service"),
        services=list(result.get("services") or []),
        since=result.get("since"),
        tail=int(result.get("tail", tail)),
        truncated=bool(result.get("truncated", False)),
        last_event_id=result.get("last_event_id"),
        entries=entries,
    )


@router.get("/apps/{app_id}/logs/stream")
async def stream_app_logs(
    app_id: str,
    request: Request,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    service: str | None = None,
    tail: int = 50,
    since: str | None = None,
    stream: str = "all",
) -> StreamingResponse:
    """Stream redacted live container logs over SSE with zero pinned DB sessions."""
    last_event_id = _sanitize_last_event_id_header(request.headers.get("last-event-id"))
    try:
        params = StreamLogsParams(
            app_id=app_id,
            service=service,
            tail=tail,
            since=since,
            last_event_id=last_event_id,
            stream=stream,  # type: ignore[arg-type]
        )
    except ValidationError as exc:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid log stream query parameter.") from exc

    # Verify app existence on a worker thread; OrmSession is closed before stream opens.
    await run_in_threadpool(_assert_app_exists_sync, request, app_id)

    settings = get_app_settings(request)
    agent_client = _resolve_agent_client(request, settings)
    req_id = get_request_id(request) or "logs_stream"
    try:
        log_stream = await agent_client.open_log_stream(
            params,
            request_id=req_id,
            actor_id=auth.user.id,
        )
    except (AgentClientError, AgentTimeoutError) as exc:
        raise _translate_agent_error(exc) from exc

    async def _sse_generator() -> AsyncIterator[bytes]:
        tracked_last_id: str | None = last_event_id
        try:
            yield b"retry: 3000\n\n"
            async for frame in log_stream.iter_frames():
                if frame.event_id is not None:
                    tracked_last_id = frame.event_id
                data = dict(frame.data)
                if frame.type == "end" and "last_event_id" not in data and tracked_last_id is not None:
                    data["last_event_id"] = tracked_last_id
                yield _format_sse_event(frame.type, data, event_id=frame.event_id)
                if frame.type == "end":
                    return
        except asyncio.CancelledError:
            raise
        except (ProtocolError, OSError, AgentClientError, TimeoutError):
            yield _format_sse_event(
                "error",
                {
                    "code": "AGENT_UNAVAILABLE",
                    "message": "Log stream interrupted.",
                    "retryable": True,
                },
            )
        finally:
            await log_stream.aclose()

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def _load_backup_summary_sync(request: Request, settings: Settings) -> BackupStatusSummaryResponse:
    """Read cached backup summary from SQLite strictly inside a worker thread."""
    from hub.backups.service import get_cached_backup_summary

    factory = resolve_session_factory(request)
    if factory is None:
        from hub.db.session import get_db

        db_gen = get_db()
    else:
        db_gen = yield_db_session(factory)
    db = next(db_gen)
    try:
        return get_cached_backup_summary(db, settings)
    finally:
        db_gen.close()


@router.get("/system/status", response_model=SystemStatusResponse)
async def get_system_status(
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
) -> SystemStatusResponse:
    """Return host, Docker, Caddy, memory-budget, and app status (degraded 200 if agent down)."""
    response.headers.update(_NO_STORE_HEADERS)
    settings = get_app_settings(request)
    agent_client = _resolve_agent_client(request, settings)
    req_id = get_request_id(request) or "sys_status"
    backup_summary = await run_in_threadpool(_load_backup_summary_sync, request, settings)
    try:
        raw = await run_in_threadpool(
            lambda: agent_client.get_telemetry(
                GetTelemetryParams(include_apps=True),
                request_id=req_id,
                actor_id=auth.user.id,
            )
        )
    except (AgentClientError, AgentTimeoutError):
        return SystemStatusResponse(
            status="degraded",
            agent_reachable=False,
            collected_at=datetime.now(timezone.utc).isoformat(),
            host=None,
            docker=DockerStatusResponse(reachable=False),
            caddy=CaddyStatusResponse(reachable=False),
            containers_summary=ContainersSummaryResponse(
                total=0,
                running=0,
                stopped=0,
                unhealthy=0,
                restarting=0,
            ),
            memory_budget=MemoryBudgetResponse(
                mode=settings.memory_budget_mode,
                reserve_mb=settings.host_memory_reserve_mb,
                total_mb=0,
                allocatable_mb=0,
                allocated_limits_mb=0,
                available_mb=0,
            ),
            apps=[],
            warnings=[
                TelemetryWarningResponse(
                    code="AGENT_UNAVAILABLE",
                    severity="critical",
                    target="agent",
                    message="Execution agent is currently unreachable.",
                )
            ],
            backups=backup_summary,
        )

    docker_raw = raw.get("docker") or {}
    warnings_raw = raw.get("warnings") or []
    is_degraded = (not bool(docker_raw.get("reachable"))) or any(
        w.get("severity") == "critical" for w in warnings_raw
    )
    return SystemStatusResponse(
        status="degraded" if is_degraded else "healthy",
        agent_reachable=True,
        collected_at=str(raw.get("collected_at") or datetime.now(timezone.utc).isoformat()),
        host=raw.get("host"),
        docker=DockerStatusResponse.model_validate(docker_raw),
        caddy=CaddyStatusResponse.model_validate(raw.get("caddy") or {"reachable": False}),
        containers_summary=ContainersSummaryResponse.model_validate(
            raw.get("containers_summary")
            or {"total": 0, "running": 0, "stopped": 0, "unhealthy": 0, "restarting": 0}
        ),
        memory_budget=MemoryBudgetResponse.model_validate(
            raw.get("memory_budget")
            or {
                "mode": settings.memory_budget_mode,
                "reserve_mb": settings.host_memory_reserve_mb,
                "total_mb": 0,
                "allocatable_mb": 0,
                "allocated_limits_mb": 0,
                "available_mb": 0,
            }
        ),
        apps=[AppTelemetrySummaryResponse.model_validate(a) for a in (raw.get("apps") or [])],
        warnings=[TelemetryWarningResponse.model_validate(w) for w in warnings_raw],
        backups=backup_summary,
    )


@router.get("/apps/{app_id}/metrics", response_model=AppMetricsResponse)
async def get_app_metrics(
    app_id: str,
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
) -> AppMetricsResponse:
    """Return live container metrics for one app (strict 503 if agent or Docker down)."""
    response.headers.update(_NO_STORE_HEADERS)
    await run_in_threadpool(_assert_app_exists_sync, request, app_id)

    settings = get_app_settings(request)
    agent_client = _resolve_agent_client(request, settings)
    req_id = get_request_id(request) or "app_metrics"
    try:
        raw = await run_in_threadpool(
            lambda: agent_client.get_telemetry(
                GetTelemetryParams(include_apps=True, app_id=app_id),
                request_id=req_id,
                actor_id=auth.user.id,
            )
        )
    except (AgentClientError, AgentTimeoutError) as exc:
        raise _translate_agent_error(exc) from exc

    docker_raw = raw.get("docker") or {}
    if not bool(docker_raw.get("reachable")):
        raise HubAPIError(ErrorCode.AGENT_UNAVAILABLE, "Docker daemon is unavailable.")

    matching_app = next(
        (a for a in (raw.get("apps") or []) if a.get("app_id") == app_id),
        None,
    )
    containers = [
        ContainerMetricResponse.model_validate(c)
        for c in ((matching_app or {}).get("containers") or [])
    ]
    warnings = [
        TelemetryWarningResponse.model_validate(w)
        for w in (raw.get("warnings") or [])
        if w.get("target") == app_id or str(w.get("target") or "").startswith(f"{app_id}/")
    ]
    return AppMetricsResponse(
        app_id=app_id,
        collected_at=str(raw.get("collected_at") or datetime.now(timezone.utc).isoformat()),
        containers=containers,
        warnings=warnings,
    )
