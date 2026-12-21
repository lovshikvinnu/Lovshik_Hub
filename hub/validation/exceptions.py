"""Structured exceptions and error codes for M1 static registration validation."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from hub.schemas.common import ErrorDetail


class ValidationErrorCode(StrEnum):
    """Machine-readable error codes aligned with Lovshik Hub RFC 9457 registry."""

    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    MANIFEST_VALIDATION_FAILED = "MANIFEST_VALIDATION_FAILED"
    COMPOSE_SECURITY_VIOLATION = "COMPOSE_SECURITY_VIOLATION"
    INVALID_REQUEST = "INVALID_REQUEST"


class RegistrationValidationError(Exception):
    """Deterministic static validation error carrying safe structured details."""

    def __init__(
        self,
        code: ValidationErrorCode | str,
        detail: str,
        errors: Sequence[ErrorDetail] = (),
        *,
        status_code: int = 422,
    ) -> None:
        self.code = ValidationErrorCode(code)
        self.status_code = status_code
        self.detail = detail
        unique: dict[tuple[str, str], ErrorDetail] = {}
        for item in errors:
            unique[(item.field, item.issue)] = item
        self.errors: tuple[ErrorDetail, ...] = tuple(
            unique[key] for key in sorted(unique.keys())
        )
        super().__init__(detail)
