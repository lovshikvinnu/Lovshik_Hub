"""Pydantic v2 request and response schemas for M5 backups, restores, schedules, and hook approvals."""

from __future__ import annotations

from datetime import datetime
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hub.db.models.backup import AppBackupHookApproval, Backup, BackupSchedule, RestoreJob

_TIME_UTC_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_TAG_RE = re.compile(r"^[a-zA-Z0-9:_./-]{1,64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._ -]{0,63}$")
_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{8,64}$")


def _safe_json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(fallback)) else fallback
    except ValueError:
        return fallback


class OffsiteRepoStatusResponse(BaseModel):
    """Probed-plus-cached S3 offsite repository status (never includes credentials)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    auto_copy: bool = False
    credentials_custody_ok: bool = False
    credentials_custody_error: str | None = None
    repo_initialized: bool = False
    endpoint_host: str | None = None
    sync_running: bool = False
    check_running: bool = False
    prune_running: bool = False
    last_sync_at: datetime | None = None
    last_sync_ok: bool | None = None
    last_copied_count: int | None = None
    last_skipped_count: int | None = None
    last_sync_summary: str | None = None
    last_check_at: datetime | None = None
    last_check_ok: bool | None = None
    last_check_subset: str | None = None
    last_check_errors_found: bool | None = None
    last_check_summary: str | None = None
    last_prune_at: datetime | None = None
    last_prune_dry_run: bool | None = None
    last_prune_ok: bool | None = None
    last_prune_kept_count: int | None = None
    last_prune_removed_count: int | None = None
    last_prune_summary: str | None = None


class BackupRepoStatusResponse(BaseModel):
    """Cached-plus-probed backup subsystem status (degraded 200 when agent offline)."""

    model_config = ConfigDict(extra="forbid")

    agent_reachable: bool
    backend: str = "local"
    restic_available: bool = False
    restic_version: str | None = None
    password_custody_ok: bool = False
    password_custody_error: str | None = None
    repo_initialized: bool = False
    repo_busy: bool = False
    free_bytes_ok: bool = False
    free_bytes: int = 0
    scheduler_enabled: bool = False
    check_running: bool = False
    prune_running: bool = False
    last_check_at: datetime | None = None
    last_check_ok: bool | None = None
    last_check_subset: str | None = None
    last_check_errors_found: bool | None = None
    last_check_summary: str | None = None
    last_prune_at: datetime | None = None
    last_prune_dry_run: bool | None = None
    last_prune_ok: bool | None = None
    last_prune_kept_count: int | None = None
    last_prune_removed_count: int | None = None
    last_prune_summary: str | None = None
    last_succeeded_at: datetime | None = None
    last_layer1_succeeded_at: datetime | None = None
    last_layer2_succeeded_at: datetime | None = None
    last_failed_at: datetime | None = None
    last_verified_at: datetime | None = None
    total_succeeded: int = 0
    failed_24h: int = 0
    offsite: OffsiteRepoStatusResponse = Field(default_factory=OffsiteRepoStatusResponse)
    offsite_enabled: bool = False
    offsite_credentials_custody_ok: bool = False
    offsite_credentials_custody_error: str | None = None
    offsite_repo_initialized: bool = False
    offsite_endpoint_host: str | None = None
    offsite_sync_running: bool = False
    last_offsite_sync_at: datetime | None = None
    last_offsite_sync_ok: bool | None = None
    last_offsite_copied_count: int | None = None
    last_offsite_skipped_count: int | None = None
    last_offsite_sync_summary: str | None = None
    last_offsite_check_at: datetime | None = None
    last_offsite_check_ok: bool | None = None
    last_offsite_check_subset: str | None = None
    last_offsite_check_errors_found: bool | None = None
    last_offsite_check_summary: str | None = None
    last_offsite_prune_at: datetime | None = None
    last_offsite_prune_dry_run: bool | None = None
    last_offsite_prune_ok: bool | None = None
    last_offsite_prune_kept_count: int | None = None
    last_offsite_prune_removed_count: int | None = None
    last_offsite_prune_summary: str | None = None


class BackupOffsiteInitRequest(BaseModel):
    """Request payload for initializing the S3 offsite Restic repository."""

    model_config = ConfigDict(extra="forbid")

    confirm_init: bool


class BackupOffsiteSyncRequest(BaseModel):
    """Request payload for replicating succeeded local snapshots to S3 via ``restic copy``."""

    model_config = ConfigDict(extra="forbid")

    snapshot_ids: list[str] | None = Field(default=None, max_length=100)
    reason: str | None = Field(default=None, max_length=256)

    @field_validator("snapshot_ids")
    @classmethod
    def _validate_snapshot_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for snap in value:
            if snap.startswith("-") or not _SNAPSHOT_ID_RE.fullmatch(snap):
                raise ValueError("Each snapshot_id must be 8..64 lowercase hex characters.")
        return value


class BackupOffsiteCheckRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups/offsite/check``."""

    model_config = ConfigDict(extra="forbid")

    read_data_subset: Literal["none", "5%", "10%", "all"] = "none"
    reason: str | None = Field(default=None, max_length=256)


class BackupOffsitePruneRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups/offsite/prune``."""

    model_config = ConfigDict(extra="forbid")

    keep_last: int = Field(default=7, ge=1, le=3650)
    keep_daily: int = Field(default=7, ge=0, le=3650)
    keep_weekly: int = Field(default=4, ge=0, le=3650)
    keep_monthly: int = Field(default=6, ge=0, le=3650)
    dry_run: bool = True
    confirm_prune: bool = False
    tags: list[str] = Field(default_factory=list, max_length=16)
    reason: str | None = Field(default=None, max_length=256)

    @field_validator("tags")
    @classmethod
    def _validate_offsite_tags(cls, value: list[str]) -> list[str]:
        for tag in value:
            if tag.startswith("-") or not _TAG_RE.fullmatch(tag):
                raise ValueError("Invalid backup tag format.")
        return value


class RepoInitRequest(BaseModel):
    """Request payload for initializing the local Restic repository."""

    model_config = ConfigDict(extra="forbid")

    confirm_init: bool


class RepoInitResponse(BaseModel):
    """Response payload for ``POST /api/v1/backups/repo/init``."""

    model_config = ConfigDict(extra="forbid")

    backend: str
    initialized: bool
    already_initialized: bool
    restic_version: str | None = None


class BackupCheckRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups/check``."""

    model_config = ConfigDict(extra="forbid")

    read_data_subset: Literal["none", "5%", "10%", "all"] = "none"
    reason: str | None = Field(default=None, max_length=256)


class BackupPruneRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups/prune``."""

    model_config = ConfigDict(extra="forbid")

    keep_last: int = Field(default=7, ge=1, le=3650)
    keep_daily: int = Field(default=7, ge=0, le=3650)
    keep_weekly: int = Field(default=4, ge=0, le=3650)
    keep_monthly: int = Field(default=6, ge=0, le=3650)
    dry_run: bool = True
    confirm_prune: bool = False
    tags: list[str] = Field(default_factory=list, max_length=16)
    reason: str | None = Field(default=None, max_length=256)

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str]) -> list[str]:
        for tag in value:
            if tag.startswith("-") or not _TAG_RE.fullmatch(tag):
                raise ValueError("Invalid backup tag format.")
        return value


class BackupAsyncAcceptedResponse(BaseModel):
    """202 response for asynchronous check/prune operations."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool = True
    operation: str
    request_id: str | None = None


class BackupCreateRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups``."""

    model_config = ConfigDict(extra="forbid")

    layer: Literal["layer1", "layer2", "full"]
    app_id: str | None = Field(default=None, min_length=3, max_length=32)
    reason: str | None = Field(default=None, max_length=256)


class BackupResponse(BaseModel):
    """Serialized immutable-provenance backup record."""

    model_config = ConfigDict(extra="forbid")

    id: str
    group_id: str | None = None
    layer: str
    trigger_type: str
    schedule_id: str | None = None
    app_id: str | None = None
    restic_snapshot_id: str | None = None
    repo_backend: str
    tags: list[str]
    included_targets: list[str]
    hook_approval_id: str | None = None
    hook_executed: bool
    hook_exit_code: int | None = None
    hook_duration_ms: int | None = None
    status: str
    size_bytes: int | None = None
    files_count: int | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    error_summary: str | None = None
    reason: str | None = None
    created_by_user_id: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    last_verified_at: datetime | None = None
    restore_verified_at: datetime | None = None
    pruned_at: datetime | None = None

    @classmethod
    def from_model(cls, row: Backup) -> BackupResponse:
        return cls(
            id=row.id,
            group_id=row.group_id,
            layer=row.layer,
            trigger_type=row.trigger_type,
            schedule_id=row.schedule_id,
            app_id=row.app_id,
            restic_snapshot_id=row.restic_snapshot_id,
            repo_backend=row.repo_backend,
            tags=_safe_json_loads(row.tags_json, []),
            included_targets=_safe_json_loads(row.included_targets_json, []),
            hook_approval_id=row.hook_approval_id,
            hook_executed=bool(row.hook_executed),
            hook_exit_code=row.hook_exit_code,
            hook_duration_ms=row.hook_duration_ms,
            status=row.status,
            size_bytes=row.size_bytes,
            files_count=row.files_count,
            duration_ms=row.duration_ms,
            error_code=row.error_code,
            error_summary=row.error_summary,
            reason=row.reason,
            created_by_user_id=row.created_by_user_id,
            created_at=row.created_at,
            started_at=row.started_at,
            completed_at=row.completed_at,
            last_verified_at=row.last_verified_at,
            restore_verified_at=row.restore_verified_at,
            pruned_at=row.pruned_at,
        )


class BackupDispatchResponse(BaseModel):
    """202 response for ``POST /api/v1/backups``."""

    model_config = ConfigDict(extra="forbid")

    group_id: str | None = None
    backups: list[BackupResponse]


class RestoreRequest(BaseModel):
    """Request payload for ``POST /api/v1/backups/{backup_id}/restore``."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["drill", "stage", "live"]
    confirm_backup_id: str | None = Field(default=None, max_length=36)
    confirm_app_id: str | None = Field(default=None, max_length=32)
    confirm_overwrite: bool = False
    stop_app_first: bool = False
    skip_safety_backup: bool = False
    reason: str = Field(..., min_length=1, max_length=256)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason must not be blank.")
        return cleaned


