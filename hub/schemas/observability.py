"""Pydantic v2 response schemas for M4 logs, telemetry, and system status APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class LogEntryResponse(BaseModel):
    """Single redacted log line returned by historical log reads."""

    model_config = ConfigDict(extra="forbid")

    id: str
    timestamp: str
    service: str
    container_id: str
    stream: Literal["stdout", "stderr"]
    message: str
    truncated: bool = False


class AppLogsResponse(BaseModel):
    """Bounded historical container logs response."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    service: str | None = None
    services: list[str]
    since: str | None = None
    tail: int
    truncated: bool
    last_event_id: str | None = None
    entries: list[LogEntryResponse]


class DiskMountMetric(BaseModel):
    """Filesystem usage summary using logical mount labels (no raw host paths)."""

    model_config = ConfigDict(extra="forbid")

    mount: str
    total_bytes: int
    used_bytes: int
    available_bytes: int
    used_percent: float
    same_fs_as_root: bool


class HostMemoryMetric(BaseModel):
    """Linux host RAM and swap counters in bytes."""

    model_config = ConfigDict(extra="forbid")

    total_bytes: int
    available_bytes: int
    used_bytes: int
    swap_total_bytes: int
    swap_used_bytes: int


class HostTelemetryResponse(BaseModel):
    """Host CPU, load, uptime, memory, and disk usage snapshot."""

    model_config = ConfigDict(extra="forbid")

    cpu_percent: float | None = None
    cpu_count: int
    load_avg: list[float]
    uptime_seconds: float | None = None
    memory: HostMemoryMetric
    disks: list[DiskMountMetric]


class DockerStatusResponse(BaseModel):
    """Docker daemon, Compose v2, and cgroup capability summary."""

    model_config = ConfigDict(extra="forbid")

    reachable: bool
    version: str | None = None
    api_version: str | None = None
    compose_available: bool = False
    compose_version: str | None = None
    cgroup_driver: str | None = None
    cgroup_version: str | None = None
    mem_limit_supported: bool | None = None
    swap_limit_supported: bool | None = None
    pids_limit_supported: bool | None = None


class CaddyStatusResponse(BaseModel):
    """Containerized hub-caddy reachability and uptime summary."""

    model_config = ConfigDict(extra="forbid")

    reachable: bool
    status: str | None = None
    uptime_seconds: float | None = None


class ContainersSummaryResponse(BaseModel):
    """Aggregate managed-container counts."""

    model_config = ConfigDict(extra="forbid")

    total: int
    running: int
    stopped: int
    unhealthy: int
    restarting: int


class MemoryBudgetResponse(BaseModel):
    """Host memory-budget tracking snapshot in megabytes."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["warn", "enforce"]
    reserve_mb: int
    total_mb: int
    allocatable_mb: int
    allocated_limits_mb: int
    available_mb: int


class TelemetryWarningResponse(BaseModel):
    """Stateless threshold/anomaly warning computed from current telemetry."""

    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Literal["warning", "critical"]
    target: str
    message: str


class ContainerMetricResponse(BaseModel):
    """Safe per-container runtime metric projection (zero Env/Cmd/Args/Source)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    service: str
    state: str
    health_status: str
    restart_count: int
    oom_killed: bool
    exit_code: int | None = None
    started_at: str | None = None
    uptime_seconds: float | None = None
    cpu_percent: float | None = None
    cpu_limit_cores: float | None = None
    mem_usage_bytes: int | None = None
    mem_limit_bytes: int | None = None
    mem_percent: float | None = None
    pids_current: int | None = None
    pids_limit: int | None = None
    net_rx_bytes: int = 0
    net_tx_bytes: int = 0


class AppTelemetrySummaryResponse(BaseModel):
    """Container telemetry grouped by managed application slug."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    containers: list[ContainerMetricResponse]


class BackupStatusSummaryResponse(BaseModel):
    """Cached SQLite backup status summary (zero live restic calls per poll)."""

    model_config = ConfigDict(extra="forbid")

    last_succeeded_at: datetime | None = None
    last_layer1_succeeded_at: datetime | None = None
    last_layer2_succeeded_at: datetime | None = None
    last_failed_at: datetime | None = None
    last_verified_at: datetime | None = None
    total_succeeded: int = 0
    failed_24h: int = 0
    scheduler_enabled: bool = False


class SystemStatusResponse(BaseModel):
    """System-wide host, Docker, Caddy, budget, and managed-app status."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["healthy", "degraded"]
    agent_reachable: bool
    collected_at: str
    host: HostTelemetryResponse | None = None
    docker: DockerStatusResponse
    caddy: CaddyStatusResponse
    containers_summary: ContainersSummaryResponse
    memory_budget: MemoryBudgetResponse
    apps: list[AppTelemetrySummaryResponse]
    warnings: list[TelemetryWarningResponse]
    backups: BackupStatusSummaryResponse | None = None


class AppMetricsResponse(BaseModel):
    """Per-application live container metrics and filtered anomaly warnings."""

    model_config = ConfigDict(extra="forbid")

    app_id: str
    collected_at: str
    containers: list[ContainerMetricResponse]
    warnings: list[TelemetryWarningResponse]
