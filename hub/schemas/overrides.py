"""Pydantic v2 request and response schemas for M3 operator configuration overrides."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ResourcesOverride(BaseModel):
    """Optional Tier-2 resource overrides (clamped by Tier-1 ceilings)."""

    model_config = ConfigDict(extra="forbid")

    memory_mb: Any = None
    cpus: Any = None


class LoggingOverride(BaseModel):
    """Optional Tier-2 Docker json-file logging overrides."""

    model_config = ConfigDict(extra="forbid")

    max_size: Any = None
    max_file: Any = None


class HealthcheckOverride(BaseModel):
    """Optional Tier-2 deployment healthcheck wait overrides."""

    model_config = ConfigDict(extra="forbid")

    wait_timeout_s: Any = None
    poll_interval_s: Any = None


class AppOverridesPayload(BaseModel):
    """Sparse Tier-2 operator overrides payload."""

    model_config = ConfigDict(extra="forbid")

    resources: ResourcesOverride | None = None
    env: Any = None
    logging: LoggingOverride | None = None
    healthcheck: HealthcheckOverride | None = None


class OverridePutRequest(BaseModel):
    """Request body for ``PUT /api/v1/apps/{app_id}/overrides``."""

    model_config = ConfigDict(extra="forbid")

    overrides: AppOverridesPayload
    reason: str = Field(min_length=1, max_length=500)
    expected_version: int | None = Field(default=None, ge=0)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("reason must be a non-empty string.")
        return value.strip()

    @field_validator("expected_version", mode="before")
    @classmethod
    def _validate_expected_version(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("expected_version must be an integer.")
        return value


class Tier1LimitsView(BaseModel):
    """Active Tier-1 Hub ceilings applied during resolution."""

    model_config = ConfigDict(extra="forbid")

    max_memory_mb: int
    max_cpus: float
    deploy_health_timeout_max_s: int
    log_max_size_bytes: int
    log_max_file_max: int


class EffectiveDiffRow(BaseModel):
    """Field-by-field 3-tier resolution view (manifest vs override vs effective)."""

    model_config = ConfigDict(extra="forbid")

    field: str
    manifest_value: Any = None
    override_value: Any = None
    effective_value: Any = None
    source: Literal["default", "manifest", "override"]
    clamped: bool = False


class AppOverrideVersionResponse(BaseModel):
    """One immutable versioned override history record."""

    model_config = ConfigDict(extra="forbid")

    id: str
    app_row_id: str
    app_id: str
    version: int
    overrides: dict[str, Any]
    overrides_sha256: str
    changed_fields: list[str]
    reason: str
    created_by_user_id: str
    created_at: datetime
    superseded_at: datetime | None

    @classmethod
    def from_model(cls, row: Any) -> AppOverrideVersionResponse:
        try:
            parsed_overrides = json.loads(row.overrides_json)
            if not isinstance(parsed_overrides, dict):
                raise ValueError("Invalid overrides_json object.")
        except Exception as exc:
            raise ValueError("Stored override payload is invalid.") from exc
        try:
            parsed_changed = json.loads(row.changed_fields_json)
            if not isinstance(parsed_changed, list):
                raise ValueError("Invalid changed_fields_json array.")
        except Exception as exc:
            raise ValueError("Stored override changed_fields payload is invalid.") from exc

        return cls(
            id=row.id,
            app_row_id=row.app_row_id,
            app_id=row.app_id,
            version=row.version,
            overrides=parsed_overrides,
            overrides_sha256=row.overrides_sha256,
            changed_fields=[str(item) for item in parsed_changed],
            reason=row.reason,
            created_by_user_id=row.created_by_user_id,
            created_at=row.created_at,
            superseded_at=row.superseded_at,
        )


class AppOverridesViewResponse(BaseModel):
    """Current active overrides, effective diff, Tier-1 ceilings, and redeploy status."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    active_version: int | None
    active_override: AppOverrideVersionResponse | None
    pending_redeploy: bool
    clamped_fields: list[str]
    tier1_limits: Tier1LimitsView
    effective: dict[str, Any]
    diff: list[EffectiveDiffRow]
