"""Shared API schemas: RFC 9457 Problem Details and cursor pagination envelopes."""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ErrorDetail(BaseModel):
    """Field-level validation error item."""

    model_config = ConfigDict(extra="forbid")

    field: str
    issue: str


class ProblemDetails(BaseModel):
    """RFC 9457 Problem Details response model (`application/problem+json`)."""

    model_config = ConfigDict(extra="forbid")

    type: str
    title: str
    status: int = Field(ge=400, le=599)
    detail: str
    instance: str
    code: str
    request_id: str | None = None
    errors: list[ErrorDetail] | None = None


class PaginationMeta(BaseModel):
    """Cursor pagination metadata."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(ge=1, le=200)
    next_cursor: str | None = None
    has_more: bool


class CursorPage(BaseModel, Generic[T]):
    """Generic cursor-paginated collection envelope."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    pagination: PaginationMeta
