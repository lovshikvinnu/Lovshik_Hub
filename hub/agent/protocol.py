"""Framed JSON-RPC Unix socket IPC protocol for Lovshik Hub <-> execution agent.

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
``hub.api.*``, or ``docker``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
import ipaddress
import json
import math
import re
import socket
import struct
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hub.agent.secrets_provider import (
    validate_secret_key_name,
    validate_secrets_map,
)

PROTOCOL_VERSION = "1.0"
MAX_REQUEST_BYTES = 1_048_576  # 1 MiB
MAX_RESPONSE_BYTES = 4_194_304  # 4 MiB
MAX_STREAM_FRAME_BYTES = 65_536  # 64 KiB
FRAME_HEADER_STRUCT = struct.Struct("!I")

_RFC3339_UTC_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|\+00:00)"
)

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_OP_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_APP_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")
_OCI_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_SERVICE_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_LOG_SIZE_RE = re.compile(r"[1-9][0-9]*[kmgKMG]?")
_LOG_FILE_RE = re.compile(r"[1-9][0-9]*")
_DNS_LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_DNS_SUFFIX_RE = re.compile(
    r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*"
)
_HEALTH_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]{0,127}")
RESERVED_SUBDOMAINS = frozenset({"hub", "caddy", "agent", "system", "admin", "api"})

REDACTED_VALUE = "[REDACTED]"
UNSUPPORTED_VALUE = "[UNSUPPORTED]"
TRUNCATED_VALUE = "[TRUNCATED]"
_MAX_METADATA_DEPTH = 16

_SENSITIVE_EXACT_KEYS = frozenset(
    {
        "api_hash",
        "api_key_hash",
        "api_token_hash",
        "auth",
        "auth_hash",
        "authorization",
        "bearer",
        "container_env",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "csrf",
        "database_url",
        "dsn",
        "env",
        "env_contents",
        "env_vars",
        "environ",
        "environment",
        "environment_variables",
        "exc_info",
        "jwt",
        "pass",
        "passwd",
        "passphrase",
        "password",
        "private_key",
        "process_env",
        "proxy_authorization",
        "pwd",
        "pwd_hash",
        "secret",
        "session_digest",
        "session_hash",
        "session_id",
        "session_key",
        "session_token_hash",
        "set_cookie",
        "stack_trace",
        "stacktrace",
        "token",
        "traceback",
    }
)
_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "passphrase",
    "pwd_hash",
    "secret",
    "token",
    "csrf",
    "credential",
    "session_hash",
    "session_token_hash",
    "session_digest",
    "session_key",
    "api_hash",
    "api_token_hash",
    "api_key_hash",
    "auth_hash",
    "private_key",
    "signing_key",
    "age_key",
    "ssh_key",
    "encryption_key",
    "master_key",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "database_url",
    "connection_string",
    "traceback",
    "stacktrace",
    "stack_trace",
)
_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"AGE-SECRET-KEY-1[0-9A-Za-z]+"),
    re.compile(r"\$(?:argon2(?:id|i|d)|2[aby])\$"),
    re.compile(r"(?:^|\s)(?:Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(?:^|\s)(?:Set-)?Cookie\s*:\s*\S+", re.IGNORECASE),
    re.compile(r"(?:^|[\s;])hub_session=\S+"),
    re.compile(r"(?:^|\s)(?:X-CSRF-Token|Authorization)\s*:\s*\S+", re.IGNORECASE),
    re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b(?:sqlite|postgresql|postgres|mysql|mariadb|redis|amqp)(?:\+[a-z0-9]+)?://", re.IGNORECASE),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
    re.compile(r"Traceback \(most recent call last\):"),
    re.compile(r"\bfile:///", re.IGNORECASE),
    re.compile(r"(?:^|[\s'\"=])(?:[A-Za-z]:\\|\\\\[A-Za-z0-9_.-]+\\)"),
    re.compile(r"(?:^|[\s'\"=])/(?:home|Users|root|etc|var|tmp|opt|usr|mnt|proc|sys)/[^\s'\"]*"),
)


def is_valid_request_id(value: object) -> bool:
    """Return True if ``value`` is a safe, NUL-free request ID matching the protocol pattern."""
    return isinstance(value, str) and "\x00" not in value and bool(_REQUEST_ID_RE.fullmatch(value))


def _normalize_key(key: str) -> str:
    with_boundaries = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key.strip())
    return re.sub(r"[^a-z0-9]+", "_", with_boundaries.lower()).strip("_")


def _is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if normalized in _SENSITIVE_EXACT_KEYS:
        return True
    tokens = set(normalized.split("_"))
    if tokens & {"password", "passwd", "pwd", "secret", "token", "csrf", "cookie", "cookies", "environ", "traceback"}:
        return True
    return any(fragment in normalized for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _sanitize_value(value: Any, *, depth: int, active_ids: set[int]) -> Any:
    if depth > _MAX_METADATA_DEPTH:
        return TRUNCATED_VALUE
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else UNSUPPORTED_VALUE
    if isinstance(value, str):
        for pattern in _SENSITIVE_VALUE_PATTERNS:
            if pattern.search(value):
                return REDACTED_VALUE
        return value
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in active_ids:
            return TRUNCATED_VALUE
        active_ids.add(obj_id)
        try:
            out: dict[str, Any] = {}
            for k, v in value.items():
                if not isinstance(k, str):
                    raise ValueError("error detail keys must be strings.")
                out[k] = (
                    REDACTED_VALUE
                    if _is_sensitive_key(k)
                    else _sanitize_value(v, depth=depth + 1, active_ids=active_ids)
                )
            return out
        finally:
            active_ids.remove(obj_id)
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in active_ids:
            return TRUNCATED_VALUE
        active_ids.add(obj_id)
        try:
            return [_sanitize_value(item, depth=depth + 1, active_ids=active_ids) for item in value]
        finally:
            active_ids.remove(obj_id)
    return UNSUPPORTED_VALUE


def _sanitize_error_details(details: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize error metadata without importing ``hub.audit`` (avoids pulling in FastAPI/DB)."""
    result = _sanitize_value(details, depth=0, active_ids=set())
    assert isinstance(result, dict)
    return result


