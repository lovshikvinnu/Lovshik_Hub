"""Pydantic schemas for M2 managed Caddy ingress routes API."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

_DNS_LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
RESERVED_SUBDOMAINS = frozenset({"hub", "caddy", "agent", "system", "admin", "api"})


class RouteUpdateRequest(BaseModel):
    """Payload for ``PUT /api/v1/apps/{app_id}/route``."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    subdomain: str | None = None

    @field_validator("subdomain")
    @classmethod
    def _validate_subdomain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("subdomain must not contain NUL bytes.")
        cleaned = value.strip().lower()
        if not cleaned or len(cleaned) > 63 or not _DNS_LABEL_RE.fullmatch(cleaned):
            raise ValueError("subdomain must be a valid 1-63 char lowercase DNS label.")
        return cleaned


class RouteResponse(BaseModel):
    """Authoritative ingress route record returned by routes endpoints."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    app_row_id: str
    app_id: str
    subdomain: str
    hostname: str
    upstream_service: str
    upstream_host: str
    internal_port: int
    enabled: bool
    tls_mode: str
    sync_status: str
    snippet_sha256: str | None
    last_synced_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class RoutesSyncResponse(BaseModel):
    """Summary returned by ``POST /api/v1/routes/sync``."""

    model_config = ConfigDict(extra="forbid")

    synced_count: int
    error_count: int
    results: list[dict[str, Any]]
