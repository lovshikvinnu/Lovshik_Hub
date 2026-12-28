"""Centralized RFC 9457 Problem Details error registry and FastAPI handlers."""

from __future__ import annotations

import logging
import re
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
_SECRETS_PATH_RE = re.compile(r"^/api/v1/apps/[^/]+/secrets(?:/.*)?$")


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


_SAFE_HTTP_DETAILS: dict[int, str] = {
    400: "Bad request.",
    401: "Authentication required.",
    403: "Access forbidden.",
    404: "Requested resource was not found.",
    405: "HTTP method not allowed.",
    406: "Not acceptable.",
    409: "Resource conflict.",
    415: "Unsupported media type.",
    422: "Request validation failed.",
    429: "Too many requests.",
    500: "An unexpected internal error occurred.",
    503: "Service temporarily unavailable.",
}

_VALIDATION_TYPE_MESSAGES: dict[str, str] = {
    "missing": "Field is required.",
    "json_invalid": "Malformed JSON payload.",
    "extra_forbidden": "Unknown field is not permitted.",
    "int_parsing": "Must be a valid integer.",
    "int_type": "Must be a valid integer.",
    "float_parsing": "Must be a valid number.",
    "float_type": "Must be a valid number.",
    "bool_parsing": "Must be a valid boolean.",
    "bool_type": "Must be a valid boolean.",
    "string_type": "Must be a valid string.",
    "string_too_short": "String is shorter than the minimum allowed length.",
    "string_too_long": "String exceeds the maximum allowed length.",
    "string_pattern_mismatch": "String does not match the required format.",
    "greater_than": "Value is below the permitted minimum.",
    "greater_than_equal": "Value is below the permitted minimum.",
    "less_than": "Value exceeds the permitted maximum.",
    "less_than_equal": "Value exceeds the permitted maximum.",
    "literal_error": "Value is not one of the permitted choices.",
    "enum": "Value is not one of the permitted choices.",
    "list_type": "Must be a valid list.",
    "dict_type": "Must be a valid object.",
    "model_type": "Must be a valid object.",
    "value_error": "Invalid value.",
}


def _format_validation_errors(
    exc: RequestValidationError,
    *,
    redact_secret_fields: bool = False,
) -> tuple[int, list[ErrorDetail]]:
    details: list[ErrorDetail] = []
    is_bad_request = False
    for err in exc.errors():
        err_type = str(err.get("type", ""))
        loc = err.get("loc", ())
        if err_type == "json_invalid" or (loc and loc[0] in ("query", "path")):
            is_bad_request = True
        if err_type == "json_invalid":
            field = "body"
        elif redact_secret_fields and loc:
            loc_parts = [str(part) for part in loc]
            if len(loc_parts) >= 3 and loc_parts[0] == "body" and loc_parts[1] == "secrets":
                field = "body.secrets.<key>"
            elif len(loc_parts) >= 2 and loc_parts[0] == "path" and loc_parts[1] == "key_name":
                field = "path.key_name"
            else:
                field = ".".join(loc_parts)
        elif loc:
            field = ".".join(str(part) for part in loc)
        else:
            field = "request"
        issue = _VALIDATION_TYPE_MESSAGES.get(err_type, "Invalid value.")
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
    if 500 <= status_code <= 599:
        return ErrorCode.INTERNAL_ERROR, None, None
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
        redact_secrets = bool(_SECRETS_PATH_RE.fullmatch(request.url.path))
        status_code, errors = _format_validation_errors(exc, redact_secret_fields=redact_secrets)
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
            headers={"Cache-Control": "no-store"} if redact_secrets else None,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, type_override, title_override = _map_http_exception(exc.status_code)
        if 500 <= exc.status_code <= 599:
            detail = _SAFE_HTTP_DETAILS[500]
        else:
            detail = _SAFE_HTTP_DETAILS.get(exc.status_code, "Request could not be processed.")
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
