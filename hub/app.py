"""FastAPI application factory for Lovshik Hub."""

from __future__ import annotations

from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import stat
from urllib.parse import unquote

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import sessionmaker

from hub import __version__
from hub.agent.client import AgentClient
from hub.api.auth_middleware import ApiV1AuthMiddleware
from hub.api.dependencies import require_authenticated_admin
from hub.api.errors import register_exception_handlers
from hub.api.middleware import RequestIDMiddleware
from hub.api.routes import (
    apps_router,
    audit_router,
    backups_router,
    deployments_router,
    health_router,
    observability_router,
    overrides_router,
    ports_router,
    protected_auth_router,
    public_auth_router,
    routes_router,
    secrets_router,
)
from hub.backups.scheduler import BackupScheduler
from hub.backups.service import (
    BackupCoordinator,
    cleanup_stale_staging_dirs,
    reconcile_interrupted_jobs,
)
from hub.config.settings import Settings, get_settings
from hub.db.engine import create_db_engine, ensure_wal_mode
from hub.db.session import OrmSession, create_session_factory
from hub.deployments.service import reconcile_stale_deployments

logger = logging.getLogger(__name__)

_UI_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'"
    ),
}


def _mount_static_ui(app: FastAPI, settings: Settings) -> None:
    """Optionally register safe static asset + SPA fallback routes when ``serve_ui=True``."""
    dist_dir = settings.ui_dist_dir.resolve(strict=False)
    index_file = dist_dir / "index.html"
    if not os.path.lexists(index_file) or not stat.S_ISREG(os.lstat(index_file).st_mode):
        logger.warning(
            "HUB_SERVE_UI is enabled but UI bundle index.html was not found at %s; API-only mode active.",
            index_file,
        )
        return

    resolved_dist = Path(os.path.realpath(str(dist_dir)))

    def _ui_not_found() -> Response:
        return Response(status_code=404, headers=dict(_UI_SECURITY_HEADERS))

    def _has_unsafe_segment(rel_path: str) -> bool:
        if "\x00" in rel_path or "\\" in rel_path:
            return True
        for segment in rel_path.split("/"):
            if segment == ".." or segment.startswith("."):
                return True
        return False

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_spa_or_asset(full_path: str, request: Request) -> Response:
        raw_path_bytes = request.scope.get("raw_path") or b""
        raw_path_str = raw_path_bytes.decode("latin-1", errors="ignore")
        decoded_raw = unquote(raw_path_str)
        decoded_rel = unquote(full_path)

        if (
            full_path == "api"
            or full_path.startswith("api/")
            or decoded_rel == "api"
            or decoded_rel.startswith("api/")
        ):
            return _ui_not_found()

        if _has_unsafe_segment(full_path) or _has_unsafe_segment(decoded_rel) or _has_unsafe_segment(decoded_raw.lstrip("/")):
            return _ui_not_found()

        rel = decoded_rel.lstrip("/")
        if rel:
            candidate = dist_dir / rel
            try:
                # Reject symlinks along any path segment inside dist_dir before serving.
                cur = dist_dir
                for part in Path(rel).parts:
                    cur = cur / part
                    if not os.path.lexists(cur):
                        cur = Path("")
                        break
                    st = os.lstat(cur)
                    if stat.S_ISLNK(st.st_mode):
                        return _ui_not_found()
                if cur != Path(""):
                    resolved_cand = Path(os.path.realpath(str(candidate)))
                    if (
                        resolved_cand.is_relative_to(resolved_dist)
                        and stat.S_ISREG(os.lstat(resolved_cand).st_mode)
                    ):
                        headers = dict(_UI_SECURITY_HEADERS)
                        if rel == "index.html":
                            headers["Cache-Control"] = "no-store"
                        elif rel.startswith("assets/"):
                            headers["Cache-Control"] = "public, max-age=31536000, immutable"
                        else:
                            headers["Cache-Control"] = "no-cache"
                        return FileResponse(resolved_cand, headers=headers)
            except OSError:
                return _ui_not_found()

            last_segment = rel.rsplit("/", 1)[-1]
            if rel.startswith("assets/") or ("." in last_segment and not last_segment.startswith(".")):
                return _ui_not_found()

        headers = dict(_UI_SECURITY_HEADERS)
        headers["Cache-Control"] = "no-store"
        return FileResponse(index_file, headers=headers)


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: sessionmaker[OrmSession] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI control-plane application."""
    active_settings = get_settings() if settings is None else settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned_engine = None
        if getattr(app.state, "session_factory", None) is None:
            owned_engine = create_db_engine(active_settings.database_url)
            ensure_wal_mode(owned_engine)
            app.state.session_factory = create_session_factory(owned_engine)

        executor = ThreadPoolExecutor(
            max_workers=active_settings.lifecycle_max_workers,
            thread_name_prefix="hub-lifecycle",
        )
        app.state.lifecycle_executor = executor

        agent_client = getattr(app.state, "agent_client", None) or AgentClient.from_settings(
            active_settings
        )
        reconcile_stale_deployments(app.state.session_factory, agent_client)

        try:
            cleanup_stale_staging_dirs(active_settings.backup_staging_dir)
        except OSError:
            logger.warning("Startup backup staging cleanup failed.")
        try:
            reconcile_interrupted_jobs(app.state.session_factory)
        except Exception:
            logger.warning("Startup backup/restore reconciliation failed.")

        backup_coordinator = BackupCoordinator(
            session_factory=app.state.session_factory,
            settings=active_settings,
            agent_client_provider=lambda: getattr(app.state, "agent_client", None),
        )
        app.state.backup_coordinator = backup_coordinator

        backup_scheduler: BackupScheduler | None = None
        if active_settings.backup_scheduler_enabled:
            backup_scheduler = BackupScheduler(
                session_factory=app.state.session_factory,
                coordinator=backup_coordinator,
                settings=active_settings,
            )
            backup_scheduler.start()
        app.state.backup_scheduler = backup_scheduler

        try:
            yield
        finally:
            if backup_scheduler is not None:
                backup_scheduler.stop(timeout=5.0)
            app.state.backup_scheduler = None
            backup_coordinator.shutdown(wait=True)
            app.state.backup_coordinator = None
            executor.shutdown(wait=True, cancel_futures=False)
            app.state.lifecycle_executor = None
            if owned_engine is not None:
                owned_engine.dispose()

    app = FastAPI(
        title="Lovshik Hub",
        version=__version__,
        redirect_slashes=False,
        lifespan=lifespan,
    )
    app.state.settings = active_settings
    app.state.session_factory = session_factory

    register_exception_handlers(app)

    api_v1_router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(require_authenticated_admin)],
    )
    api_v1_router.include_router(protected_auth_router)
    api_v1_router.include_router(apps_router)
    api_v1_router.include_router(audit_router)
    api_v1_router.include_router(backups_router)
    api_v1_router.include_router(deployments_router)
    api_v1_router.include_router(observability_router)
    api_v1_router.include_router(overrides_router)
    api_v1_router.include_router(ports_router)
    api_v1_router.include_router(routes_router)
    api_v1_router.include_router(secrets_router)

    app.include_router(health_router)
    app.include_router(public_auth_router)
    app.include_router(api_v1_router)

    if active_settings.serve_ui:
        _mount_static_ui(app, active_settings)

    # Registration order is LIFO: RequestIDMiddleware wraps ApiV1AuthMiddleware.
    app.add_middleware(ApiV1AuthMiddleware)
    app.add_middleware(RequestIDMiddleware)

    return app