class ProtocolError(ValueError):
    """Raised when an IPC frame or JSON payload violates the protocol contract."""


class AgentOp(StrEnum):
    """Supported and reserved execution-agent IPC operations."""

    PING = "ping"
    INSPECT_STACK = "inspect_stack"
    DEPLOY_STACK = "deploy_stack"
    STOP_STACK = "stop_stack"
    SYNC_CADDY_ROUTE = "sync_caddy_route"
    PURGE_STACK = "purge_stack"
    LIST_SECRET_KEYS = "list_secret_keys"
    UPSERT_SECRETS = "upsert_secrets"
    DELETE_SECRET = "delete_secret"
    READ_LOGS = "read_logs"
    STREAM_LOGS = "stream_logs"
    GET_TELEMETRY = "get_telemetry"
    GET_BACKUP_REPO_STATUS = "get_backup_repo_status"
    INIT_BACKUP_REPO = "init_backup_repo"
    RUN_PRE_BACKUP_HOOK = "run_pre_backup_hook"
    RUN_BACKUP = "run_backup"
    PRUNE_BACKUPS = "prune_backups"
    CHECK_BACKUP_REPO = "check_backup_repo"
    RESTORE_BACKUP = "restore_backup"
    SYNC_BACKUP_OFFSITE = "sync_backup_offsite"


class AgentErrorCode(StrEnum):
    """Machine-readable error codes returned by the execution agent."""

    INVALID_REQUEST = "INVALID_REQUEST"
    UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
    LOCK_HELD = "LOCK_HELD"
    SECURITY_VIOLATION = "SECURITY_VIOLATION"
    COMPOSE_POLICY_VIOLATION = "COMPOSE_POLICY_VIOLATION"
    BIND_MOUNT_ESCAPE = "BIND_MOUNT_ESCAPE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    MISSING_REQUIRED_SECRETS = "MISSING_REQUIRED_SECRETS"
    ROUTE_CONFLICT = "ROUTE_CONFLICT"
    GIT_FAILED = "GIT_FAILED"
    OCI_PULL_FAILED = "OCI_PULL_FAILED"
    BUILD_FAILED = "BUILD_FAILED"
    COMPOSE_FAILED = "COMPOSE_FAILED"
    HEALTHCHECK_TIMEOUT = "HEALTHCHECK_TIMEOUT"
    CADDY_UNREACHABLE = "CADDY_UNREACHABLE"
    CADDY_VALIDATE_FAILED = "CADDY_VALIDATE_FAILED"
    CADDY_RELOAD_FAILED = "CADDY_RELOAD_FAILED"
    DOCKER_UNAVAILABLE = "DOCKER_UNAVAILABLE"
    SOPS_UNAVAILABLE = "SOPS_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


def _reject_nonstandard_json(_value: str) -> Any:
    raise ProtocolError("Non-standard JSON constants (NaN/Infinity) are forbidden.")


def _no_duplicate_keys_object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if "\x00" in key:
            raise ProtocolError("NUL bytes are forbidden in JSON object keys.")
        if key in obj:
            raise ProtocolError("Duplicate keys are forbidden in JSON payloads.")
        obj[key] = value
    return obj


def _assert_no_nul_bytes(value: Any) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise ProtocolError("NUL bytes are forbidden in JSON string values.")
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and "\x00" in k:
                raise ProtocolError("NUL bytes are forbidden in JSON object keys.")
            _assert_no_nul_bytes(v)
    elif isinstance(value, list):
        for item in value:
            _assert_no_nul_bytes(item)


def parse_strict_json_object(raw_bytes: bytes) -> dict[str, Any]:
    """Strictly decode UTF-8 bytes into a JSON object (dict).

    Rejects invalid UTF-8, raw or escaped NUL bytes (``\\u0000``), duplicate keys,
    non-standard numeric constants (``NaN``, ``Infinity``, ``-Infinity``), and
    non-object top-level JSON values.
    """
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ProtocolError("Frame payload must be bytes.")
    if b"\x00" in raw_bytes:
        raise ProtocolError("Raw NUL bytes are forbidden in JSON payloads.")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ProtocolError("Payload is not valid UTF-8.") from exc
    if "\x00" in text:
        raise ProtocolError("NUL bytes are forbidden in JSON payloads.")
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys_object_pairs_hook,
            parse_constant=_reject_nonstandard_json,
        )
    except ProtocolError:
        raise
    except RecursionError as exc:
        raise ProtocolError("JSON payload nesting depth exceeded.") from exc
    except (TypeError, ValueError) as exc:
        raise ProtocolError("Payload is not valid JSON.") from exc

    if not isinstance(parsed, dict):
        raise ProtocolError("Top-level JSON payload must be an object.")
    try:
        _assert_no_nul_bytes(parsed)
    except RecursionError as exc:
        raise ProtocolError("JSON payload nesting depth exceeded.") from exc
    return parsed


