"""Tests for Argon2id password policy, token generation, and constant-time comparison."""

from __future__ import annotations

import hashlib
from unittest.mock import patch

import pytest

from hub.auth import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuthPolicyError,
    constant_time_hash_equals,
    generate_opaque_token,
    hash_password,
    hash_token,
    validate_password,
    validate_username,
    verify_dummy_password,
    verify_password,
)


def test_password_policy_accepts_valid_and_rejects_short_long_empty_without_truncation() -> None:
    exact_min = "A" * MIN_PASSWORD_LENGTH
    exact_max = "B" * MAX_PASSWORD_LENGTH
    assert validate_password(exact_min) == exact_min
    assert validate_password(exact_max) == exact_max

    # Leading/trailing spaces are preserved (never stripped) if non-whitespace content exists
    with_spaces = "  passphrase with spaces  "
    assert validate_password(with_spaces) == with_spaces

    for invalid in ("", "   ", "\t\n", "short11char", "X" * (MAX_PASSWORD_LENGTH + 1), "abc\x00" + "Z" * 12):
        with pytest.raises(AuthPolicyError):
            validate_password(invalid)


def test_argon2id_hashing_and_constant_time_verification_without_truncation() -> None:
    base = "A" * (MAX_PASSWORD_LENGTH - 1)
    pw1 = base + "1"
    pw2 = base + "2"

    stored = hash_password(pw1)
    assert stored.startswith("$argon2id$")
    assert pw1 not in stored

    assert verify_password(pw1, stored) is True
    assert verify_password(pw2, stored) is False
    assert verify_password("wrong-password-123", stored) is False
    assert verify_password("X" * (MAX_PASSWORD_LENGTH + 1), stored) is False

    # Malformed or non-Argon2id hashes fail safely without raising exceptions
    for bad_hash in ("", "not-a-hash", "$2b$12$abcdefghijklmnopqrstuv", "$argon2i$v=19$m=65536,t=3,p=4$x$y"):
        assert verify_password(pw1, bad_hash) is False

    verify_dummy_password("anything-at-all-123")


def test_username_validation_policy() -> None:
    assert validate_username("  admin_01 ") == "admin_01"
    for bad in ("", "ab", ".bad", "-bad", "admin user", "a" * 65):
        with pytest.raises(AuthPolicyError):
            validate_username(bad)


def test_opaque_tokens_sha256_hashing_and_constant_time_compare() -> None:
    t1 = generate_opaque_token()
    t2 = generate_opaque_token()
    assert t1 != t2
    assert len(t1) >= 32

    digest = hash_token(t1)
    assert digest == hashlib.sha256(t1.encode("utf-8")).hexdigest()
    assert len(digest) == 64

    with patch("hub.auth.tokens.hmac.compare_digest", return_value=True) as mock_cmp:
        assert constant_time_hash_equals(digest, digest) is True
        mock_cmp.assert_called_once_with(digest.encode("utf-8"), digest.encode("utf-8"))
