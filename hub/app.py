"""FastAPI application factory for Lovshik Hub."""

from __future__ import annotations

from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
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
    deployments_router,
    health_router,
    overrides_router,
    ports_router,
    protected_auth_router,
    public_auth_router,
    routes_router,
    secrets_router,
)
from hub.config.settings import Settings, get_settings
from hub.db.engine import create_db_engine, ensure_wal_mode
from hub.db.session import OrmSession, create_session_factory
from hub.deployments.service import reconcile_stale_deployments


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
            yield
        finally:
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
    api_v1_router.include_router(deployments_router)
    api_v1_router.include_router(overrides_router)
    api_v1_router.include_router(ports_router)
    api_v1_router.include_router(routes_router)
    api_v1_router.include_router(secrets_router)

    app.include_router(health_router)
    app.include_router(public_auth_router)
    app.include_router(api_v1_router)

    # Registration order is LIFO: RequestIDMiddleware wraps ApiV1AuthMiddleware.
    app.add_middleware(ApiV1AuthMiddleware)
    app.add_middleware(RequestIDMiddleware)

    return app
