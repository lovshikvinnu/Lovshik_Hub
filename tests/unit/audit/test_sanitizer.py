"""Tests for audit metadata sanitization and deterministic JSON serialization."""

from __future__ import annotations

import json
import math
from pathlib import Path
import uuid

import pytest

from hub.audit import (
    REDACTED_VALUE,
    TRUNCATED_VALUE,
    UNSUPPORTED_VALUE,
    AuditValidationError,
    is_sensitive_key,
    sanitize_metadata,
    serialize_audit_details,
)


class _SecretBearingObject:
    def __str__(self) -> str:
        return "LEAKED_STR_SECRET"

    def __repr__(self) -> str:
        return "LEAKED_REPR_SECRET"


def test_empty_and_non_sensitive_operational_metadata_preserved_deterministically() -> None:
    assert sanitize_metadata(None) == {}
    assert serialize_audit_details(None) == "{}"

    uid = uuid.UUID("11111111-2222-4333-8444-555555555555")
    payload = {
        "zebra": 2,
        "alpha": "ok",
        "nested": {"enabled": True, "ports": (8080, 8443), "ratio": 1.5},
        "app_uuid": uid,
        "route": "/api/v1/apps",
        "hub_env": "development",
    }
    json_a = serialize_audit_details(payload)
    json_b = serialize_audit_details(
        {
            "hub_env": "development",
            "route": "/api/v1/apps",
            "app_uuid": uid,
            "nested": {"ratio": 1.5, "ports": [8080, 8443], "enabled": True},
            "alpha": "ok",
            "zebra": 2,
        }
    )
    assert json_a == json_b
    decoded = json.loads(json_a)
    assert decoded == {
        "alpha": "ok",
        "app_uuid": "11111111-2222-4333-8444-555555555555",
        "hub_env": "development",
        "nested": {"enabled": True, "ports": [8080, 8443], "ratio": 1.5},
        "route": "/api/v1/apps",
        "zebra": 2,
    }


def test_sensitive_keys_redacted_recursively_in_nested_structures() -> None:
    payload = {
        "password": "plain-password",
        "password_hash": "$argon2id$v=19$m=65536,t=3,p=4$xyz",
        "session_token": "raw-sess-tok",
        "token_hash": "abc123",
        "csrf_token": "csrf-val",
        "csrf_token_hash": "def456",
        "api_token": "api-tok",
        "credentials": {"user": "u", "pass": "p"},
        "private_key": "pem-data",
        "signing_key": "sig",
        "age_key": "age-val",
        "secret_value": "s3cr3t",
        "env": {"SECRET_A": "1"},
        "environ": {"SECRET_B": "2"},
        "environment_variables": ["FOO=BAR"],
        "Authorization": "Bearer xyz",
        "Cookie": "hub_session=123",
        "Set-Cookie": "hub_session=123; HttpOnly",
        "nested": [
            {"x_csrf_token": "nested-csrf", "status": "ok"},
            {"database_url": "sqlite:///secret.db", "reason": "kept"},
        ],
    }

    sanitized = sanitize_metadata(payload)
    for k in (
        "password",
        "password_hash",
        "session_token",
        "token_hash",
        "csrf_token",
        "csrf_token_hash",
        "api_token",
        "credentials",
        "private_key",
        "signing_key",
        "age_key",
        "secret_value",
        "env",
        "environ",
        "environment_variables",
        "Authorization",
        "Cookie",
        "Set-Cookie",
    ):
        assert sanitized[k] == REDACTED_VALUE

    assert sanitized["nested"] == [
        {"x_csrf_token": REDACTED_VALUE, "status": "ok"},
        {"database_url": REDACTED_VALUE, "reason": "kept"},
    ]
    assert is_sensitive_key("X-API-Key") is True
    assert is_sensitive_key("app_id") is False


def test_sensitive_value_patterns_redacted_even_under_benign_keys() -> None:
    payload = {
        "note1": "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA",
        "note2": "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQ",
        "note3": "$argon2id$v=19$m=65536,t=3,p=4$salt$hash",
        "note4": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "note5": "Cookie: hub_session=secretvalue",
        "note6": "sqlite:////home/lovshik_ubuntu/Lovshik_Hub/data/hub.db",
        "note7": "https://admin:hunter2@git.example.com/repo.git",
        "note8": "Traceback (most recent call last):\n  File 'x.py', line 1",
        "note9": "Failed opening /home/lovshik_ubuntu/secret.key",
        "note10": r"path=C:\Users\lovsh\secret.txt",
        "note11": "ghp_1234567890abcdef123456",
        "safe_note": "manifest validation failed at services.web.ports[0]",
    }

    sanitized = sanitize_metadata(payload)
    for i in range(1, 12):
        assert sanitized[f"note{i}"] == REDACTED_VALUE
    assert sanitized["safe_note"] == "manifest validation failed at services.web.ports[0]"


def test_unsupported_objects_non_finite_floats_cycles_and_depth_do_not_leak() -> None:
    secret_exc = RuntimeError("postgres://user:supersecret@db/prod /etc/shadow")
    secret_obj = _SecretBearingObject()

    cyclic: dict[str, object] = {"ok": "yes"}
    cyclic["self"] = cyclic

    deep: dict[str, object] = {"leaf": "val"}
    for _ in range(25):
        deep = {"next": deep}

    payload = {
        "exc": secret_exc,
        "obj": secret_obj,
        "path": Path("/etc/passwd"),
        "raw_bytes": b"secret-bytes",
        "nan_val": math.nan,
        "inf_val": math.inf,
        "cyclic": cyclic,
        "deep": deep,
    }

    serialized = serialize_audit_details(payload)
    assert "LEAKED_STR_SECRET" not in serialized
    assert "LEAKED_REPR_SECRET" not in serialized
    assert "supersecret" not in serialized
    assert "/etc/passwd" not in serialized
    assert "/etc/shadow" not in serialized
    assert "secret-bytes" not in serialized

    decoded = json.loads(serialized)
    assert decoded["exc"] == UNSUPPORTED_VALUE
    assert decoded["obj"] == UNSUPPORTED_VALUE
    assert decoded["path"] == UNSUPPORTED_VALUE
    assert decoded["raw_bytes"] == UNSUPPORTED_VALUE
    assert decoded["nan_val"] == UNSUPPORTED_VALUE
    assert decoded["inf_val"] == UNSUPPORTED_VALUE
    assert decoded["cyclic"] == {"ok": "yes", "self": TRUNCATED_VALUE}


def test_metadata_validation_rejects_non_mapping_and_non_string_keys() -> None:
    with pytest.raises(AuditValidationError, match="mapping"):
        sanitize_metadata(["not", "a", "mapping"])  # type: ignore[arg-type]

    with pytest.raises(AuditValidationError, match="keys must be strings"):
        sanitize_metadata({123: "value"})  # type: ignore[dict-item]
