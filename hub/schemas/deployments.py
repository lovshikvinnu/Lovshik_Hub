"""Pydantic schemas for M2 lifecycle dispatch, deployments, runtime, and port approvals."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DeployRequest(BaseModel):
    """Optional override payload for ``POST /api/v1/apps/{app_id}/deploy``."""

    model_config = ConfigDict(extra="forbid")

    source_ref: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("source_ref")
    @classmethod
    def _validate_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value or any(ch.isspace() for ch in value) or value.startswith("-"):
            raise ValueError("Invalid source_ref.")
        return value


class RollbackRequest(BaseModel):
    """Target deployment payload for ``POST /api/v1/apps/{app_id}/rollback``."""

    model_config = ConfigDict(extra="forbid")

    target_deployment_id: str = Field(min_length=1, max_length=36)


class PurgeRequest(BaseModel):
    """Explicit double-confirmation payload for ``POST /api/v1/apps/{app_id}/purge``."""

    model_config = ConfigDict(extra="forbid")

    confirm_app_id: str = Field(min_length=1, max_length=32)
    confirm_destroy_volumes: bool
    remove_images: bool = False
    remove_project_dir: bool = False
    remove_secrets: bool = False
    reason: str = Field(min_length=1, max_length=256)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("reason must be non-empty.")
        return value.strip()


class LifecycleAcceptedResponse(BaseModel):
    """Response returned with HTTP 202 when a lifecycle operation is accepted."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    operation: str
    status: str
    request_id: str
    deployment_id: str | None = None


class DeploymentSummaryResponse(BaseModel):
    """Safe summary row for ``GET /api/v1/apps/{app_id}/deployments``."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    app_id: str
    action: str
    status: str
    trigger_actor_id: str
    source_type: str
    source_ref: str
    source_revision: str | None
    manifest_version: str
    rollback_of_deployment_id: str | None
    failure_phase: str | None
    error_code: str | None
    error_summary: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DeploymentDetailResponse(BaseModel):
    """Full provenance record for ``GET /api/v1/deployments/{deployment_id}``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    app_row_id: str
    app_id: str
    action: str
    status: str
    trigger_actor_id: str
    source_type: str
    source_url: str
    source_ref: str
    source_revision: str | None
    manifest_version: str
    manifest_sha256: str
    compose_sha256: str
    override_sha256: str | None
    effective_config: dict[str, Any]
    override_yaml: str | None
    image_tags: dict[str, str] | list[Any]
    rollback_of_deployment_id: str | None
    failure_phase: str | None
    error_code: str | None
    error_summary: str | None
    log_tail: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def from_deployment(cls, dep: Any) -> DeploymentDetailResponse:
        try:
            eff_cfg = json.loads(dep.effective_config_json)
            if not isinstance(eff_cfg, dict):
                eff_cfg = {}
        except Exception:
            eff_cfg = {}
        try:
            img_tags = json.loads(dep.image_tags_json)
            if not isinstance(img_tags, (dict, list)):
                img_tags = {}
        except Exception:
            img_tags = {}

        return cls(
            id=dep.id,
            app_row_id=dep.app_row_id,
            app_id=dep.app_id,
            action=dep.action,
            status=dep.status,
            trigger_actor_id=dep.trigger_actor_id,
            source_type=dep.source_type,
            source_url=dep.source_url,
            source_ref=dep.source_ref,
            source_revision=dep.source_revision,
            manifest_version=dep.manifest_version,
            manifest_sha256=dep.manifest_sha256,
            compose_sha256=dep.compose_sha256,
            override_sha256=dep.override_sha256,
            effective_config=eff_cfg,
            override_yaml=dep.override_yaml,
            image_tags=img_tags,
            rollback_of_deployment_id=dep.rollback_of_deployment_id,
            failure_phase=dep.failure_phase,
            error_code=dep.error_code,
            error_summary=dep.error_summary,
            log_tail=dep.log_tail,
            created_at=dep.created_at,
            started_at=dep.started_at,
            finished_at=dep.finished_at,
        )


class PortApprovalRequest(BaseModel):
    """Payload for ``PUT /api/v1/apps/{app_id}/ports/{port_name}/approval``."""

    model_config = ConfigDict(extra="forbid")

    host_port: int = Field(ge=1, le=65535)
    host_bind_ip: str = Field(default="127.0.0.1", min_length=1, max_length=45)
    bind_scope: Literal["loopback", "lan", "vpn", "all_interfaces"] = "loopback"
    reason: str = Field(min_length=1, max_length=256)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("reason must be non-empty.")
        return value.strip()


class PortApprovalResponse(BaseModel):
    """Active host port approval record."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    port_name: str
    service: str
    container_port: int
    protocol: str
    host_port: int
    host_bind_ip: str
    bind_scope: str
    reason: str
    approved_by_user_id: str
    created_at: datetime
    updated_at: datetime


class DeclaredPortView(BaseModel):
    """Declared manifest port merged with its optional active approval."""

    model_config = ConfigDict(extra="forbid")

    port_name: str
    service: str
    container_port: int
    protocol: str
    host_expose_requested: bool
    approval: PortApprovalResponse | None = None
