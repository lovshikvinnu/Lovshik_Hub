"""Validated environment-based settings for Lovshik Hub."""

from __future__ import annotations

import ipaddress
import math
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Environment = Literal["production", "development"]

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRUE_VALUES = frozenset({"1", "true", "yes"})
_FALSE_VALUES = frozenset({"0", "false", "no"})
_STRICT_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_DOMAIN_SUFFIX_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_AGE_RECIPIENT_RE = re.compile(r"^age1[02-9ac-hj-np-z]+$")
_SHELL_META_RE = re.compile(r"[;&|`$><\r\n\x00'\"\\]")
_REMOTE_RESTIC_PREFIXES = ("s3:", "rclone:", "sftp:", "rest:", "gs:", "azure:")
_OCI_IMAGE_REF_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?::[0-9]{1,5})?(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?(?:@sha256:[0-9a-f]{64})?$"
)
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_S3_PREFIX_RE = re.compile(r"^[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._-]+)*$")
_S3_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")


def _parse_bool(raw: str, var_name: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"{var_name} must be a boolean ('true'/'false'), got {raw!r}.")


def _canonicalize_projects_root(raw: str | Path) -> Path:
    """Resolve HUB_PROJECTS_ROOT to an absolute canonical path.

    Note: T1 canonicalizes only the configured root directory path. Application
    directory verification and bind-mount containment checks belong to T6.
    """
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError("HUB_PROJECTS_ROOT must be a non-empty valid path.")
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        expanded = (_DEFAULT_REPO_ROOT / expanded).resolve(strict=False)
    return Path(os.path.realpath(expanded))


def _normalize_path_abs(raw: str | Path, var_name: str) -> Path:
    """Normalize a filesystem path with ``os.path.abspath`` without dereferencing symlinks."""
    if not isinstance(raw, (str, Path)):
        raise ValueError(f"{var_name} must be a filesystem path.")
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError(f"{var_name} must be a non-empty valid path.")
    if "://" in text:
        raise ValueError(f"{var_name} must be a filesystem path, not a URL.")
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        expanded = _DEFAULT_REPO_ROOT / expanded
    return Path(os.path.abspath(str(expanded)))


def _default_agent_socket_path(
    env: str,
    environ: Mapping[str, str] | None = None,
) -> Path:
    if env == "development":
        if environ is not None:
            xdg_raw = environ.get("XDG_RUNTIME_DIR", "").strip()
            if (
                xdg_raw
                and "\x00" not in xdg_raw
                and "://" not in xdg_raw
                and Path(xdg_raw).is_absolute()
            ):
                return Path(os.path.abspath(str(Path(xdg_raw) / "lovshik-hub" / "agent.sock")))
        return Path(os.path.abspath(str(_DEFAULT_REPO_ROOT / "data" / "run" / "agent.sock")))
    return Path("/run/lovshik-hub/agent.sock")


def _default_git_keys_dir(env: str) -> Path:
    if env == "development":
        return Path(os.path.abspath(str(Path("~/.lovshik-hub/git-keys").expanduser())))
    return Path("/etc/lovshik-hub/git-keys")


def _default_restic_password_file(env: str) -> Path:
    if env == "development":
        return Path(os.path.abspath(str(Path("~/.lovshik-hub/restic/password").expanduser())))
    return Path("/etc/lovshik-hub/restic/password")


def _paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _normalize_local_restic_repo(raw: str | Path) -> Path:
    if not isinstance(raw, (str, Path)):
        raise ValueError("HUB_RESTIC_REPOSITORY must be a local filesystem path.")
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError("HUB_RESTIC_REPOSITORY must be a non-empty valid path.")
    lower = text.lower()
    if "://" in lower or any(lower.startswith(prefix) for prefix in _REMOTE_RESTIC_PREFIXES):
        raise ValueError("HUB_RESTIC_REPOSITORY must be a local filesystem path (remote schemes are forbidden in M5).")
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        expanded = _DEFAULT_REPO_ROOT / expanded
    return Path(os.path.abspath(str(expanded)))


