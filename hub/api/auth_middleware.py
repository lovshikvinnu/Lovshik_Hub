"""Centralized default-deny authentication enforcement middleware for ``/api/v1/*``."""

from __future__ import annotations

import logging

from fastapi import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from hub.api.dependencies import authenticate_request, get_app_settings, get_request_db
from hub.api.errors import ErrorCode, HubAPIError, build_problem_response
from hub.api.middleware import get_request_id

logger = logging.getLogger(__name__)


def _is_public_request(method: str, path: str) -> bool:
    """Return True only for unversioned health and explicit public login."""
    if path == "/api/v1" or path.startswith("/api/v1/"):
        return method.upper() == "POST" and path == "/api/v1/auth/login"
    return True


class ApiV1AuthMiddleware:
    """Enforce session and CSRF authentication centrally on every ``/api/v1/*`` request."""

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
        settings = get_app_settings(request)
        db_gen = get_request_db(request)
        try:
            db = next(db_gen)
            try:
                authenticate_request(request, db, settings=settings)
            except BaseException as exc:
                try:
                    db_gen.throw(exc)
                except BaseException:
                    pass
                raise
            else:
                try:
                    next(db_gen)
                except StopIteration:
                    pass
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
