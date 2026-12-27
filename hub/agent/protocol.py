"""Framed JSON-RPC Unix socket IPC protocol for Lovshik Hub <-> execution agent.

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
``hub.api.*``, or ``docker``.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
import json
import math
import re
import socket
import struct
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROTOCOL_VERSION = "1.0"
MAX_REQUEST_BYTES = 1_048_576  # 1 MiB
MAX_RESPONSE_BYTES = 4_194_304  # 4 MiB
FRAME_HEADER_STRUCT = struct.Struct("!I")

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_OP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_APP_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}[a-z0-9]$")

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

_SENSITIVE_MESSAGE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"AGE-SECRET-KEY-1[0-9A-Za-z]+"),
    re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
    re.compile(r"Traceback \(most recent call last\):"),
    re.compile(r"(?:^|[\s'\"=])/(?:home|Users|root|etc)/[^\s'\"]*"),
)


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
    except (TypeError, ValueError) as exc:
        raise ProtocolError("Payload is not valid JSON.") from exc

    if not isinstance(parsed, dict):
        raise ProtocolError("Top-level JSON payload must be an object.")
    _assert_no_nul_bytes(parsed)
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
    for pattern in _SENSITIVE_MESSAGE_PATTERNS:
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
        if not isinstance(value, str) or "\x00" in value or not _APP_ID_RE.match(value):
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
    timeout_seconds: float = Field(default=10.0, gt=0.0, le=600.0)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _REQUEST_ID_RE.match(value):
            raise ValueError("request_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$.")
        return value

    @field_validator("op")
    @classmethod
    def _validate_op(cls, value: str) -> str:
        if not isinstance(value, str) or "\x00" in value or not _OP_NAME_RE.match(value):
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
        if not isinstance(value, str) or "\x00" in value or not _REQUEST_ID_RE.match(value):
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
