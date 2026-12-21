"""Domain exceptions for Lovshik Hub authentication and CLI bootstrap."""

from __future__ import annotations


class AuthError(RuntimeError):
    """Base error for authentication and credential policy operations."""


class AuthPolicyError(AuthError, ValueError):
    """Raised when a username or password violates M1 policy rules."""


class AdminAlreadyExistsError(AuthError):
    """Raised when bootstrapping an admin while an admin user already exists."""


class AdminNotFoundError(AuthError):
    """Raised when rotating password for a nonexistent admin account."""


class InactiveAdminError(AuthError):
    """Raised when rotating password for a deactivated admin account."""
