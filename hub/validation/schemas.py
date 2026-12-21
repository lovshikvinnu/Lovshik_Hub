"""Strict Pydantic v2 schemas and normalized models for hub-app.yaml v1.0."""

from __future__ import annotations

import math
import re
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from hub.validation.paths import validate_compose_file_reference
from hub.validation.secrets import detect_literal_secret_issue

SUPPORTED_SCHEMA_VERSION = "1.0"
_SCHEMA_VERSION_RE = re.compile(r"^\d+\.\d+$")
_APP_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}[a-z0-9]$")
_SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_PORT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_SUBDOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VOLUME_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_OCI_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_OCI_IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/:+-]{0,510}$")

RESERVED_APP_IDS = frozenset({"hub", "caddy", "agent", "system", "admin", "api"})

_FORBIDDEN_HOOK_BINARIES = frozenset(
    {
        "sh",
        "bash",
        "rbash",
        "ash",
        "zsh",
        "dash",
        "ksh",
        "rksh",
        "mksh",
        "pdksh",
        "csh",
        "tcsh",
        "fish",
        "posh",
        "xonsh",
        "nu",
        "nushell",
        "elvish",
        "busybox",
        "cmd",
        "powershell",
        "pwsh",
        "env",
        "sudo",
        "su",
        "doas",
        "runuser",
        "setpriv",
        "chroot",
        "unshare",
        "docker",
        "podman",
        "nsenter",
    }
)
_SHELL_META_TOKENS = (";", "&", "|", "`", "$(", "${", ">", "<", "\n", "\r", "\x00")


def _require_strict_str(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Value must be a string.")
    if "\x00" in value:
        raise ValueError("Value must not contain NUL bytes.")
    return value


def _require_nonempty_str(value: Any) -> str:
    text = _require_strict_str(value).strip()
    if not text:
        raise ValueError("Value must not be empty.")
    return text


def _require_strict_bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("Value must be a boolean.")
    return value


def _require_strict_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Value must be an integer.")
    return value


def _require_positive_finite_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Value must be a finite positive number.")
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError("Value must be a finite positive number.")
    return num


def _require_env_scalar(value: Any) -> str | int | float | bool:
    if isinstance(value, (str, bool, int)):
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Environment value must not contain NUL bytes.")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Environment value must be a finite number.")
        return value
    raise ValueError("Environment default values must be non-null scalar strings, numbers, or booleans.")


def _require_port_int(value: Any) -> int:
    port = _require_strict_int(value)
    if port < 1 or port > 65535:
        raise ValueError("Port must be between 1 and 65535.")
    return port


StrictStr = Annotated[str, BeforeValidator(_require_strict_str)]
NonEmptyStr = Annotated[str, BeforeValidator(_require_nonempty_str)]
StrictBool = Annotated[bool, BeforeValidator(_require_strict_bool)]
StrictInt = Annotated[int, BeforeValidator(_require_strict_int)]
PortInt = Annotated[int, BeforeValidator(_require_port_int)]
PositiveFloat = Annotated[float, BeforeValidator(_require_positive_finite_number)]
EnvScalar = Annotated[str | int | float | bool, BeforeValidator(_require_env_scalar)]


class BackupStrategy(StrEnum):
    """Allowed M1 backup strategy identifiers."""

    VOLUME_ONLY = "volume_only"
    HOOK_PLUS_VOLUME = "hook_plus_volume"
    NONE = "none"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GitSourceSchema(_StrictModel):
    """Git repository application source contract."""

    type: Literal["git"]
    repository_url: NonEmptyStr
    default_ref: NonEmptyStr

    @model_validator(mode="after")
    def _validate_git_source(self) -> GitSourceSchema:
        if len(self.repository_url) > 512:
            raise ValueError("Git repository_url must be at most 512 characters.")
        if any(ch.isspace() for ch in self.repository_url):
            raise ValueError("Git repository_url must not contain whitespace.")
        if self.repository_url.startswith("/") or self.repository_url.startswith("."):
            raise ValueError("Local filesystem repository paths are not allowed.")

        parsed = urlsplit(self.repository_url)
        if parsed.scheme.lower() not in {"https", "ssh"}:
            raise ValueError("Git repository_url must use 'https://' or 'ssh://'.")
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise ValueError("Embedded credentials in Git repository_url are not allowed.")
        if not parsed.hostname:
            raise ValueError("Git repository_url must include a valid host.")
        if not parsed.path or parsed.path == "/":
            raise ValueError("Git repository_url must include a repository path.")

        if len(self.default_ref) > 128:
            raise ValueError("Git default_ref must be at most 128 characters.")
        if any(ch.isspace() or ord(ch) < 32 for ch in self.default_ref):
            raise ValueError("Git default_ref must not contain whitespace or control characters.")
        if self.default_ref.startswith("-"):
            raise ValueError("Git default_ref must not start with '-'.")
        return self


