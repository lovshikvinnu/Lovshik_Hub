"""Argon2id password hashing, verification, and username/password policy."""

from __future__ import annotations

import re

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from hub.auth.exceptions import AuthPolicyError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")

# Supported secure Argon2id defaults from argon2-cffi (RFC 9106 recommended).
_PASSWORD_HASHER = PasswordHasher(type=Type.ID)

# Precomputed valid Argon2id hash used to equalize verification timing on unknown/inactive accounts.
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("lovshik-hub-dummy-timing-equalizer-value")


def validate_username(username: str) -> str:
    """Validate and normalize an administrator username."""
    if not isinstance(username, str):
        raise AuthPolicyError("Username must be a string.")
    cleaned = username.strip()
    if not USERNAME_PATTERN.fullmatch(cleaned):
        raise AuthPolicyError(
            "Username must be 3-64 characters, start with an alphanumeric character, "
            "and contain only letters, digits, '.', '_', or '-'."
        )
    return cleaned


def validate_password(password: str) -> str:
    """Validate M1 password policy without silently truncating or modifying input."""
    if not isinstance(password, str):
        raise AuthPolicyError("Password must be a string.")
    if not password or not password.strip():
        raise AuthPolicyError("Password must not be empty or whitespace-only.")
    if "\x00" in password:
        raise AuthPolicyError("Password must not contain NUL bytes.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise AuthPolicyError(
            f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
        )
    return password


def hash_password(password: str) -> str:
    """Validate password policy and return an Argon2id password hash."""
    validated = validate_password(password)
    return _PASSWORD_HASHER.hash(validated)


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify ``password`` against an Argon2id ``stored_hash`` in constant time."""
    if (
        not isinstance(password, str)
        or not isinstance(stored_hash, str)
        or not password
        or len(password) > MAX_PASSWORD_LENGTH
        or "\x00" in password
        or not stored_hash.startswith("$argon2id$")
    ):
        return False

    try:
        return bool(_PASSWORD_HASHER.verify(stored_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError, ValueError):
        return False


def verify_dummy_password(password: str) -> None:
    """Perform dummy Argon2id verification work to reduce username-enumeration timing."""
    candidate = password if isinstance(password, str) and password and len(password) <= MAX_PASSWORD_LENGTH else "dummy"
    try:
        _PASSWORD_HASHER.verify(_DUMMY_PASSWORD_HASH, candidate)
    except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError, ValueError):
        pass
