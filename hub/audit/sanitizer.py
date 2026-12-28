"""Audit metadata sanitization and deterministic JSON serialization."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
import re
from typing import Any
import uuid

from hub.audit.exceptions import AuditValidationError

REDACTED_VALUE = "[REDACTED]"
UNSUPPORTED_VALUE = "[UNSUPPORTED]"
TRUNCATED_VALUE = "[TRUNCATED]"
MAX_METADATA_DEPTH = 16

_SAFE_BOOLEAN_METADATA_KEYS = frozenset({"remove_secrets", "removed_secrets_file"})

# Exact normalized keys (lowercase, separators normalized to '_') that hold sensitive values.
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

# Substrings in normalized keys that indicate secret, token, credential, or traceback content.
# Generic "hash" alone is intentionally excluded so non-secret hashes (e.g., commit_hash,
# manifest_hash) remain intact; explicit credential-hash fragments are matched instead.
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

# Value patterns that must never be persisted even under benign-looking key names.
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


def _normalize_key(key: str) -> str:
    with_boundaries = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key.strip())
    return re.sub(r"[^a-z0-9]+", "_", with_boundaries.lower()).strip("_")


def is_sensitive_key(key: str) -> bool:
    """Return True if a metadata key name indicates sensitive or forbidden data."""
    normalized = _normalize_key(key)
    if normalized in _SENSITIVE_EXACT_KEYS:
        return True
    tokens = set(normalized.split("_"))
    if tokens & {"password", "passwd", "pwd", "secret", "token", "csrf", "cookie", "cookies", "environ", "traceback"}:
        return True
    return any(fragment in normalized for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _sanitize_string(value: str) -> str:
    for pattern in _SENSITIVE_VALUE_PATTERNS:
        if pattern.search(value):
            return REDACTED_VALUE
    return value


def _sanitize_value(
    value: Any,
    *,
    depth: int,
    active_ids: set[int],
) -> Any:
    if depth > MAX_METADATA_DEPTH:
        return TRUNCATED_VALUE

    if value is None or isinstance(value, bool):
        return value

    if isinstance(value, int):
        return value

    if isinstance(value, float):
        return value if math.isfinite(value) else UNSUPPORTED_VALUE

    if isinstance(value, str):
        return _sanitize_string(value)

    if isinstance(value, uuid.UUID):
        return str(value)

    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in active_ids:
            return TRUNCATED_VALUE
        active_ids.add(obj_id)
        try:
            sanitized_map: dict[str, Any] = {}
            for raw_key, raw_val in value.items():
                if not isinstance(raw_key, str):
                    raise AuditValidationError("Audit metadata keys must be strings.")
                if is_sensitive_key(raw_key) and not (
                    _normalize_key(raw_key) in _SAFE_BOOLEAN_METADATA_KEYS
                    and isinstance(raw_val, bool)
                ):
                    sanitized_map[raw_key] = REDACTED_VALUE
                else:
                    sanitized_map[raw_key] = _sanitize_value(
                        raw_val,
                        depth=depth + 1,
                        active_ids=active_ids,
                    )
            return sanitized_map
        finally:
            active_ids.remove(obj_id)

    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in active_ids:
            return TRUNCATED_VALUE
        active_ids.add(obj_id)
        try:
            return [
                _sanitize_value(item, depth=depth + 1, active_ids=active_ids)
                for item in value
            ]
        finally:
            active_ids.remove(obj_id)

    # Unsupported objects (including Exceptions, Paths, bytes, custom classes) never fall back to repr/str.
    return UNSUPPORTED_VALUE


def sanitize_metadata(details: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a recursively sanitized dictionary safe for audit persistence."""
    if details is None:
        return {}
    if not isinstance(details, Mapping):
        raise AuditValidationError("Audit details must be a mapping or None.")
    result = _sanitize_value(details, depth=0, active_ids=set())
    assert isinstance(result, dict)
    return result


def serialize_audit_details(details: Mapping[str, Any] | None) -> str:
    """Sanitize ``details`` and serialize deterministically to compact JSON."""
    sanitized = sanitize_metadata(details)
    return json.dumps(
        sanitized,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
