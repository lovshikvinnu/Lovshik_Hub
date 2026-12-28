"""Opaque session/CSRF token generation, SHA-256 hashing, and constant-time comparison."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets


def generate_opaque_token() -> str:
    """Generate a cryptographically random 256-bit URL-safe opaque token."""
    return secrets.token_urlsafe(32)


def derive_csrf_token(raw_session_token: str, session_id: str) -> str:
    """Derive a deterministic per-session CSRF token from the session cookie and ID."""
    digest = hmac.new(
        raw_session_token.encode("utf-8"),
        f"lovshik-hub-csrf-v1:{session_id}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def hash_token(raw_token: str) -> str:
    """Return the lowercase 64-character SHA-256 hex digest of ``raw_token``."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def constant_time_hash_equals(hash_a: str, hash_b: str) -> bool:
    """Compare two hex digests in constant time using ``hmac.compare_digest``."""
    if not isinstance(hash_a, str) or not isinstance(hash_b, str):
        return False
    return hmac.compare_digest(hash_a.encode("utf-8"), hash_b.encode("utf-8"))