def encode_frame(
    payload: Mapping[str, Any] | BaseModel,
    *,
    max_bytes: int = MAX_REQUEST_BYTES,
) -> bytes:
    """Serialize a JSON object payload into a 4-byte length-prefixed frame."""
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    if not isinstance(data, Mapping):
        raise ProtocolError("Frame payload must be a mapping or Pydantic model.")
    try:
        encoded = json.dumps(
            dict(data),
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError("Failed to encode JSON frame payload.") from exc
    if not encoded or len(encoded) > max_bytes:
        raise ProtocolError(
            f"Encoded frame size ({len(encoded)} bytes) outside permitted range 1..{max_bytes}."
        )
    return FRAME_HEADER_STRUCT.pack(len(encoded)) + encoded


def _recv_exact(sock: socket.socket, length: int) -> bytes:
    buf = bytearray()
    while len(buf) < length:
        chunk = sock.recv(length - len(buf))
        if not chunk:
            raise ProtocolError("Unexpected EOF while reading IPC frame.")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(
    sock: socket.socket,
    *,
    max_bytes: int = MAX_REQUEST_BYTES,
) -> dict[str, Any]:
    """Read and strictly decode one length-prefixed JSON object frame from ``sock``.

    Frame length is validated strictly before allocating the payload buffer.
    """
    header = _recv_exact(sock, FRAME_HEADER_STRUCT.size)
    (length,) = FRAME_HEADER_STRUCT.unpack(header)
    if length == 0 or length > max_bytes:
        raise ProtocolError(
            f"Invalid IPC frame length {length}; expected 1..{max_bytes} bytes."
        )
    body = _recv_exact(sock, length)
    return parse_strict_json_object(body)


def write_frame(
    sock: socket.socket,
    payload: Mapping[str, Any] | BaseModel,
    *,
    max_bytes: int = MAX_REQUEST_BYTES,
) -> None:
    """Encode and transmit one length-prefixed JSON frame over ``sock``."""
    sock.sendall(encode_frame(payload, max_bytes=max_bytes))


def _sanitize_error_message(message: str) -> str:
    cleaned = message.replace("\x00", "").strip()
    if not cleaned:
        return "Execution agent error."
    for pattern in _SENSITIVE_VALUE_PATTERNS:
        if pattern.search(cleaned):
            return "Operation failed; sensitive detail redacted."
    return cleaned[:1024]


def _validate_optional_bounded_str(
    value: str | None,
    field_name: str,
    *,
    max_length: int,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(f"{field_name} must be a valid string without NUL bytes.")
    stripped = value.strip()
    if not stripped or len(stripped) > max_length:
        raise ValueError(f"{field_name} must be between 1 and {max_length} characters.")
    return stripped


class AgentCorrelation(BaseModel):
    """Non-authoritative correlation metadata for structured agent logs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    actor_id: str | None = None
    app_id: str | None = None
    deployment_id: str | None = None

    @field_validator("actor_id", "app_id", "deployment_id")
    @classmethod
    def _validate_ids(cls, value: str | None) -> str | None:
        return _validate_optional_bounded_str(value, "correlation field", max_length=64)


class PingParams(BaseModel):
    """Empty parameter payload for ``ping``."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class InspectStackParams(BaseModel):
    """Scope parameters for read-only ``inspect_stack`` queries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_row_id: str | None = None
    app_id: str | None = None
    all_managed: bool = False

    @field_validator("app_row_id")
    @classmethod
    def _validate_app_row_id(cls, value: str | None) -> str | None:
        return _validate_optional_bounded_str(value, "app_row_id", max_length=36)

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @model_validator(mode="after")
    def _validate_scope(self) -> InspectStackParams:
        if self.all_managed:
            if self.app_id is not None or self.app_row_id is not None:
                raise ValueError(
                    "all_managed=True cannot be combined with app_id or app_row_id."
                )
            return self
        if self.app_id is None:
            raise ValueError("app_id is required when all_managed is False.")
        return self


class AgentRequest(BaseModel):
    """Framed IPC request sent from Hub API to the restricted execution agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    request_id: str
    correlation: AgentCorrelation = Field(default_factory=AgentCorrelation)
    op: str
    timeout_seconds: float = Field(default=10.0, gt=0.0, le=7200.0)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        if not is_valid_request_id(value):
            raise ValueError("request_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.")
        return value

    @field_validator("op")
    @classmethod
    def _validate_op(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _OP_NAME_RE.fullmatch(value):
            raise ValueError("op must be a non-empty bounded identifier.")
        return value

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def _validate_timeout(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("timeout_seconds must be a finite number.")
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("timeout_seconds must be finite.")
        return parsed

    @model_validator(mode="after")
    def _validate_op_timeout(self) -> AgentRequest:
        if (
            self.op
            not in (
                AgentOp.RUN_BACKUP.value,
                AgentOp.RESTORE_BACKUP.value,
                AgentOp.PRUNE_BACKUPS.value,
                AgentOp.CHECK_BACKUP_REPO.value,
                AgentOp.SYNC_BACKUP_OFFSITE.value,
            )
            and self.timeout_seconds > 600.0
        ):
            raise ValueError("timeout_seconds must not exceed 600.0 for this operation.")
        return self

    def __repr__(self) -> str:
        safe_params = (
            "{'<redacted secrets>'}"
            if self.op in (AgentOp.UPSERT_SECRETS.value, AgentOp.RUN_PRE_BACKUP_HOOK.value)
            else repr(self.params)
        )
        return (
            f"AgentRequest(protocol_version={self.protocol_version!r}, "
            f"request_id={self.request_id!r}, op={self.op!r}, "
            f"timeout_seconds={self.timeout_seconds!r}, params={safe_params})"
        )


class AgentErrorPayload(BaseModel):
    """Sanitized structured error payload returned on ``ok=False`` responses."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: AgentErrorCode
    phase: str | None = None
    retryable: bool = False
    message: str
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("phase")
    @classmethod
    def _validate_phase(cls, value: str | None) -> str | None:
        return _validate_optional_bounded_str(value, "phase", max_length=64)

    @field_validator("message", mode="before")
    @classmethod
    def _validate_message(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("error message must be a string.")
        return _sanitize_error_message(value)

    @field_validator("details", mode="before")
    @classmethod
    def _sanitize_details(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise ValueError("error details must be a mapping.")
        return _sanitize_error_details(value)


class AgentResponse(BaseModel):
    """Framed IPC response sent from the execution agent back to Hub API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    request_id: str
    ok: bool
    duration_ms: int = Field(ge=0)
    result: dict[str, Any] | None = None
    error: AgentErrorPayload | None = None

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        if not is_valid_request_id(value):
            raise ValueError("request_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.")
        return value

    @field_validator("duration_ms", mode="before")
    @classmethod
    def _validate_duration_ms(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("duration_ms must be a non-negative integer.")
        return value

    @model_validator(mode="after")
    def _validate_envelope_consistency(self) -> AgentResponse:
        if self.ok:
            if self.error is not None:
                raise ValueError("ok=True responses must not include an error payload.")
        else:
            if self.error is None or self.result is not None:
                raise ValueError(
                    "ok=False responses must include error and omit result."
                )
        return self


def _validate_strict_positive_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite positive number.")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ValueError(f"{field_name} must be a finite positive number.")
    return parsed


def _validate_strict_int_range(value: Any, field_name: str, *, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < lo or value > hi:
        raise ValueError(f"{field_name} must be an integer between {lo} and {hi}.")
    return value


class SourceSpec(BaseModel):
    """Immutable application source coordinates for execution-agent checkouts/pulls."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["git", "oci"]
    source_url: str
    source_ref: str
    pinned_revision: str | None = None

    @field_validator("source_url", "source_ref")
    @classmethod
    def _reject_empty_or_nul(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("Source field must be a non-empty string without NUL bytes.")
        return value.strip()

    @model_validator(mode="after")
    def _validate_revision_format(self) -> SourceSpec:
        if len(self.source_url) > 512 or len(self.source_ref) > 128:
            raise ValueError("Source URL or ref exceeds maximum permitted length.")
        if self.type == "git" and self.source_ref.startswith("-"):
            raise ValueError("Git source_ref must not start with '-'.")
        if self.pinned_revision is not None:
            if self.type == "git":
                if not _GIT_SHA_RE.fullmatch(self.pinned_revision):
                    raise ValueError("Git pinned_revision must be a 40-char lowercase hex SHA.")
            else:
                if not _OCI_DIGEST_RE.fullmatch(self.pinned_revision):
                    raise ValueError("OCI pinned_revision must match sha256:<64 lowercase hex>.")
        return self


class EffectivePortBinding(BaseModel):
    """Admin-approved host port binding projected into ``hub.override.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    port_name: str
    service: str
    container_port: int
    host_port: int
    protocol: Literal["tcp", "udp"]
    host_bind_ip: str
    bind_scope: Literal["loopback", "lan", "vpn", "all_interfaces"]

    @field_validator("port_name", "service")
    @classmethod
    def _validate_identifiers(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _SERVICE_NAME_RE.fullmatch(value):
            raise ValueError("Invalid port_name or service identifier.")
        return value

    @field_validator("container_port", mode="before")
    @classmethod
    def _validate_container_port(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "container_port", lo=1, hi=65535)

    @field_validator("host_port", mode="before")
    @classmethod
    def _validate_host_port(cls, value: Any) -> int:
        port = _validate_strict_int_range(value, "host_port", lo=1, hi=65535)
        if port in (80, 443):
            raise ValueError("host_port cannot be reserved ingress port 80 or 443.")
        return port

    @field_validator("host_bind_ip")
    @classmethod
    def _validate_ip(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("host_bind_ip must be a valid IP literal.")
        cleaned = value.strip()
        try:
            addr = ipaddress.ip_address(cleaned)
        except ValueError as exc:
            raise ValueError("host_bind_ip must be a strict IPv4 or IPv6 literal.") from exc
        return str(addr)


class EffectiveConfig(BaseModel):
    """Resolved 3-tier runtime configuration passed from Hub API to the agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    memory_mb: float
    cpus: float
    routing_enabled: bool = False
    subdomain: str | None = None
    internal_port: int
    entrypoint_service: str
    env_defaults: dict[str, str | int | float | bool] = Field(default_factory=dict)
    approved_ports: list[EffectivePortBinding] = Field(default_factory=list)
    log_max_size: str = "10m"
    log_max_file: str = "3"

    @field_validator("memory_mb", mode="before")
    @classmethod
    def _validate_mem(cls, value: Any) -> float:
        return _validate_strict_positive_float(value, "memory_mb")

    @field_validator("cpus", mode="before")
    @classmethod
    def _validate_cpus(cls, value: Any) -> float:
        return _validate_strict_positive_float(value, "cpus")

    @field_validator("internal_port", mode="before")
    @classmethod
    def _validate_internal_port(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "internal_port", lo=1, hi=65535)

    @field_validator("entrypoint_service")
    @classmethod
    def _validate_entrypoint(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _SERVICE_NAME_RE.fullmatch(value):
            raise ValueError("Invalid entrypoint_service.")
        return value

    @field_validator("log_max_size")
    @classmethod
    def _validate_log_size(cls, value: str) -> str:
        if not isinstance(value, str) or not _LOG_SIZE_RE.fullmatch(value):
            raise ValueError("Invalid log_max_size.")
        return value

    @field_validator("log_max_file")
    @classmethod
    def _validate_log_file(cls, value: str) -> str:
        if not isinstance(value, str) or not _LOG_FILE_RE.fullmatch(value):
            raise ValueError("Invalid log_max_file.")
        return value


def _validate_image_tags_map(value: dict[str, str], *, require_nonempty: bool = True) -> dict[str, str]:
    if require_nonempty and not value:
        raise ValueError("image_tags must contain at least one service mapping.")
    for svc, ref in value.items():
        if not _SERVICE_NAME_RE.fullmatch(svc):
            raise ValueError("Invalid service name in image_tags.")
        if (
            not isinstance(ref, str)
            or not ref.strip()
            or "\x00" in ref
            or any(ch.isspace() for ch in ref)
        ):
            raise ValueError("Invalid image reference in image_tags.")
    return value


class RollbackTarget(BaseModel):
    """Immutable provenance target required for ``action='rollback'``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision: str
    image_tags: dict[str, str]

    @field_validator("source_revision")
    @classmethod
    def _validate_source_rev(cls, value: str) -> str:
        if not isinstance(value, str) or not (
            _GIT_SHA_RE.fullmatch(value) or _OCI_DIGEST_RE.fullmatch(value)
        ):
            raise ValueError("source_revision must be a 40-hex Git SHA or sha256:<64-hex> digest.")
        return value

    @field_validator("image_tags")
    @classmethod
    def _validate_image_tags(cls, value: dict[str, str]) -> dict[str, str]:
        return _validate_image_tags_map(value, require_nonempty=True)


class DeployStackParams(BaseModel):
    """Parameters for ``deploy_stack`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["deploy", "start", "restart", "rollback"]
    app_row_id: str
    app_id: str
    deployment_id: str
    source: SourceSpec
    manifest_yaml: str
    compose_yaml: str
    effective_config: EffectiveConfig
    rollback_target: RollbackTarget | None = None
    pinned_image_tags: dict[str, str] | None = None
    health_wait_timeout_s: int = 300
    health_poll_interval_s: int = 2
    retain_image_tags: int = 3

    @field_validator("app_row_id", "deployment_id")
    @classmethod
    def _validate_uuids(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 36:
            raise ValueError("app_row_id and deployment_id must be non-empty bounded IDs.")
        return value.strip()

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("manifest_yaml", "compose_yaml")
    @classmethod
    def _validate_yaml_payloads(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("YAML payloads must be non-empty strings without NUL bytes.")
        if len(value.encode("utf-8")) > MAX_REQUEST_BYTES // 2:
            raise ValueError("YAML payload exceeds maximum allowed size.")
        return value

    @field_validator("health_wait_timeout_s", mode="before")
    @classmethod
    def _validate_health_timeout(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "health_wait_timeout_s", lo=10, hi=1800)

    @field_validator("health_poll_interval_s", mode="before")
    @classmethod
    def _validate_health_poll(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "health_poll_interval_s", lo=2, hi=30)

    @field_validator("retain_image_tags", mode="before")
    @classmethod
    def _validate_retain_tags(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "retain_image_tags", lo=1, hi=10)

    @field_validator("pinned_image_tags")
    @classmethod
    def _validate_pinned_image_tags(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        return _validate_image_tags_map(value, require_nonempty=True)

    @model_validator(mode="after")
    def _validate_rollback_pairing(self) -> DeployStackParams:
        if self.action == "rollback" and self.rollback_target is None:
            raise ValueError("rollback_target is required when action is 'rollback'.")
        if self.action != "rollback" and self.rollback_target is not None:
            raise ValueError("rollback_target is only permitted when action is 'rollback'.")
        if self.pinned_image_tags is not None and self.action not in ("start", "restart"):
            raise ValueError(
                "pinned_image_tags is only permitted when action is 'start' or 'restart'."
            )
        return self


class StopStackParams(BaseModel):
    """Parameters for non-destructive ``stop_stack`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_row_id: str
    app_id: str

    @field_validator("app_row_id")
    @classmethod
    def _validate_app_row_id(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 36:
            raise ValueError("app_row_id must be a non-empty bounded ID.")
        return value.strip()

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value


class PurgeStackParams(BaseModel):
    """Parameters for destructive ``purge_stack`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_row_id: str
    app_id: str
    remove_volumes: Literal[True] = True
    remove_images: bool = False
    remove_project_dir: bool = False
    remove_secrets: bool = False

    @field_validator("app_row_id")
    @classmethod
    def _validate_app_row_id(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 36:
            raise ValueError("app_row_id must be a non-empty bounded ID.")
        return value.strip()

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value


class SyncCaddyRouteParams(BaseModel):
    """Parameters for ``sync_caddy_route`` IPC operation (strict template, zero raw directives)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_row_id: str
    app_id: str
    action: Literal["upsert", "remove"]
    subdomain: str | None = None
    domain_suffix: str = "localhost"
    internal_port: int | None = None
    tls_mode: Literal["internal", "acme", "http_only"] = "internal"
    health_path: str = "/health"
    deployment_id: str | None = None

    @field_validator("app_row_id")
    @classmethod
    def _validate_app_row_id(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 36:
            raise ValueError("app_row_id must be a non-empty bounded ID.")
        return value.strip()

    @field_validator("app_id")
    @classmethod
    def _validate_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("subdomain")
    @classmethod
    def _validate_subdomain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("subdomain must be a valid DNS label.")
        cleaned = value.strip().lower()
        if not cleaned or len(cleaned) > 63 or not _DNS_LABEL_RE.fullmatch(cleaned):
            raise ValueError("subdomain must be a valid lowercase DNS label.")
        if cleaned in RESERVED_SUBDOMAINS:
            raise ValueError(f"subdomain '{cleaned}' is reserved.")
        return cleaned

    @field_validator("domain_suffix")
    @classmethod
    def _validate_domain_suffix(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("domain_suffix must be a valid DNS suffix.")
        cleaned = value.strip().lower()
        if not cleaned or len(cleaned) > 253 or not _DNS_SUFFIX_RE.fullmatch(cleaned):
            raise ValueError("domain_suffix must be a valid lowercase DNS suffix.")
        return cleaned

    @field_validator("internal_port", mode="before")
    @classmethod
    def _validate_internal_port(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _validate_strict_int_range(value, "internal_port", lo=1, hi=65535)

    @field_validator("health_path")
    @classmethod
    def _validate_health_path(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _HEALTH_PATH_RE.fullmatch(value):
            raise ValueError("health_path contains invalid characters.")
        if ".." in value.split("/"):
            raise ValueError("health_path must not contain '..' traversal.")
        return value

    @field_validator("deployment_id")
    @classmethod
    def _validate_deployment_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not is_valid_request_id(value):
            raise ValueError("deployment_id must be a safe bounded identifier.")
        return value

    @model_validator(mode="after")
    def _validate_upsert_fields(self) -> SyncCaddyRouteParams:
        if self.action == "upsert":
            if self.subdomain is None:
                raise ValueError("subdomain is required when action is 'upsert'.")
            if self.internal_port is None:
                raise ValueError("internal_port is required when action is 'upsert'.")
            hostname = f"{self.subdomain}.{self.domain_suffix}"
            if len(hostname) > 253:
                raise ValueError("Constructed hostname exceeds 253 characters.")
        return self


class ListSecretKeysParams(BaseModel):
    """Parameters for metadata-only ``list_secret_keys`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str

    @field_validator("app_id")
    @classmethod
    def _validate_list_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value


class UpsertSecretsParams(BaseModel):
    """Parameters for write-only ``upsert_secrets`` IPC operation (redacts ``__repr__``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str
    secrets: dict[str, str] = Field(repr=False)

    @field_validator("app_id")
    @classmethod
    def _validate_upsert_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("secrets", mode="before")
    @classmethod
    def _validate_upsert_secrets(cls, value: Any) -> dict[str, str]:
        return validate_secrets_map(value, allow_empty=False)

    def __repr__(self) -> str:
        return f"UpsertSecretsParams(app_id={self.app_id!r}, keys={sorted(self.secrets.keys())!r})"


class DeleteSecretParams(BaseModel):
    """Parameters for ``delete_secret`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str
    key_name: str

    @field_validator("app_id")
    @classmethod
    def _validate_delete_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("key_name")
    @classmethod
    def _validate_delete_key_name(cls, value: str) -> str:
        return validate_secret_key_name(value)


def _validate_rfc3339_utc(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("since must be a valid RFC 3339 UTC timestamp string.")
    cleaned = value.strip()
    if not _RFC3339_UTC_RE.fullmatch(cleaned):
        raise ValueError("since must be a strict RFC 3339 UTC timestamp ending in Z or +00:00.")
    # Truncate fractional seconds to 6 digits for Python fromisoformat validation.
    norm = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    if "." in norm:
        head, tail = norm.split(".", 1)
        frac, tz = tail.split("+", 1)
        norm = f"{head}.{frac[:6]}+{tz}"
    try:
        datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError("since must be a valid calendar timestamp.") from exc
    return cleaned


class ReadLogsParams(BaseModel):
    """Parameters for bounded historical ``read_logs`` IPC query."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str
    service: str | None = None
    tail: int = 200
    since: str | None = None
    stream: Literal["all", "stdout", "stderr"] = "all"

    @field_validator("app_id")
    @classmethod
    def _validate_logs_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("service")
    @classmethod
    def _validate_logs_service(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value or not _SERVICE_NAME_RE.fullmatch(value):
            raise ValueError("Invalid service name.")
        return value

    @field_validator("tail", mode="before")
    @classmethod
    def _validate_logs_tail(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "tail", lo=1, hi=2000)

    @field_validator("since")
    @classmethod
    def _validate_logs_since(cls, value: str | None) -> str | None:
        return _validate_rfc3339_utc(value)


class StreamLogsParams(BaseModel):
    """Parameters for live ``stream_logs`` IPC streaming session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str
    service: str | None = None
    tail: int = 50
    since: str | None = None
    last_event_id: str | None = None
    stream: Literal["all", "stdout", "stderr"] = "all"

    @field_validator("app_id")
    @classmethod
    def _validate_stream_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("service")
    @classmethod
    def _validate_stream_service(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value or not _SERVICE_NAME_RE.fullmatch(value):
            raise ValueError("Invalid service name.")
        return value

    @field_validator("tail", mode="before")
    @classmethod
    def _validate_stream_tail(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "tail", lo=0, hi=500)

    @field_validator("since")
    @classmethod
    def _validate_stream_since(cls, value: str | None) -> str | None:
        return _validate_rfc3339_utc(value)

    @field_validator("last_event_id")
    @classmethod
    def _validate_last_event_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > 160:
            raise ValueError("last_event_id must be a string up to 160 characters.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("last_event_id must not contain control characters.")
        return value


class GetTelemetryParams(BaseModel):
    """Parameters for read-only ``get_telemetry`` IPC snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    include_apps: bool = True
    app_id: str | None = None

    @field_validator("app_id")
    @classmethod
    def _validate_telemetry_app_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value


class AgentStreamFrame(BaseModel):
    """Single framed SSE event sent after the ``stream_logs`` handshake response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["log", "heartbeat", "end", "error"]
    event_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


def read_stream_frame(
    sock: socket.socket,
    *,
    max_bytes: int = MAX_STREAM_FRAME_BYTES,
) -> AgentStreamFrame:
    """Read and validate one ``AgentStreamFrame`` capped at ``MAX_STREAM_FRAME_BYTES``."""
    raw = read_frame(sock, max_bytes=max_bytes)
    try:
        return AgentStreamFrame.model_validate(raw)
    except Exception as exc:
        raise ProtocolError("Invalid stream frame payload.") from exc


def write_stream_frame(
    sock: socket.socket,
    frame: AgentStreamFrame,
    *,
    max_bytes: int = MAX_STREAM_FRAME_BYTES,
) -> None:
    """Encode and transmit one ``AgentStreamFrame`` capped at ``MAX_STREAM_FRAME_BYTES``."""
    write_frame(sock, frame, max_bytes=max_bytes)


_BACKUP_SAFE_SEGMENT_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_BACKUP_SNAPSHOT_ID_RE = re.compile(r"[0-9a-f]{8,64}")
_BACKUP_TAG_RE = re.compile(r"[a-zA-Z0-9:_./-]{1,64}")
_VOLUME_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


class GetBackupRepoStatusParams(BaseModel):
    """Empty parameter payload for ``get_backup_repo_status``."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class InitBackupRepoParams(BaseModel):
    """Parameters for ``init_backup_repo`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    confirm_init: Literal[True]
    repo_backend: Literal["local", "s3"] = "local"


class RunPreBackupHookParams(BaseModel):
    """Parameters for ``run_pre_backup_hook`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_id: str
    service: str
    executable: str
    args: list[str] = Field(default_factory=list, repr=False)
    timeout_s: int = 60
    working_dir: str | None = None
    backup_volume_mount_paths: list[str] = Field(default_factory=list)

    @field_validator("app_id")
    @classmethod
    def _validate_hook_app_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.fullmatch(value):
            raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
        return value

    @field_validator("service")
    @classmethod
    def _validate_hook_service(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _SERVICE_NAME_RE.fullmatch(value):
            raise ValueError("Invalid hook service name.")
        return value

    @field_validator("executable")
    @classmethod
    def _validate_hook_exec(cls, value: str) -> str:
        if not isinstance(value, str) or not value or "\x00" in value or len(value) > 128:
            raise ValueError("Invalid hook executable.")
        return value

    @field_validator("timeout_s", mode="before")
    @classmethod
    def _validate_hook_timeout(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "timeout_s", lo=1, hi=300)

    def __repr__(self) -> str:
        return (
            f"RunPreBackupHookParams(app_id={self.app_id!r}, service={self.service!r}, "
            f"executable={self.executable!r}, arg_count={len(self.args)})"
        )


class RunBackupParams(BaseModel):
    """Parameters for ``run_backup`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backup_id: str
    layer: Literal["layer1", "layer2"]
    app_id: str | None = None
    staging_subdir: str | None = None
    volumes: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    consistency_mode: Literal["volume_only", "hook_plus_volume", "sqlite_backup_api"] = "volume_only"

    @field_validator("backup_id")
    @classmethod
    def _validate_backup_id(cls, value: str) -> str:
        if not isinstance(value, str) or not _BACKUP_SAFE_SEGMENT_RE.fullmatch(value):
            raise ValueError("Invalid backup_id.")
        return value

    @field_validator("app_id")
    @classmethod
    def _validate_bkp_app_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not _APP_ID_RE.fullmatch(value):
            raise ValueError("Invalid app_id.")
        return value

    @field_validator("staging_subdir")
    @classmethod
    def _validate_staging_subdir(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not _BACKUP_SAFE_SEGMENT_RE.fullmatch(value):
            raise ValueError("Invalid staging_subdir.")
        return value

    @field_validator("volumes")
    @classmethod
    def _validate_bkp_volumes(cls, value: list[str]) -> list[str]:
        for vol in value:
            if not isinstance(vol, str) or not _VOLUME_NAME_RE.fullmatch(vol):
                raise ValueError("Invalid volume name.")
        return value

    @field_validator("tags")
    @classmethod
    def _validate_bkp_tags(cls, value: list[str]) -> list[str]:
        if len(value) > 16:
            raise ValueError("At most 16 tags allowed.")
        for tag in value:
            if not isinstance(tag, str) or tag.startswith("-") or not _BACKUP_TAG_RE.fullmatch(tag):
                raise ValueError("Invalid tag format.")
        return value

    @model_validator(mode="after")
    def _validate_layer_fields(self) -> RunBackupParams:
        if self.layer == "layer1":
            if self.app_id is not None or self.volumes:
                raise ValueError("Layer 1 backups must not specify app_id or volumes.")
            if not self.staging_subdir:
                raise ValueError("Layer 1 backups require staging_subdir.")
        else:
            if not self.app_id:
                raise ValueError("Layer 2 backups require app_id.")
            if not self.volumes:
                raise ValueError("Layer 2 backups require at least one volume.")
            if self.staging_subdir is not None:
                raise ValueError("Layer 2 backups must not specify staging_subdir.")
        return self


class PruneBackupsParams(BaseModel):
    """Parameters for ``prune_backups`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    keep_last: int = 7
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 6
    dry_run: bool = True
    confirm_prune: bool = False
    tags: list[str] = Field(default_factory=list)
    repo_backend: Literal["local", "s3"] = "local"

    @field_validator("keep_last", mode="before")
    @classmethod
    def _validate_keep_last(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "keep_last", lo=1, hi=3650)

    @field_validator("keep_daily", "keep_weekly", "keep_monthly", mode="before")
    @classmethod
    def _validate_keep_others(cls, value: Any) -> int:
        return _validate_strict_int_range(value, "retention count", lo=0, hi=3650)

    @field_validator("tags")
    @classmethod
    def _validate_prune_tags(cls, value: list[str]) -> list[str]:
        if len(value) > 16:
            raise ValueError("At most 16 tags allowed.")
        for tag in value:
            if not isinstance(tag, str) or tag.startswith("-") or not _BACKUP_TAG_RE.fullmatch(tag):
                raise ValueError("Invalid tag format.")
        return value

    @model_validator(mode="after")
    def _validate_prune_confirm(self) -> PruneBackupsParams:
        if not self.dry_run and not self.confirm_prune:
            raise ValueError("confirm_prune=True is required when dry_run=False.")
        return self


class CheckBackupRepoParams(BaseModel):
    """Parameters for ``check_backup_repo`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    read_data_subset: Literal["none", "5%", "10%", "all"] = "none"
    repo_backend: Literal["local", "s3"] = "local"


class SyncBackupOffsiteParams(BaseModel):
    """Parameters for ``sync_backup_offsite`` (``restic copy`` local -> S3) IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_ids: list[str] | None = None

    @field_validator("snapshot_ids")
    @classmethod
    def _validate_sync_snapshot_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) > 100:
            raise ValueError("At most 100 snapshot_ids may be copied per sync request.")
        cleaned: list[str] = []
        for raw_id in value:
            if (
                not isinstance(raw_id, str)
                or raw_id.startswith("-")
                or not _BACKUP_SNAPSHOT_ID_RE.fullmatch(raw_id)
            ):
                raise ValueError("Each snapshot_id must be 8..64 lowercase hex characters.")
            cleaned.append(raw_id)
        return cleaned


class RestoreBackupParams(BaseModel):
    """Parameters for ``restore_backup`` IPC operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    restore_job_id: str
    snapshot_id: str
    target_layer: Literal["layer1", "layer2"]
    mode: Literal["drill", "stage", "live"]
    app_id: str | None = None
    target_volumes: list[str] = Field(default_factory=list)
    repo_backend: Literal["local", "s3"] = "local"

    @field_validator("restore_job_id")
    @classmethod
    def _validate_restore_job_id(cls, value: str) -> str:
        if not isinstance(value, str) or not _BACKUP_SAFE_SEGMENT_RE.fullmatch(value):
            raise ValueError("Invalid restore_job_id.")
        return value

    @field_validator("snapshot_id")
    @classmethod
    def _validate_restore_snapshot_id(cls, value: str) -> str:
        if not isinstance(value, str) or not _BACKUP_SNAPSHOT_ID_RE.fullmatch(value):
            raise ValueError("Invalid snapshot_id.")
        return value

    @field_validator("app_id")
    @classmethod
    def _validate_restore_app_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not _APP_ID_RE.fullmatch(value):
            raise ValueError("Invalid app_id.")
        return value

    @field_validator("target_volumes")
    @classmethod
    def _validate_restore_volumes(cls, value: list[str]) -> list[str]:
        for vol in value:
            if not isinstance(vol, str) or not _VOLUME_NAME_RE.fullmatch(vol):
                raise ValueError("Invalid volume name.")
        return value

    @model_validator(mode="after")
    def _validate_restore_mode_layer(self) -> RestoreBackupParams:
        if self.target_layer == "layer1" and self.mode == "live":
            raise ValueError("Layer 1 live restore is forbidden; use 'stage' for offline cutover.")
        if self.target_layer == "layer2" and self.mode == "stage":
            raise ValueError("Layer 2 stage restore is forbidden; use 'drill' or 'live'.")
        if self.target_layer == "layer2":
            if not self.app_id:
                raise ValueError("Layer 2 restore requires app_id.")
            if not self.target_volumes:
                raise ValueError("Layer 2 restore requires at least one target volume.")
        return self