class RestoreJobResponse(BaseModel):
    """Serialized immutable-provenance restore job record."""

    model_config = ConfigDict(extra="forbid")

    id: str
    backup_id: str
    mode: str
    target_layer: str
    app_id: str | None = None
    target_volumes: list[str]
    safety_backup_id: str | None = None
    status: str
    verification: dict[str, Any]
    duration_ms: int | None = None
    error_code: str | None = None
    error_summary: str | None = None
    reason: str
    requested_by_user_id: str
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @classmethod
    def from_model(cls, row: RestoreJob) -> RestoreJobResponse:
        return cls(
            id=row.id,
            backup_id=row.backup_id,
            mode=row.mode,
            target_layer=row.target_layer,
            app_id=row.app_id,
            target_volumes=_safe_json_loads(row.target_volumes_json, []),
            safety_backup_id=row.safety_backup_id,
            status=row.status,
            verification=_safe_json_loads(row.verification_json, {}),
            duration_ms=row.duration_ms,
            error_code=row.error_code,
            error_summary=row.error_summary,
            reason=row.reason,
            requested_by_user_id=row.requested_by_user_id,
            created_at=row.created_at,
            started_at=row.started_at,
            completed_at=row.completed_at,
        )


class BackupScheduleCreateRequest(BaseModel):
    """Request payload for creating a UTC backup schedule."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    enabled: bool = True
    layer: Literal["layer1", "layer2", "full"]
    app_id: str | None = Field(default=None, min_length=3, max_length=32)
    schedule_kind: Literal["interval_hours", "daily_utc", "weekly_utc"]
    interval_hours: int | None = Field(default=None, ge=1, le=720)
    time_utc: str | None = None
    day_of_week: int | None = Field(default=None, ge=0, le=6)
    keep_last: int = Field(default=7, ge=1, le=3650)
    keep_daily: int = Field(default=7, ge=0, le=3650)
    keep_weekly: int = Field(default=4, ge=0, le=3650)
    keep_monthly: int = Field(default=6, ge=0, le=3650)
    auto_prune: bool = False

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or not _SAFE_NAME_RE.fullmatch(cleaned):
            raise ValueError("Invalid schedule name.")
        return cleaned

    @field_validator("time_utc")
    @classmethod
    def _validate_time_utc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _TIME_UTC_RE.fullmatch(value):
            raise ValueError("time_utc must match HH:MM (00:00..23:59).")
        return value

    @model_validator(mode="after")
    def _validate_pairing(self) -> BackupScheduleCreateRequest:
        if self.layer == "layer1" and self.app_id is not None:
            raise ValueError("layer1 schedules must not specify app_id.")
        if self.schedule_kind == "interval_hours":
            if self.interval_hours is None or self.time_utc is not None or self.day_of_week is not None:
                raise ValueError("interval_hours schedule requires only interval_hours.")
        elif self.schedule_kind == "daily_utc":
            if self.time_utc is None or self.interval_hours is not None or self.day_of_week is not None:
                raise ValueError("daily_utc schedule requires only time_utc.")
        elif self.schedule_kind == "weekly_utc":
            if self.time_utc is None or self.day_of_week is None or self.interval_hours is not None:
                raise ValueError("weekly_utc schedule requires time_utc and day_of_week.")
        return self


class BackupScheduleUpdateRequest(BaseModel):
    """Partial update payload for a backup schedule."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    enabled: bool | None = None
    schedule_kind: Literal["interval_hours", "daily_utc", "weekly_utc"] | None = None
    interval_hours: int | None = Field(default=None, ge=1, le=720)
    time_utc: str | None = None
    day_of_week: int | None = Field(default=None, ge=0, le=6)
    keep_last: int | None = Field(default=None, ge=1, le=3650)
    keep_daily: int | None = Field(default=None, ge=0, le=3650)
    keep_weekly: int | None = Field(default=None, ge=0, le=3650)
    keep_monthly: int | None = Field(default=None, ge=0, le=3650)
    auto_prune: bool | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or not _SAFE_NAME_RE.fullmatch(cleaned):
            raise ValueError("Invalid schedule name.")
        return cleaned

    @field_validator("time_utc")
    @classmethod
    def _validate_time_utc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _TIME_UTC_RE.fullmatch(value):
            raise ValueError("time_utc must match HH:MM (00:00..23:59).")
        return value