def _validate_strict_float(value: Any, var_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{var_name} must be a finite number, not a boolean.")
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{var_name} must be a finite number.")
        try:
            parsed = float(stripped)
        except ValueError as exc:
            raise ValueError(f"{var_name} must be a finite number, got {value!r}.") from exc
    elif isinstance(value, (int, float)):
        parsed = float(value)
    else:
        raise ValueError(f"{var_name} must be a finite number.")
    if not math.isfinite(parsed):
        raise ValueError(f"{var_name} must be finite (NaN and infinity are forbidden).")
    return parsed


def _validate_strict_int(value: Any, var_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{var_name} must be an integer, not a boolean.")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not _STRICT_INT_RE.match(stripped):
            raise ValueError(f"{var_name} must be an integer, got {value!r}.")
        return int(stripped)
    raise ValueError(f"{var_name} must be an integer.")


class Settings(BaseModel):
    """Immutable, validated control-plane configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    env: Environment = "production"
    database_url: str = "sqlite:///data/hub.db"
    projects_root: Path = Field(default_factory=lambda: _canonicalize_projects_root("projects"))
    cookie_name: str = "hub_session"
    cookie_httponly: Literal[True] = True
    cookie_samesite: Literal["lax"] = "lax"
    cookie_secure: bool = True
    session_absolute_hours: int = 12
    session_idle_minutes: int = Field(default=30, ge=1, le=720)

    # M2 execution agent & ingress settings (paths need not exist on disk at boot).
    agent_socket_path: Path = Field(default=Path("/run/lovshik-hub/agent.sock"))
    agent_connect_timeout_s: float = Field(default=2.0, gt=0.0, le=30.0)
    agent_allowed_peer_uid: int | None = Field(default=None, ge=0)
    agent_runtime_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(_DEFAULT_REPO_ROOT / "data" / "agent", "HUB_AGENT_RUNTIME_DIR")
    )
    git_keys_dir: Path = Field(default=Path("/etc/lovshik-hub/git-keys"))
    caddy_base_config_path: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "config" / "caddy" / "Caddyfile",
            "HUB_CADDY_BASE_CONFIG_PATH",
        )
    )
    caddy_snippets_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "config" / "caddy",
            "HUB_CADDY_SNIPPETS_DIR",
        )
    )
    caddy_http_port: int = Field(default=80, ge=1, le=65535)
    caddy_https_port: int = Field(default=443, ge=1, le=65535)
    ingress_domain_suffix: str = "localhost"
    retained_image_tags: int = Field(default=3, ge=1, le=10)
    deploy_health_timeout_max_s: int = Field(default=300, ge=10, le=1800)
    lifecycle_max_workers: int = Field(default=4, ge=1, le=16)
    allow_wildcard_port_bind: bool = False

    # M3 operator override ceilings, SOPS + age configuration, and UI serving flags.
    # SOPS/age and UI paths are NOT required to exist on disk at Settings construction time.
    # M4 lowers default max_memory_mb ceiling from 4096 -> 2048 MB (HQ Condition 2).
    max_memory_mb: int = Field(default=2048, ge=64, le=131072)
    max_cpus: float = Field(default=4.0, ge=0.1, le=128.0)

    # M4 runtime guardrails, host telemetry, and live log streaming settings.
    default_memory_mb: int = Field(default=512, ge=64, le=131072)
    allow_container_swap: bool = False
    default_cpus: float = Field(default=1.0, ge=0.1, le=128.0)
    default_pids_limit: int = Field(default=256, ge=16, le=65536)
    max_pids_limit: int = Field(default=1024, ge=16, le=65536)
    host_memory_reserve_mb: int = Field(default=1536, ge=256, le=65536)
    memory_budget_mode: Literal["warn", "enforce"] = "warn"
    restart_loop_threshold: int = Field(default=3, ge=1, le=100)
    telemetry_cache_ttl_s: float = Field(default=5.0, ge=0.5, le=60.0)
    log_max_concurrent_streams: int = Field(default=4, ge=1, le=16)
    log_stream_max_duration_s: int = Field(default=1800, ge=10, le=86400)
    log_stream_idle_timeout_s: int = Field(default=300, ge=10, le=3600)
    log_stream_heartbeat_s: float = Field(default=15.0, ge=1.0, le=60.0)
    sops_binary: str = "sops"
    sops_age_key_file: Path | None = None
    sops_age_recipients: tuple[str, ...] = ()
    sops_secrets_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "config" / "secrets",
            "HUB_SOPS_SECRETS_DIR",
        )
    )
    serve_ui: bool = False
    ui_dist_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "frontend" / "dist",
            "HUB_UI_DIST_DIR",
        )
    )

    # M5 backup & restore settings (local-only backend in M5; boot-resilient without restic on disk).
    backup_backend: Literal["local"] = "local"
    restic_repository: Path = Field(
        default_factory=lambda: _normalize_local_restic_repo(_DEFAULT_REPO_ROOT / "data" / "restic-repo")
    )
    restic_password_file: Path = Field(default=Path("/etc/lovshik-hub/restic/password"))
    backup_staging_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "data" / "backups" / "staging",
            "HUB_BACKUP_STAGING_DIR",
        )
    )
    backup_restore_drill_dir: Path = Field(
        default_factory=lambda: _normalize_path_abs(
            _DEFAULT_REPO_ROOT / "data" / "backups" / "restore-drills",
            "HUB_BACKUP_RESTORE_DRILL_DIR",
        )
    )
    backup_helper_image: str = "busybox:1.36"
    backup_hook_timeout_max_s: int = Field(default=120, ge=10, le=300)
    backup_hook_output_max_bytes: int = Field(default=65_536, ge=4_096, le=262_144)
    backup_scheduler_enabled: bool = False
    backup_scheduler_poll_s: int = Field(default=30, ge=5, le=300)
    backup_cmd_timeout_s: int = Field(default=1800, ge=60, le=7200)
    backup_min_free_bytes: int = Field(default=1_073_741_824, ge=67_108_864)

    # M7 S3-compatible offsite backup settings (boot-resilient; zero disk checks at init).
    s3_offsite_enabled: bool = False
    s3_endpoint_url: str | None = None
    s3_allow_insecure_http: bool = False
    s3_bucket: str | None = None
    s3_prefix: str = ""
    s3_region: str = "us-east-1"
    s3_credentials_file: Path | None = None
    s3_restic_password_file: Path | None = None
    s3_auto_copy: bool = False

    @model_validator(mode="before")
    @classmethod
    def _apply_env_dependent_defaults(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        updated = dict(data)
        raw_env = updated.get("env", "production")
        resolved_env = raw_env.strip().lower() if isinstance(raw_env, str) else raw_env
        if resolved_env in ("production", "development"):
            if "agent_socket_path" not in updated:
                updated["agent_socket_path"] = _default_agent_socket_path(resolved_env)
            if "git_keys_dir" not in updated:
                updated["git_keys_dir"] = _default_git_keys_dir(resolved_env)
            if "restic_password_file" not in updated:
                updated["restic_password_file"] = _default_restic_password_file(resolved_env)
        return updated

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or "\x00" in stripped:
            raise ValueError("HUB_DATABASE_URL must not be empty.")
        if not stripped.startswith("sqlite:///"):
            raise ValueError("HUB_DATABASE_URL must use the 'sqlite:///' scheme in M1.")
        return stripped

    @field_validator("projects_root", mode="before")
    @classmethod
    def _validate_projects_root(cls, value: str | Path) -> Path:
        return _canonicalize_projects_root(value)

    @field_validator("agent_socket_path", mode="before")
    @classmethod
    def _validate_agent_socket_path(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_AGENT_SOCKET_PATH")

    @field_validator("agent_runtime_dir", mode="before")
    @classmethod
    def _validate_agent_runtime_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_AGENT_RUNTIME_DIR")

    @field_validator("git_keys_dir", mode="before")
    @classmethod
    def _validate_git_keys_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_GIT_KEYS_DIR")

    @field_validator("caddy_base_config_path", mode="before")
    @classmethod
    def _validate_caddy_base_config_path(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_CADDY_BASE_CONFIG_PATH")

    @field_validator("caddy_snippets_dir", mode="before")
    @classmethod
    def _validate_caddy_snippets_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_CADDY_SNIPPETS_DIR")

    @field_validator("agent_connect_timeout_s", mode="before")
    @classmethod
    def _validate_agent_connect_timeout(cls, value: Any) -> float:
        return _validate_strict_float(value, "HUB_AGENT_CONNECT_TIMEOUT_S")

    @field_validator("agent_allowed_peer_uid", mode="before")
    @classmethod
    def _validate_agent_allowed_peer_uid(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _validate_strict_int(value, "HUB_AGENT_ALLOWED_PEER_UID")

    @field_validator("caddy_http_port", mode="before")
    @classmethod
    def _validate_caddy_http_port(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_CADDY_HTTP_PORT")

    @field_validator("caddy_https_port", mode="before")
    @classmethod
    def _validate_caddy_https_port(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_CADDY_HTTPS_PORT")

    @field_validator("retained_image_tags", mode="before")
    @classmethod
    def _validate_retained_image_tags(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_RETAINED_IMAGE_TAGS")

    @field_validator("deploy_health_timeout_max_s", mode="before")
    @classmethod
    def _validate_deploy_health_timeout_max_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_DEPLOY_HEALTH_TIMEOUT_MAX_S")

    @field_validator("lifecycle_max_workers", mode="before")
    @classmethod
    def _validate_lifecycle_max_workers(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_LIFECYCLE_MAX_WORKERS")

    @field_validator("max_memory_mb", mode="before")
    @classmethod
    def _validate_max_memory_mb(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_MAX_MEMORY_MB")

    @field_validator("max_cpus", mode="before")
    @classmethod
    def _validate_max_cpus(cls, value: Any) -> float:
        return _validate_strict_float(value, "HUB_MAX_CPUS")

    @field_validator("default_memory_mb", mode="before")
    @classmethod
    def _validate_default_memory_mb(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_DEFAULT_MEMORY_MB")

    @field_validator("allow_container_swap", mode="before")
    @classmethod
    def _validate_allow_container_swap(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_ALLOW_CONTAINER_SWAP")
        raise ValueError("HUB_ALLOW_CONTAINER_SWAP must be a boolean ('true'/'false').")

    @field_validator("default_cpus", mode="before")
    @classmethod
    def _validate_default_cpus(cls, value: Any) -> float:
        return _validate_strict_float(value, "HUB_DEFAULT_CPUS")

    @field_validator("default_pids_limit", mode="before")
    @classmethod
    def _validate_default_pids_limit(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_DEFAULT_PIDS_LIMIT")

    @field_validator("max_pids_limit", mode="before")
    @classmethod
    def _validate_max_pids_limit(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_MAX_PIDS_LIMIT")

    @field_validator("host_memory_reserve_mb", mode="before")
    @classmethod
    def _validate_host_memory_reserve_mb(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_HOST_MEMORY_RESERVE_MB")

    @field_validator("memory_budget_mode", mode="before")
    @classmethod
    def _validate_memory_budget_mode(cls, value: Any) -> str:
        if not isinstance(value, str) or value not in ("warn", "enforce"):
            raise ValueError("HUB_MEMORY_BUDGET_MODE must be 'warn' or 'enforce'.")
        return value

    @field_validator("restart_loop_threshold", mode="before")
    @classmethod
    def _validate_restart_loop_threshold(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_RESTART_LOOP_THRESHOLD")

    @field_validator("telemetry_cache_ttl_s", mode="before")
    @classmethod
    def _validate_telemetry_cache_ttl_s(cls, value: Any) -> float:
        return _validate_strict_float(value, "HUB_TELEMETRY_CACHE_TTL_S")

    @field_validator("log_max_concurrent_streams", mode="before")
    @classmethod
    def _validate_log_max_concurrent_streams(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_LOG_MAX_CONCURRENT_STREAMS")

    @field_validator("log_stream_max_duration_s", mode="before")
    @classmethod
    def _validate_log_stream_max_duration_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_LOG_STREAM_MAX_DURATION_S")

    @field_validator("log_stream_idle_timeout_s", mode="before")
    @classmethod
    def _validate_log_stream_idle_timeout_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_LOG_STREAM_IDLE_TIMEOUT_S")

    @field_validator("log_stream_heartbeat_s", mode="before")
    @classmethod
    def _validate_log_stream_heartbeat_s(cls, value: Any) -> float:
        return _validate_strict_float(value, "HUB_LOG_STREAM_HEARTBEAT_S")

    @field_validator("sops_binary", mode="before")
    @classmethod
    def _validate_sops_binary(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("HUB_SOPS_BINARY must be a non-empty string.")
        if not value or "\x00" in value:
            raise ValueError("HUB_SOPS_BINARY must be a non-empty string without NUL bytes.")
        if any(ch.isspace() for ch in value):
            raise ValueError("HUB_SOPS_BINARY must not contain whitespace.")
        if _SHELL_META_RE.search(value):
            raise ValueError("HUB_SOPS_BINARY must not contain shell metacharacters.")
        if "://" in value:
            raise ValueError("HUB_SOPS_BINARY must not be a URL.")
        return value

    @field_validator("sops_age_key_file", mode="before")
    @classmethod
    def _validate_sops_age_key_file(cls, value: Any) -> Path | None:
        if value is None:
            return None
        return _normalize_path_abs(value, "HUB_SOPS_AGE_KEY_FILE")

    @field_validator("sops_age_recipients", mode="before")
    @classmethod
    def _validate_sops_age_recipients(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("HUB_SOPS_AGE_RECIPIENTS must not contain NUL bytes.")
            raw_items = [item.strip() for item in value.split(",")] if value.strip() else []
        elif isinstance(value, (list, tuple)):
            raw_items = []
            for item in value:
                if not isinstance(item, str) or "\x00" in item:
                    raise ValueError("HUB_SOPS_AGE_RECIPIENTS entries must be valid age recipient strings.")
                raw_items.append(item.strip())
        else:
            raise ValueError("HUB_SOPS_AGE_RECIPIENTS must be a comma-separated string or sequence.")

        seen: set[str] = set()
        validated: list[str] = []
        for entry in raw_items:
            if not entry:
                raise ValueError("HUB_SOPS_AGE_RECIPIENTS must not contain empty entries.")
            if not _AGE_RECIPIENT_RE.fullmatch(entry) or len(entry) < 10:
                raise ValueError(
                    f"HUB_SOPS_AGE_RECIPIENTS contains an invalid age recipient: {entry!r}."
                )
            if entry in seen:
                raise ValueError(f"HUB_SOPS_AGE_RECIPIENTS contains duplicate recipient: {entry!r}.")
            seen.add(entry)
            validated.append(entry)
        return tuple(validated)

    @field_validator("sops_secrets_dir", mode="before")
    @classmethod
    def _validate_sops_secrets_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_SOPS_SECRETS_DIR")

    @field_validator("serve_ui", mode="before")
    @classmethod
    def _validate_serve_ui(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_SERVE_UI")
        raise ValueError("HUB_SERVE_UI must be a boolean ('true'/'false').")

    @field_validator("ui_dist_dir", mode="before")
    @classmethod
    def _validate_ui_dist_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_UI_DIST_DIR")

    @field_validator("backup_backend", mode="before")
    @classmethod
    def _validate_backup_backend(cls, value: Any) -> str:
        if not isinstance(value, str) or value != "local":
            raise ValueError("HUB_BACKUP_BACKEND must be 'local' in M5 (remote backends are not supported).")
        return value

    @field_validator("restic_repository", mode="before")
    @classmethod
    def _validate_restic_repository(cls, value: str | Path) -> Path:
        return _normalize_local_restic_repo(value)

    @field_validator("restic_password_file", mode="before")
    @classmethod
    def _validate_restic_password_file(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_RESTIC_PASSWORD_FILE")

    @field_validator("backup_staging_dir", mode="before")
    @classmethod
    def _validate_backup_staging_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_BACKUP_STAGING_DIR")

    @field_validator("backup_restore_drill_dir", mode="before")
    @classmethod
    def _validate_backup_restore_drill_dir(cls, value: str | Path) -> Path:
        return _normalize_path_abs(value, "HUB_BACKUP_RESTORE_DRILL_DIR")

    @field_validator("backup_helper_image", mode="before")
    @classmethod
    def _validate_backup_helper_image(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("HUB_BACKUP_HELPER_IMAGE must be a valid OCI image reference string.")
        if not value or len(value) > 255 or value.startswith("-"):
            raise ValueError("HUB_BACKUP_HELPER_IMAGE must be a non-empty image reference up to 255 chars.")
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("HUB_BACKUP_HELPER_IMAGE must not contain whitespace or control characters.")
        if not _OCI_IMAGE_REF_RE.fullmatch(value):
            raise ValueError(f"HUB_BACKUP_HELPER_IMAGE is not a valid OCI image reference: {value!r}.")
        return value

    @field_validator("backup_hook_timeout_max_s", mode="before")
    @classmethod
    def _validate_backup_hook_timeout_max_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_BACKUP_HOOK_TIMEOUT_MAX_S")

    @field_validator("backup_hook_output_max_bytes", mode="before")
    @classmethod
    def _validate_backup_hook_output_max_bytes(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_BACKUP_HOOK_OUTPUT_MAX_BYTES")

    @field_validator("backup_scheduler_enabled", mode="before")
    @classmethod
    def _validate_backup_scheduler_enabled(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_BACKUP_SCHEDULER_ENABLED")
        raise ValueError("HUB_BACKUP_SCHEDULER_ENABLED must be a boolean ('true'/'false').")

    @field_validator("backup_scheduler_poll_s", mode="before")
    @classmethod
    def _validate_backup_scheduler_poll_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_BACKUP_SCHEDULER_POLL_S")

    @field_validator("backup_cmd_timeout_s", mode="before")
    @classmethod
    def _validate_backup_cmd_timeout_s(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_BACKUP_CMD_TIMEOUT_S")

    @field_validator("backup_min_free_bytes", mode="before")
    @classmethod
    def _validate_backup_min_free_bytes(cls, value: Any) -> int:
        return _validate_strict_int(value, "HUB_BACKUP_MIN_FREE_BYTES")

    @field_validator("s3_offsite_enabled", mode="before")
    @classmethod
    def _validate_s3_offsite_enabled(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_S3_OFFSITE_ENABLED")
        raise ValueError("HUB_S3_OFFSITE_ENABLED must be a boolean ('true'/'false').")

    @field_validator("s3_allow_insecure_http", mode="before")
    @classmethod
    def _validate_s3_allow_insecure_http(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_S3_ALLOW_INSECURE_HTTP")
        raise ValueError("HUB_S3_ALLOW_INSECURE_HTTP must be a boolean ('true'/'false').")

    @field_validator("s3_auto_copy", mode="before")
    @classmethod
    def _validate_s3_auto_copy(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool(value, "HUB_S3_AUTO_COPY")
        raise ValueError("HUB_S3_AUTO_COPY must be a boolean ('true'/'false').")

    @field_validator("s3_endpoint_url", mode="before")
    @classmethod
    def _validate_s3_endpoint_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("HUB_S3_ENDPOINT_URL must be a URL string.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("HUB_S3_ENDPOINT_URL must not contain control characters.")
        cleaned = value.strip()
        if not cleaned:
            return None
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("HUB_S3_ENDPOINT_URL must not contain whitespace.")
        parsed = urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        if scheme not in ("https", "http"):
            raise ValueError("HUB_S3_ENDPOINT_URL must use https:// (or http:// in dev with opt-in).")
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError("HUB_S3_ENDPOINT_URL must not embed credentials.")
        if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
            raise ValueError("HUB_S3_ENDPOINT_URL must not contain query strings or fragments.")
        if not parsed.hostname:
            raise ValueError("HUB_S3_ENDPOINT_URL must include a valid hostname.")
        try:
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("HUB_S3_ENDPOINT_URL contains an invalid port.") from exc
        norm_path = parsed.path.rstrip("/")
        return f"{scheme}://{parsed.netloc}{norm_path}"

    @field_validator("s3_bucket", mode="before")
    @classmethod
    def _validate_s3_bucket(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("HUB_S3_BUCKET must be a valid bucket name string.")
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _S3_BUCKET_RE.fullmatch(cleaned) or ".." in cleaned:
            raise ValueError(f"HUB_S3_BUCKET is not a valid S3 bucket name: {cleaned!r}.")
        try:
            ipaddress.IPv4Address(cleaned)
        except ValueError:
            pass
        else:
            raise ValueError("HUB_S3_BUCKET must not be formatted as an IPv4 address.")
        return cleaned

    @field_validator("s3_prefix", mode="before")
    @classmethod
    def _validate_s3_prefix(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("HUB_S3_PREFIX must be a safe relative path string.")
        cleaned = value.strip()
        if not cleaned:
            return ""
        if cleaned.startswith("/") or cleaned.endswith("/") or "\\" in cleaned:
            raise ValueError("HUB_S3_PREFIX must not have leading/trailing slashes or backslashes.")
        if not _S3_PREFIX_RE.fullmatch(cleaned):
            raise ValueError(f"HUB_S3_PREFIX contains invalid characters: {cleaned!r}.")
        if any(seg in (".", "..") for seg in cleaned.split("/")):
            raise ValueError("HUB_S3_PREFIX must not contain '.' or '..' segments.")
        return cleaned

    @field_validator("s3_region", mode="before")
    @classmethod
    def _validate_s3_region(cls, value: Any) -> str:
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("HUB_S3_REGION must be a valid region string.")
        cleaned = value.strip().lower()
        if not _S3_REGION_RE.fullmatch(cleaned):
            raise ValueError(f"HUB_S3_REGION is invalid: {value!r}.")
        return cleaned

    @field_validator("s3_credentials_file", mode="before")
    @classmethod
    def _validate_s3_credentials_file(cls, value: Any) -> Path | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return _normalize_path_abs(value, "HUB_S3_CREDENTIALS_FILE")

    @field_validator("s3_restic_password_file", mode="before")
    @classmethod
    def _validate_s3_restic_password_file(cls, value: Any) -> Path | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return _normalize_path_abs(value, "HUB_S3_RESTIC_PASSWORD_FILE")

    @field_validator("ingress_domain_suffix", mode="before")
    @classmethod
    def _validate_ingress_domain_suffix(cls, value: Any) -> str:
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("HUB_INGRESS_DOMAIN_SUFFIX must be a valid DNS suffix string.")
        cleaned = value.strip().lower()
        if not cleaned or len(cleaned) > 253 or not _DOMAIN_SUFFIX_RE.match(cleaned):
            raise ValueError(
                f"HUB_INGRESS_DOMAIN_SUFFIX must be a valid DNS suffix, got {value!r}."
            )
        return cleaned

    @model_validator(mode="after")
    def _validate_security_policies(self) -> Settings:
        if self.env == "production" and not self.cookie_secure:
            raise ValueError(
                "Insecure session cookies (HUB_COOKIE_SECURE=false) are forbidden when HUB_ENV=production."
            )
        if self.caddy_http_port == self.caddy_https_port:
            raise ValueError(
                "HUB_CADDY_HTTP_PORT and HUB_CADDY_HTTPS_PORT must be different ports."
            )
        if self.env == "development" and self.allow_wildcard_port_bind:
            raise ValueError(
                "Wildcard port binding (HUB_ALLOW_WILDCARD_PORT_BIND=true) is forbidden when HUB_ENV=development."
            )
        if self.default_memory_mb > self.max_memory_mb:
            raise ValueError(
                "HUB_DEFAULT_MEMORY_MB must be less than or equal to HUB_MAX_MEMORY_MB."
            )
        if self.default_cpus > self.max_cpus:
            raise ValueError(
                "HUB_DEFAULT_CPUS must be less than or equal to HUB_MAX_CPUS."
            )
        if self.default_pids_limit > self.max_pids_limit:
            raise ValueError(
                "HUB_DEFAULT_PIDS_LIMIT must be less than or equal to HUB_MAX_PIDS_LIMIT."
            )
        repo_root_abs = Path(os.path.abspath(str(_DEFAULT_REPO_ROOT)))
        repo_root_real = Path(os.path.realpath(str(_DEFAULT_REPO_ROOT)))
        pw_abs = self.restic_password_file
        pw_real = Path(os.path.realpath(str(pw_abs)))
        if pw_abs.is_relative_to(repo_root_abs) or pw_real.is_relative_to(repo_root_real):
            raise ValueError(
                "HUB_RESTIC_PASSWORD_FILE must reside outside the repository root (config/, data/, and Git tree)."
            )
        if _paths_overlap(self.backup_staging_dir, self.backup_restore_drill_dir):
            raise ValueError(
                "HUB_BACKUP_STAGING_DIR and HUB_BACKUP_RESTORE_DRILL_DIR must not overlap."
            )
        if _paths_overlap(self.backup_staging_dir, self.restic_repository):
            raise ValueError(
                "HUB_BACKUP_STAGING_DIR and HUB_RESTIC_REPOSITORY must not overlap."
            )
        if _paths_overlap(self.backup_restore_drill_dir, self.restic_repository):
            raise ValueError(
                "HUB_BACKUP_RESTORE_DRILL_DIR and HUB_RESTIC_REPOSITORY must not overlap."
            )
        for other_label, other_path in (
            ("HUB_RESTIC_REPOSITORY", self.restic_repository),
            ("HUB_BACKUP_STAGING_DIR", self.backup_staging_dir),
            ("HUB_BACKUP_RESTORE_DRILL_DIR", self.backup_restore_drill_dir),
        ):
            if _paths_overlap(pw_abs, other_path) or _paths_overlap(pw_real, Path(os.path.realpath(str(other_path)))):
                raise ValueError(
                    f"HUB_RESTIC_PASSWORD_FILE must not overlap {other_label}."
                )
        if self.env == "production" and self.s3_allow_insecure_http:
            raise ValueError(
                "HUB_S3_ALLOW_INSECURE_HTTP=true is forbidden when HUB_ENV=production."
            )
        if self.s3_endpoint_url is not None and self.s3_endpoint_url.startswith("http://"):
            if not (self.env == "development" and self.s3_allow_insecure_http):
                raise ValueError(
                    "HTTP S3 endpoint requires HUB_ENV=development and HUB_S3_ALLOW_INSECURE_HTTP=true."
                )
        if self.s3_offsite_enabled:
            missing: list[str] = []
            if not self.s3_endpoint_url:
                missing.append("HUB_S3_ENDPOINT_URL")
            if not self.s3_bucket:
                missing.append("HUB_S3_BUCKET")
            if self.s3_credentials_file is None:
                missing.append("HUB_S3_CREDENTIALS_FILE")
            if missing:
                raise ValueError(
                    f"HUB_S3_OFFSITE_ENABLED=true requires: {', '.join(missing)}."
                )
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build validated Settings from environment variables."""
        source = os.environ if environ is None else environ

        kwargs: dict[str, object] = {}

        if "HUB_ENV" in source:
            kwargs["env"] = source["HUB_ENV"].strip().lower()
        if "HUB_DATABASE_URL" in source:
            kwargs["database_url"] = source["HUB_DATABASE_URL"]
        if "HUB_PROJECTS_ROOT" in source:
            kwargs["projects_root"] = source["HUB_PROJECTS_ROOT"]
        if "HUB_COOKIE_SECURE" in source:
            kwargs["cookie_secure"] = _parse_bool(source["HUB_COOKIE_SECURE"], "HUB_COOKIE_SECURE")
        if "HUB_SESSION_IDLE_MINUTES" in source:
            raw_idle = source["HUB_SESSION_IDLE_MINUTES"].strip()
            try:
                kwargs["session_idle_minutes"] = int(raw_idle)
            except ValueError as exc:
                raise ValueError(f"HUB_SESSION_IDLE_MINUTES must be an integer, got {raw_idle!r}.") from exc

        if "HUB_AGENT_SOCKET_PATH" in source:
            kwargs["agent_socket_path"] = source["HUB_AGENT_SOCKET_PATH"]
        else:
            resolved_env = str(kwargs.get("env", "production"))
            if resolved_env in ("production", "development"):
                kwargs["agent_socket_path"] = _default_agent_socket_path(resolved_env, source)

        if "HUB_AGENT_CONNECT_TIMEOUT_S" in source:
            kwargs["agent_connect_timeout_s"] = source["HUB_AGENT_CONNECT_TIMEOUT_S"]
        if "HUB_AGENT_ALLOWED_PEER_UID" in source:
            kwargs["agent_allowed_peer_uid"] = source["HUB_AGENT_ALLOWED_PEER_UID"]
        if "HUB_AGENT_RUNTIME_DIR" in source:
            kwargs["agent_runtime_dir"] = source["HUB_AGENT_RUNTIME_DIR"]
        if "HUB_GIT_KEYS_DIR" in source:
            kwargs["git_keys_dir"] = source["HUB_GIT_KEYS_DIR"]
        if "HUB_CADDY_BASE_CONFIG_PATH" in source:
            kwargs["caddy_base_config_path"] = source["HUB_CADDY_BASE_CONFIG_PATH"]
        if "HUB_CADDY_SNIPPETS_DIR" in source:
            kwargs["caddy_snippets_dir"] = source["HUB_CADDY_SNIPPETS_DIR"]
        if "HUB_CADDY_HTTP_PORT" in source:
            kwargs["caddy_http_port"] = source["HUB_CADDY_HTTP_PORT"]
        if "HUB_CADDY_HTTPS_PORT" in source:
            kwargs["caddy_https_port"] = source["HUB_CADDY_HTTPS_PORT"]
        if "HUB_INGRESS_DOMAIN_SUFFIX" in source:
            kwargs["ingress_domain_suffix"] = source["HUB_INGRESS_DOMAIN_SUFFIX"]
        if "HUB_RETAINED_IMAGE_TAGS" in source:
            kwargs["retained_image_tags"] = source["HUB_RETAINED_IMAGE_TAGS"]
        if "HUB_DEPLOY_HEALTH_TIMEOUT_MAX_S" in source:
            kwargs["deploy_health_timeout_max_s"] = source["HUB_DEPLOY_HEALTH_TIMEOUT_MAX_S"]
        if "HUB_LIFECYCLE_MAX_WORKERS" in source:
            kwargs["lifecycle_max_workers"] = source["HUB_LIFECYCLE_MAX_WORKERS"]
        if "HUB_ALLOW_WILDCARD_PORT_BIND" in source:
            kwargs["allow_wildcard_port_bind"] = _parse_bool(
                source["HUB_ALLOW_WILDCARD_PORT_BIND"],
                "HUB_ALLOW_WILDCARD_PORT_BIND",
            )
        if "HUB_MAX_MEMORY_MB" in source:
            kwargs["max_memory_mb"] = source["HUB_MAX_MEMORY_MB"]
        if "HUB_MAX_CPUS" in source:
            kwargs["max_cpus"] = source["HUB_MAX_CPUS"]
        if "HUB_SOPS_BINARY" in source:
            kwargs["sops_binary"] = source["HUB_SOPS_BINARY"]
        if "HUB_SOPS_AGE_KEY_FILE" in source:
            kwargs["sops_age_key_file"] = source["HUB_SOPS_AGE_KEY_FILE"]
        if "HUB_SOPS_AGE_RECIPIENTS" in source:
            kwargs["sops_age_recipients"] = source["HUB_SOPS_AGE_RECIPIENTS"]
        if "HUB_SOPS_SECRETS_DIR" in source:
            kwargs["sops_secrets_dir"] = source["HUB_SOPS_SECRETS_DIR"]
        if "HUB_SERVE_UI" in source:
            kwargs["serve_ui"] = _parse_bool(source["HUB_SERVE_UI"], "HUB_SERVE_UI")
        if "HUB_UI_DIST_DIR" in source:
            kwargs["ui_dist_dir"] = source["HUB_UI_DIST_DIR"]
        if "HUB_DEFAULT_MEMORY_MB" in source:
            kwargs["default_memory_mb"] = source["HUB_DEFAULT_MEMORY_MB"]
        if "HUB_ALLOW_CONTAINER_SWAP" in source:
            kwargs["allow_container_swap"] = _parse_bool(
                source["HUB_ALLOW_CONTAINER_SWAP"],
                "HUB_ALLOW_CONTAINER_SWAP",
            )
        if "HUB_DEFAULT_CPUS" in source:
            kwargs["default_cpus"] = source["HUB_DEFAULT_CPUS"]
        if "HUB_DEFAULT_PIDS_LIMIT" in source:
            kwargs["default_pids_limit"] = source["HUB_DEFAULT_PIDS_LIMIT"]
        if "HUB_MAX_PIDS_LIMIT" in source:
            kwargs["max_pids_limit"] = source["HUB_MAX_PIDS_LIMIT"]
        if "HUB_HOST_MEMORY_RESERVE_MB" in source:
            kwargs["host_memory_reserve_mb"] = source["HUB_HOST_MEMORY_RESERVE_MB"]
        if "HUB_MEMORY_BUDGET_MODE" in source:
            kwargs["memory_budget_mode"] = source["HUB_MEMORY_BUDGET_MODE"]
        if "HUB_RESTART_LOOP_THRESHOLD" in source:
            kwargs["restart_loop_threshold"] = source["HUB_RESTART_LOOP_THRESHOLD"]
        if "HUB_TELEMETRY_CACHE_TTL_S" in source:
            kwargs["telemetry_cache_ttl_s"] = source["HUB_TELEMETRY_CACHE_TTL_S"]
        if "HUB_LOG_MAX_CONCURRENT_STREAMS" in source:
            kwargs["log_max_concurrent_streams"] = source["HUB_LOG_MAX_CONCURRENT_STREAMS"]
        if "HUB_LOG_STREAM_MAX_DURATION_S" in source:
            kwargs["log_stream_max_duration_s"] = source["HUB_LOG_STREAM_MAX_DURATION_S"]
        if "HUB_LOG_STREAM_IDLE_TIMEOUT_S" in source:
            kwargs["log_stream_idle_timeout_s"] = source["HUB_LOG_STREAM_IDLE_TIMEOUT_S"]
        if "HUB_LOG_STREAM_HEARTBEAT_S" in source:
            kwargs["log_stream_heartbeat_s"] = source["HUB_LOG_STREAM_HEARTBEAT_S"]
        if "HUB_BACKUP_BACKEND" in source:
            kwargs["backup_backend"] = source["HUB_BACKUP_BACKEND"]
        if "HUB_RESTIC_REPOSITORY" in source:
            kwargs["restic_repository"] = source["HUB_RESTIC_REPOSITORY"]
        if "HUB_RESTIC_PASSWORD_FILE" in source:
            kwargs["restic_password_file"] = source["HUB_RESTIC_PASSWORD_FILE"]
        if "HUB_BACKUP_STAGING_DIR" in source:
            kwargs["backup_staging_dir"] = source["HUB_BACKUP_STAGING_DIR"]
        if "HUB_BACKUP_RESTORE_DRILL_DIR" in source:
            kwargs["backup_restore_drill_dir"] = source["HUB_BACKUP_RESTORE_DRILL_DIR"]
        if "HUB_BACKUP_HELPER_IMAGE" in source:
            kwargs["backup_helper_image"] = source["HUB_BACKUP_HELPER_IMAGE"]
        if "HUB_BACKUP_HOOK_TIMEOUT_MAX_S" in source:
            kwargs["backup_hook_timeout_max_s"] = source["HUB_BACKUP_HOOK_TIMEOUT_MAX_S"]
        if "HUB_BACKUP_HOOK_OUTPUT_MAX_BYTES" in source:
            kwargs["backup_hook_output_max_bytes"] = source["HUB_BACKUP_HOOK_OUTPUT_MAX_BYTES"]
        if "HUB_BACKUP_SCHEDULER_ENABLED" in source:
            kwargs["backup_scheduler_enabled"] = _parse_bool(
                source["HUB_BACKUP_SCHEDULER_ENABLED"],
                "HUB_BACKUP_SCHEDULER_ENABLED",
            )
        if "HUB_BACKUP_SCHEDULER_POLL_S" in source:
            kwargs["backup_scheduler_poll_s"] = source["HUB_BACKUP_SCHEDULER_POLL_S"]
        if "HUB_BACKUP_CMD_TIMEOUT_S" in source:
            kwargs["backup_cmd_timeout_s"] = source["HUB_BACKUP_CMD_TIMEOUT_S"]
        if "HUB_BACKUP_MIN_FREE_BYTES" in source:
            kwargs["backup_min_free_bytes"] = source["HUB_BACKUP_MIN_FREE_BYTES"]
        if "HUB_S3_OFFSITE_ENABLED" in source:
            kwargs["s3_offsite_enabled"] = _parse_bool(
                source["HUB_S3_OFFSITE_ENABLED"],
                "HUB_S3_OFFSITE_ENABLED",
            )
        if "HUB_S3_ENDPOINT_URL" in source:
            kwargs["s3_endpoint_url"] = source["HUB_S3_ENDPOINT_URL"]
        if "HUB_S3_ALLOW_INSECURE_HTTP" in source:
            kwargs["s3_allow_insecure_http"] = _parse_bool(
                source["HUB_S3_ALLOW_INSECURE_HTTP"],
                "HUB_S3_ALLOW_INSECURE_HTTP",
            )
        if "HUB_S3_BUCKET" in source:
            kwargs["s3_bucket"] = source["HUB_S3_BUCKET"]
        if "HUB_S3_PREFIX" in source:
            kwargs["s3_prefix"] = source["HUB_S3_PREFIX"]
        if "HUB_S3_REGION" in source:
            kwargs["s3_region"] = source["HUB_S3_REGION"]
        if "HUB_S3_CREDENTIALS_FILE" in source:
            kwargs["s3_credentials_file"] = source["HUB_S3_CREDENTIALS_FILE"]
        if "HUB_S3_RESTIC_PASSWORD_FILE" in source:
            kwargs["s3_restic_password_file"] = source["HUB_S3_RESTIC_PASSWORD_FILE"]
        if "HUB_S3_AUTO_COPY" in source:
            kwargs["s3_auto_copy"] = _parse_bool(
                source["HUB_S3_AUTO_COPY"],
                "HUB_S3_AUTO_COPY",
            )

        return cls(**kwargs)


def get_settings() -> Settings:
    """Return validated settings from the current process environment."""
    return Settings.from_env()