class OciSourceSchema(_StrictModel):
    """OCI image application source contract requiring an immutable digest."""

    type: Literal["oci"]
    image: NonEmptyStr
    digest: NonEmptyStr

    @model_validator(mode="after")
    def _validate_oci_source(self) -> OciSourceSchema:
        if len(self.image) > 512:
            raise ValueError("OCI image reference must be at most 512 characters.")
        if any(ch.isspace() or ord(ch) < 32 for ch in self.image):
            raise ValueError("OCI image must not contain whitespace or control characters.")
        if "://" in self.image or "@" in self.image:
            raise ValueError(
                "OCI image must be a repository reference without URL scheme, credentials, or '@digest'."
            )
        if not _OCI_IMAGE_RE.match(self.image):
            raise ValueError("OCI image contains invalid characters.")

        last_segment = self.image.rsplit("/", maxsplit=1)[-1]
        if ":" in last_segment:
            raise ValueError(
                "Mutable tag references are not allowed in OCI image; specify an untagged image and immutable sha256 digest."
            )

        if not _OCI_DIGEST_RE.match(self.digest):
            raise ValueError("OCI digest must match 'sha256:<64 lowercase hex characters>'.")
        return self


class AppSchema(_StrictModel):
    """Application identity and source metadata."""

    id: NonEmptyStr
    name: NonEmptyStr
    description: StrictStr | None = None
    source: GitSourceSchema | OciSourceSchema = Field(discriminator="type")

    @model_validator(mode="after")
    def _validate_identity(self) -> AppSchema:
        if not _APP_ID_RE.match(self.id):
            raise ValueError(
                "app.id must be 3-32 lowercase alphanumeric/hyphen characters starting with a letter and ending with an alphanumeric character."
            )
        if self.id in RESERVED_APP_IDS:
            raise ValueError(f"app.id '{self.id}' is reserved and cannot be used.")
        if len(self.name) > 120:
            raise ValueError("app.name must be at most 120 characters.")
        return self


class RuntimePortSchema(_StrictModel):
    """Explicit TCP/UDP port declaration (exposure requires separate owner approval)."""

    name: NonEmptyStr
    service: NonEmptyStr
    container_port: PortInt
    protocol: Literal["tcp", "udp"]
    host_expose_requested: StrictBool = False

    @model_validator(mode="after")
    def _validate_names(self) -> RuntimePortSchema:
        if not _PORT_NAME_RE.match(self.name):
            raise ValueError("Port declaration name contains invalid characters.")
        if not _SERVICE_NAME_RE.match(self.service):
            raise ValueError("Port declaration service contains invalid characters.")
        return self


class ResourcesSchema(_StrictModel):
    """Optional M1 resource hints (upper ceilings deferred to M4)."""

    memory_mb: PositiveFloat | None = None
    cpus: PositiveFloat | None = None


class RuntimeSchema(_StrictModel):
    """Runtime execution contract."""

    compose_file: NonEmptyStr
    entrypoint_service: NonEmptyStr
    internal_port: PortInt
    ports: list[RuntimePortSchema] = Field(default_factory=list)
    resources: ResourcesSchema | None = None

    @model_validator(mode="after")
    def _validate_runtime(self) -> RuntimeSchema:
        normalized_compose = validate_compose_file_reference(self.compose_file)
        object.__setattr__(self, "compose_file", normalized_compose)
        if not _SERVICE_NAME_RE.match(self.entrypoint_service):
            raise ValueError("runtime.entrypoint_service contains invalid characters.")

        seen_names: set[str] = set()
        seen_tuples: set[tuple[str, int, str]] = set()
        for entry in self.ports:
            if entry.name in seen_names:
                raise ValueError(f"Duplicate runtime port declaration name '{entry.name}'.")
            seen_names.add(entry.name)
            key = (entry.service, entry.container_port, entry.protocol)
            if key in seen_tuples:
                raise ValueError(
                    f"Duplicate runtime port declaration for {entry.service}:{entry.container_port}/{entry.protocol}."
                )
            seen_tuples.add(key)
        return self


