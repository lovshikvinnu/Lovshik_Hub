"""Centralized default-deny authentication enforcement middleware."""

from __future__ import annotations

import logging

from fastapi import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from hub.api.dependencies import require_authenticated_admin
from hub.api.errors import ErrorCode, HubAPIError, build_problem_response
from hub.api.middleware import get_request_id

logger = logging.getLogger(__name__)

_PUBLIC_ROUTES = frozenset(
    {
        ("GET", "/health"),
        ("POST", "/api/v1/auth/login"),
    }
)


def _is_public_request(method: str, path: str) -> bool:
    """Return True only for exact ``GET /health`` and exact ``POST /api/v1/auth/login``."""
    return (method.upper(), path) in _PUBLIC_ROUTES


class ApiV1AuthMiddleware:
    """Enforce default-deny session and CSRF authentication across all HTTP endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if _is_public_request(method, path):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        try:
            require_authenticated_admin(request)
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
