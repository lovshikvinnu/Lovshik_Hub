"""Write-only Pydantic schemas for M3 SOPS + age encrypted secret management."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SecretUpsertRequest(BaseModel):
    """Bulk merge-upsert payload for ``PUT /api/v1/apps/{app_id}/secrets``."""

    model_config = ConfigDict(extra="forbid")

    secrets: dict[str, Any] = Field(repr=False)
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("reason must be a non-empty string.")
        return value.strip()

    def __repr__(self) -> str:
        return f"SecretUpsertRequest(count={len(self.secrets) if isinstance(self.secrets, dict) else 0})"


class SecretKeyStatus(BaseModel):
    """Metadata-only view of one configured secret key (no value, preview, length, or hash)."""

    model_config = ConfigDict(extra="forbid")

    key: str
    is_required: bool


class AppSecretsViewResponse(BaseModel):
    """Write-only metadata response for ``GET`` / ``PUT /api/v1/apps/{app_id}/secrets``."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    sops_configured: bool
    sops_available: bool
    age_key_ready: bool
    file_exists: bool
    required_secrets: list[str]
    configured_keys: list[str]
    missing_required: list[str]
    extra_keys: list[str]
    last_modified_at: datetime | None
    pending_redeploy: bool
    secrets: list[SecretKeyStatus]
