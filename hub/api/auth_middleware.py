"""Centralized default-deny authentication enforcement middleware."""

from __future__ import annotations

import logging
from urllib.parse import unquote

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

from hub.api.dependencies import AuthenticatedAdmin, require_authenticated_admin
from hub.api.errors import ErrorCode, HubAPIError, build_problem_response
from hub.api.middleware import get_request_id

logger = logging.getLogger(__name__)

_PUBLIC_ROUTES = frozenset(
    {
        ("GET", "/health"),
        ("POST", "/api/v1/auth/login"),
    }
)
_UI_SAFE_METHODS = frozenset({"GET", "HEAD"})


def _authenticate_request_sync(request: Request) -> AuthenticatedAdmin:
    """Run synchronous DB session/CSRF validation and close ``OrmSession`` on the worker thread."""
    return require_authenticated_admin(request)


def _is_api_path(path: str) -> bool:
    """Return True if raw or percent-decoded path targets the ``/api`` namespace."""
    if path == "/api" or path.startswith("/api/"):
        return True
    decoded = unquote(path)
    return decoded == "/api" or decoded.startswith("/api/")


def _is_public_request(method: str, path: str, *, serve_ui: bool) -> bool:
    """Return True for public API routes and, when ``serve_ui=True``, non-API GET/HEAD."""
    upper_method = method.upper()
    if (upper_method, path) in _PUBLIC_ROUTES:
        return True
    if serve_ui and upper_method in _UI_SAFE_METHODS and not _is_api_path(path):
        return True
    return False


class ApiV1AuthMiddleware:
    """Pure-ASGI default-deny session and CSRF middleware (unbuffered passthrough)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        app_obj = scope.get("app")
        settings = getattr(getattr(app_obj, "state", None), "settings", None)
        serve_ui = bool(getattr(settings, "serve_ui", False))
        if _is_public_request(method, path, serve_ui=serve_ui):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        try:
            await run_in_threadpool(_authenticate_request_sync, request)
        except HubAPIError as exc:
            response = build_problem_response(
                request,
                code=exc.code,
                detail=exc.detail,
                errors=exc.errors,
                headers=exc.headers,
            )
            await response(scope, receive, send)
            return
        except Exception:
            logger.exception(
                "Authentication check failed unexpectedly for request_id=%s",
                get_request_id(request),
            )
            response = build_problem_response(
                request,
                code=ErrorCode.INTERNAL_ERROR,
                detail="An unexpected internal error occurred.",
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
