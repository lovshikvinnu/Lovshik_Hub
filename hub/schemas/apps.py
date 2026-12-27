"""Pydantic schemas for M1 application registration and registry APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AppRegisterRequest(BaseModel):
    """Inline registration payload for ``POST /api/v1/apps``."""

    model_config = ConfigDict(extra="forbid")

    manifest_yaml: str = Field(min_length=1)
    compose_yaml: str = Field(min_length=1)

    @field_validator("manifest_yaml", "compose_yaml")
    @classmethod
    def _reject_blank_yaml(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("YAML payload must be non-empty and free of NUL bytes.")
        return value


class AppUpdateRequest(BaseModel):
    """Metadata-only update payload for M1 ``PATCH /api/v1/apps/{app_id}``."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("Application name must not contain NUL bytes.")
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 120:
            raise ValueError("Application name must be between 1 and 120 characters.")
        return cleaned

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("Application description must not contain NUL bytes.")
        return value

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> AppUpdateRequest:
        if not (self.model_fields_set & {"name", "description"}):
            raise ValueError("At least one updatable metadata field ('name' or 'description') is required.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("Application name cannot be null.")
        return self


class AppSummaryResponse(BaseModel):
    """Safe application summary returned by ``GET /api/v1/apps``."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    app_id: str
    name: str
    description: str | None
    source_type: str
    manifest_version: str
    subdomain: str | None
    routing_enabled: bool
    desired_state: str
    actual_state: str
    created_at: datetime
    updated_at: datetime


class AppDetailResponse(BaseModel):
    """Safe application metadata and configuration state returned on registration/detail/update."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    app_id: str
    name: str
    description: str | None
    source_type: str
    source_url: str
    source_ref: str
    manifest_version: str
    subdomain: str | None
    routing_enabled: bool
    desired_state: str
    actual_state: str
    created_at: datetime
    updated_at: datetime


def _ensure_type_hint_unused(_: Any = None) -> None:  # pragma: no cover
    return None
