"""Static literal-secret and credential signature detection for M1 validation."""

from __future__ import annotations

import re

_SENSITIVE_KEY_TOKENS = frozenset(
    {
        "PASSWORD",
        "PASSWD",
        "PASSPHRASE",
        "PWD",
        "SECRET",
        "TOKEN",
        "PRIVATE_KEY",
        "API_KEY",
        "APIKEY",
        "CREDENTIAL",
        "CREDENTIALS",
        "ACCESS_KEY",
        "SIGNING_KEY",
        "ENCRYPTION_KEY",
        "MASTER_KEY",
        "AUTH_KEY",
        "JWT",
    }
)

_SENSITIVE_KEY_FRAGMENTS = (
    "PASSWORD",
    "PASSWD",
    "PASSPHRASE",
    "SECRET",
    "TOKEN",
    "PRIVATE_KEY",
    "API_KEY",
    "APIKEY",
    "CREDENTIAL",
    "SIGNING_KEY",
    "ENCRYPTION_KEY",
    "MASTER_KEY",
    "ACCESS_KEY",
)

_CREDENTIAL_VALUE_PATTERNS = (
    re.compile(r"AGE-SECRET-KEY-1[0-9A-Za-z]+"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?:^|[^A-Za-z0-9_])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{6,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{6,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(
        r"(?:https?|postgres(?:ql)?|mysql|mariadb|redis|amqp|mongodb)://[^/\s:@]+:[^/\s@]+@",
        re.IGNORECASE,
    ),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\$(?:argon2(?:id|i|d)|2[aby])\$"),
)

# Bare Compose variable references (not literal values), e.g., ${DB_PASSWORD} or $DB_PASSWORD.
_COMPOSE_VAR_REF_RE = re.compile(
    r"^\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*(?::?\?[^}]*)?\})$"
)


def is_sensitive_env_key(key: str) -> bool:
    """Return True if an environment variable name denotes a secret or credential."""
    normalized = re.sub(r"[^A-Z0-9]+", "_", key.strip().upper()).strip("_")
    if normalized in _SENSITIVE_KEY_TOKENS:
        return True
    parts = set(normalized.split("_"))
    if parts & {"PASSWORD", "PASSWD", "PASSPHRASE", "PWD", "SECRET", "TOKEN", "CREDENTIAL", "CREDENTIALS"}:
        return True
    return any(fragment in normalized for fragment in _SENSITIVE_KEY_FRAGMENTS)


def has_credential_signature(value: str) -> bool:
    """Return True if a literal string matches a known secret or private-key signature."""
    return any(pattern.search(value) for pattern in _CREDENTIAL_VALUE_PATTERNS)


def detect_literal_secret_issue(
    key: str,
    value: object,
    *,
    allow_compose_var_ref: bool = False,
) -> str | None:
    """Inspect a single env key/value pair and return a safe issue message if secret-like.

    Never returns or interpolates the literal secret value.
    """
    if value is None:
        return None

    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if allow_compose_var_ref and _COMPOSE_VAR_REF_RE.match(stripped):
            return None
        if is_sensitive_env_key(key):
            return (
                f"Literal value is not permitted for sensitive key '{key}'; "
                "declare it under env.required_secrets instead."
            )
        if has_credential_signature(value):
            return f"Detected forbidden literal credential signature in value for '{key}'."
        return None

    if is_sensitive_env_key(key):
        return (
            f"Literal value is not permitted for sensitive key '{key}'; "
            "declare it under env.required_secrets instead."
        )
    return None