class RoutingSchema(_StrictModel):
    """Optional Caddy ingress intent metadata (activation rejected in M1)."""

    enabled: StrictBool = False
    subdomain: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_routing(self) -> RoutingSchema:
        if self.enabled:
            raise ValueError(
                "routing.enabled must be false in M1; automatic or registration-time routing activation is prohibited."
            )
        if self.subdomain is not None:
            if len(self.subdomain) > 63 or not _SUBDOMAIN_RE.match(self.subdomain):
                raise ValueError(
                    "routing.subdomain must be a valid 1-63 character lowercase DNS label."
                )
            if self.subdomain in RESERVED_APP_IDS:
                raise ValueError(f"routing.subdomain '{self.subdomain}' is reserved.")
        return self


class HealthcheckSchema(_StrictModel):
    """Required HTTP readiness/liveness contract."""

    path: NonEmptyStr
    interval_seconds: StrictInt
    timeout_seconds: StrictInt
    retries: StrictInt
    start_period_seconds: StrictInt

    @model_validator(mode="after")
    def _validate_healthcheck(self) -> HealthcheckSchema:
        if not self.path.startswith("/"):
            raise ValueError("healthcheck.path must start with '/'.")
        if len(self.path) > 256 or any(ch.isspace() or ord(ch) < 32 for ch in self.path):
            raise ValueError("healthcheck.path must not contain whitespace or control characters.")
        if "#" in self.path or ".." in self.path.split("/"):
            raise ValueError("healthcheck.path must not contain fragments or '..' traversal.")
        if self.interval_seconds <= 0:
            raise ValueError("healthcheck.interval_seconds must be greater than 0.")
        if self.timeout_seconds <= 0:
            raise ValueError("healthcheck.timeout_seconds must be greater than 0.")
        if self.retries < 1:
            raise ValueError("healthcheck.retries must be at least 1.")
        if self.start_period_seconds < 0:
            raise ValueError("healthcheck.start_period_seconds must be 0 or greater.")
        if self.timeout_seconds >= self.interval_seconds:
            raise ValueError(
                "healthcheck.timeout_seconds must be strictly less than healthcheck.interval_seconds."
            )
        return self


class RequiredSecretSchema(_StrictModel):
    """Required secret key declaration (name + optional description only)."""

    name: NonEmptyStr
    description: StrictStr | None = None

    @model_validator(mode="after")
    def _validate_secret_name(self) -> RequiredSecretSchema:
        if not _ENV_KEY_RE.match(self.name):
            raise ValueError("Required secret name must be a valid environment variable identifier.")
        return self