class BackupScheduleResponse(BaseModel):
    """Serialized backup schedule record."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    enabled: bool
    layer: str
    app_id: str | None = None
    schedule_kind: str
    interval_hours: int | None = None
    time_utc: str | None = None
    day_of_week: int | None = None
    keep_last: int
    keep_daily: int
    keep_weekly: int
    keep_monthly: int
    auto_prune: bool
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    last_backup_id: str | None = None
    last_status: str | None = None
    created_by_user_id: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, row: BackupSchedule) -> BackupScheduleResponse:
        return cls(
            id=row.id,
            name=row.name,
            enabled=bool(row.enabled),
            layer=row.layer,
            app_id=row.app_id,
            schedule_kind=row.schedule_kind,
            interval_hours=row.interval_hours,
            time_utc=row.time_utc,
            day_of_week=row.day_of_week,
            keep_last=row.keep_last,
            keep_daily=row.keep_daily,
            keep_weekly=row.keep_weekly,
            keep_monthly=row.keep_monthly,
            auto_prune=bool(row.auto_prune),
            last_run_at=row.last_run_at,
            next_run_at=row.next_run_at,
            last_backup_id=row.last_backup_id,
            last_status=row.last_status,
            created_by_user_id=row.created_by_user_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class BackupVolumeView(BaseModel):
    """Declared persistent named volume marked with ``backup: true``."""

    model_config = ConfigDict(extra="forbid")

    volume: str
    mount_path: str


class DeclaredPreBackupHookView(BaseModel):
    """Read-only Tier-1 pre-backup hook view derived from ``hub-app.yaml``."""

    model_config = ConfigDict(extra="forbid")

    service: str
    executable: str
    args: list[str]
    timeout_s: int
    working_dir: str | None = None
    hook_spec_sha256: str
    allowlisted: bool = True


class BackupHookApprovalResponse(BaseModel):
    """Serialized append-only hook approval record."""

    model_config = ConfigDict(extra="forbid")

    id: str
    app_id: str
    service: str
    manifest_version: str
    hook_spec_sha256: str
    hook_spec: dict[str, Any]
    approved_by_user_id: str
    reason: str
    approved_at: datetime
    revoked_at: datetime | None = None
    revoked_by_user_id: str | None = None
    created_at: datetime

    @classmethod
    def from_model(cls, row: AppBackupHookApproval) -> BackupHookApprovalResponse:
        return cls(
            id=row.id,
            app_id=row.app_id,
            service=row.service,
            manifest_version=row.manifest_version,
            hook_spec_sha256=row.hook_spec_sha256,
            hook_spec=_safe_json_loads(row.hook_spec_json, {}),
            approved_by_user_id=row.approved_by_user_id,
            reason=row.reason,
            approved_at=row.approved_at,
            revoked_at=row.revoked_at,
            revoked_by_user_id=row.revoked_by_user_id,
            created_at=row.created_at,
        )


class BackupHookApproveRequest(BaseModel):
    """Request payload for approving an app's current manifest ``pre_backup_hook``."""

    model_config = ConfigDict(extra="forbid")

    expected_sha256: str
    reason: str = Field(..., min_length=1, max_length=256)

    @field_validator("expected_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _SHA256_RE.fullmatch(cleaned):
            raise ValueError("expected_sha256 must be a 64-character lowercase hex SHA-256 digest.")
        return cleaned

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason must not be blank.")
        return cleaned


class AppBackupHooksResponse(BaseModel):
    """Combined backup volume, manifest hook, active approval, and drift view."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    backup_volumes: list[BackupVolumeView]
    strategy: str | None = None
    pre_backup_hook: DeclaredPreBackupHookView | None = None
    hook_validation_error: str | None = None
    active_approval: BackupHookApprovalResponse | None = None
    drift_detected: bool = False
