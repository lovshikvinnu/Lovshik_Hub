"""Centralized RFC 9457 Problem Details error registry and FastAPI handlers."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from hub.api.middleware import REQUEST_ID_HEADER, get_request_id
from hub.schemas.common import ErrorDetail, ProblemDetails

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:lovshik-hub:problem:"


class ErrorCode(StrEnum):
    """Centralized machine-readable error code registry."""

    INVALID_REQUEST = "INVALID_REQUEST"
    INVALID_CURSOR = "INVALID_CURSOR"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    AUTH_INVALID_CREDENTIALS = "AUTH_INVALID_CREDENTIALS"
    FORBIDDEN = "FORBIDDEN"
    CSRF_VALIDATION_FAILED = "CSRF_VALIDATION_FAILED"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    DUPLICATE_APP_ID = "DUPLICATE_APP_ID"
    STATE_OR_LOCK_CONFLICT = "STATE_OR_LOCK_CONFLICT"
    MANIFEST_VALIDATION_FAILED = "MANIFEST_VALIDATION_FAILED"
    COMPOSE_SECURITY_VIOLATION = "COMPOSE_SECURITY_VIOLATION"
    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    PURGE_CONFIRMATION_REQUIRED = "PURGE_CONFIRMATION_REQUIRED"
    AGENT_UNAVAILABLE = "AGENT_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True)
class ErrorSpec:
    status: int
    slug: str
    title: str

    @property
    def type_uri(self) -> str:
        return f"{PROBLEM_TYPE_PREFIX}{self.slug}"


ERROR_REGISTRY: dict[ErrorCode, ErrorSpec] = {
    ErrorCode.INVALID_REQUEST: ErrorSpec(400, "invalid-request", "Invalid Request"),
    ErrorCode.INVALID_CURSOR: ErrorSpec(400, "invalid-cursor", "Invalid Cursor"),
    ErrorCode.AUTH_REQUIRED: ErrorSpec(401, "auth-required", "Authentication Required"),
    ErrorCode.AUTH_INVALID_CREDENTIALS: ErrorSpec(401, "auth-invalid-credentials", "Invalid Credentials"),
    ErrorCode.FORBIDDEN: ErrorSpec(403, "forbidden", "Forbidden"),
    ErrorCode.CSRF_VALIDATION_FAILED: ErrorSpec(403, "csrf-validation-failed", "CSRF Validation Failed"),
    ErrorCode.RESOURCE_NOT_FOUND: ErrorSpec(404, "resource-not-found", "Resource Not Found"),
    ErrorCode.DUPLICATE_APP_ID: ErrorSpec(409, "duplicate-app-id", "Duplicate Application Identifier"),
    ErrorCode.STATE_OR_LOCK_CONFLICT: ErrorSpec(409, "state-or-lock-conflict", "State or Lock Conflict"),
    ErrorCode.MANIFEST_VALIDATION_FAILED: ErrorSpec(422, "manifest-validation-failed", "Manifest Validation Failed"),
    ErrorCode.COMPOSE_SECURITY_VIOLATION: ErrorSpec(422, "compose-security-violation", "Compose Security Violation"),
    ErrorCode.UNSUPPORTED_SCHEMA_VERSION: ErrorSpec(422, "unsupported-schema-version", "Unsupported Schema Version"),
    ErrorCode.PURGE_CONFIRMATION_REQUIRED: ErrorSpec(422, "purge-confirmation-required", "Purge Confirmation Required"),
    ErrorCode.AGENT_UNAVAILABLE: ErrorSpec(503, "agent-unavailable", "Execution Agent Unavailable"),
    ErrorCode.INTERNAL_ERROR: ErrorSpec(500, "internal-error", "Internal Server Error"),
}


class HubAPIError(Exception):
    """Domain/API exception rendered as RFC 9457 Problem Details."""

    def __init__(
        self,
        code: ErrorCode,
        detail: str,
        *,
        errors: list[ErrorDetail] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.errors = errors
        self.headers = headers


def build_problem_response(
    request: Request,
    *,
    code: ErrorCode,
    detail: str,
    status_override: int | None = None,
    title_override: str | None = None,
    type_override: str | None = None,
    errors: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Create a JSONResponse conforming to RFC 9457 (`application/problem+json`)."""
    spec = ERROR_REGISTRY[code]
    status = status_override if status_override is not None else spec.status
    request_id = get_request_id(request)
    problem = ProblemDetails(
        type=type_override or spec.type_uri,
        title=title_override or spec.title,
        status=status,
        detail=detail,
        instance=request.url.path,
        code=code.value,
        request_id=request_id,
        errors=errors,
    )
    response_headers = dict(headers) if headers else {}
    if request_id is not None:
        response_headers.setdefault(REQUEST_ID_HEADER, request_id)
    return JSONResponse(
        status_code=status,
        content=problem.model_dump(exclude_none=True),
        headers=response_headers or None,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def _format_validation_errors(exc: RequestValidationError) -> tuple[int, list[ErrorDetail]]:
    details: list[ErrorDetail] = []
    is_bad_request = False
    for err in exc.errors():
        loc = err.get("loc", ())
        if err.get("type") == "json_invalid" or (loc and loc[0] in ("query", "path")):
            is_bad_request = True
        field = ".".join(str(part) for part in loc) if loc else "request"
        issue = str(err.get("msg", "Invalid value."))
        details.append(ErrorDetail(field=field, issue=issue))
    return (400 if is_bad_request else 422), details


def _map_http_exception(status_code: int) -> tuple[ErrorCode, str | None, str | None]:
    if status_code == 400:
        return ErrorCode.INVALID_REQUEST, None, None
    if status_code == 401:
        return ErrorCode.AUTH_REQUIRED, None, None
    if status_code == 403:
        return ErrorCode.FORBIDDEN, None, None
    if status_code == 404:
        return ErrorCode.RESOURCE_NOT_FOUND, None, None
    if status_code == 409:
        return ErrorCode.STATE_OR_LOCK_CONFLICT, None, None
    if status_code == 422:
        return ErrorCode.MANIFEST_VALIDATION_FAILED, None, None
    if status_code == 503:
        return ErrorCode.AGENT_UNAVAILABLE, None, None
    return ErrorCode.INVALID_REQUEST, f"{PROBLEM_TYPE_PREFIX}http-{status_code}", f"HTTP {status_code}"


def register_exception_handlers(app: FastAPI) -> None:
    """Attach RFC 9457 exception handlers to a FastAPI application."""

    @app.exception_handler(HubAPIError)
    async def handle_hub_api_error(request: Request, exc: HubAPIError) -> JSONResponse:
        return build_problem_response(
            request,
            code=exc.code,
            detail=exc.detail,
            errors=exc.errors,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        status_code, errors = _format_validation_errors(exc)
        detail = (
            "Malformed request payload or invalid query parameter."
            if status_code == 400
            else "Request validation failed."
        )
        return build_problem_response(
            request,
            code=ErrorCode.INVALID_REQUEST,
            status_override=status_code,
            detail=detail,
            errors=errors,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, type_override, title_override = _map_http_exception(exc.status_code)
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail else "HTTP error."
        return build_problem_response(
            request,
            code=code,
            detail=detail,
            status_override=exc.status_code,
            type_override=type_override,
            title_override=title_override,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error for request_id=%s", get_request_id(request))
        return build_problem_response(
            request,
            code=ErrorCode.INTERNAL_ERROR,
            detail="An unexpected internal error occurred.",
        )