class EnvSchema(_StrictModel):
    """Non-secret environment defaults and required secret declarations."""

    defaults: dict[StrictStr, EnvScalar] = Field(default_factory=dict)
    required_secrets: list[RequiredSecretSchema] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_env(self) -> EnvSchema:
        for key, value in self.defaults.items():
            if not isinstance(key, str) or not _ENV_KEY_RE.match(key):
                raise ValueError("Environment default keys must be valid environment variable identifiers.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"Environment default '{key}' must not be NaN or infinity.")
            secret_issue = detect_literal_secret_issue(key, value, allow_compose_var_ref=False)
            if secret_issue is not None:
                raise ValueError(secret_issue)

        seen_secrets: set[str] = set()
        for item in self.required_secrets:
            if item.name in seen_secrets:
                raise ValueError(f"Duplicate required secret declaration '{item.name}'.")
            seen_secrets.add(item.name)
            if item.name in self.defaults:
                raise ValueError(
                    f"Secret key '{item.name}' must not also appear in env.defaults."
                )
        return self


class StorageVolumeSchema(_StrictModel):
    """Declared persistent named volume metadata."""

    volume: NonEmptyStr
    mount_path: NonEmptyStr
    backup: StrictBool

    @model_validator(mode="after")
    def _validate_storage(self) -> StorageVolumeSchema:
        if not _VOLUME_NAME_RE.match(self.volume):
            raise ValueError("storage[].volume must be a valid Docker volume identifier.")
        if not self.mount_path.startswith("/") or any(
            ch.isspace() or ord(ch) < 32 for ch in self.mount_path
        ):
            raise ValueError("storage[].mount_path must be an absolute container path.")
        if ".." in self.mount_path.split("/"):
            raise ValueError("storage[].mount_path must not contain '..' segments.")
        return self


class PreBackupHookSchema(_StrictModel):
    """Static container-scoped pre-backup hook structure (M5 execution only)."""

    service: NonEmptyStr
    command: list[NonEmptyStr]

    @model_validator(mode="after")
    def _validate_hook(self) -> PreBackupHookSchema:
        if not _SERVICE_NAME_RE.match(self.service):
            raise ValueError("backup.pre_backup_hook.service contains invalid characters.")
        if not self.command:
            raise ValueError("backup.pre_backup_hook.command must be a non-empty argument list.")

        raw_executable = self.command[0]
        if "\\" in raw_executable or ".." in raw_executable.split("/"):
            raise ValueError(
                "Backslashes and parent directory traversal are forbidden in backup.pre_backup_hook.command."
            )

        executable = raw_executable.replace("\\", "/").rsplit("/", maxsplit=1)[-1].lower()
        executable_stem = executable.removesuffix(".exe")
        if executable in _FORBIDDEN_HOOK_BINARIES or executable_stem in _FORBIDDEN_HOOK_BINARIES:
            raise ValueError(
                "Shell wrappers and privileged host utilities are forbidden in backup.pre_backup_hook.command."
            )

        for arg in self.command:
            if any(token in arg for token in _SHELL_META_TOKENS):
                raise ValueError(
                    "Shell metacharacters are forbidden in backup.pre_backup_hook.command."
                )
        return self


class BackupSchema(_StrictModel):
    """Optional backup configuration contract."""

    strategy: BackupStrategy
    pre_backup_hook: PreBackupHookSchema | None = None

    @model_validator(mode="after")
    def _validate_backup(self) -> BackupSchema:
        if self.strategy == BackupStrategy.HOOK_PLUS_VOLUME and self.pre_backup_hook is None:
            raise ValueError(
                "backup.pre_backup_hook is required when backup.strategy is 'hook_plus_volume'."
            )
        if self.strategy != BackupStrategy.HOOK_PLUS_VOLUME and self.pre_backup_hook is not None:
            raise ValueError(
                "backup.pre_backup_hook is only permitted when backup.strategy is 'hook_plus_volume'."
            )
        return self


class ManifestSchema(_StrictModel):
    """Top-level hub-app.yaml contract (schema_version 1.0)."""

    schema_version: StrictStr
    app: AppSchema
    runtime: RuntimeSchema
    routing: RoutingSchema | None = None
    healthcheck: HealthcheckSchema
    env: EnvSchema | None = None
    storage: list[StorageVolumeSchema] = Field(default_factory=list)
    backup: BackupSchema | None = None

    @model_validator(mode="after")
    def _validate_manifest_cross_fields(self) -> ManifestSchema:
        if not _SCHEMA_VERSION_RE.match(self.schema_version):
            raise ValueError("schema_version must be a 'MAJOR.MINOR' string (e.g. '1.0').")
        if self.schema_version != SUPPORTED_SCHEMA_VERSION:
            raise ValueError(f"Unsupported manifest schema_version '{self.schema_version}'.")

        seen_volumes: set[str] = set()
        seen_mounts: set[str] = set()
        for vol in self.storage:
            if vol.volume in seen_volumes:
                raise ValueError(f"Duplicate storage volume declaration '{vol.volume}'.")
            if vol.mount_path in seen_mounts:
                raise ValueError(f"Duplicate storage mount_path '{vol.mount_path}'.")
            seen_volumes.add(vol.volume)
            seen_mounts.add(vol.mount_path)
        return self


def is_valid_schema_version_format(value: str) -> bool:
    """Return True when value matches MAJOR.MINOR format."""
    return bool(_SCHEMA_VERSION_RE.match(value))
