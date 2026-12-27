"""Secret provider seam for M2 (NullSecretProvider; SOPS/age arrives in M3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class MissingRequiredSecretsError(RuntimeError):
    """Raised when an application declares required secrets that cannot be resolved."""

    def __init__(self, missing_keys: Sequence[str]) -> None:
        self.missing_keys: tuple[str, ...] = tuple(sorted(set(missing_keys)))
        joined = ", ".join(self.missing_keys)
        super().__init__(
            f"Missing required secret(s): {joined}. Secret injection is unavailable in M2."
        )


class SecretProvider(Protocol):
    """Interface for resolving runtime secrets required by a deployed application."""

    def resolve_secrets(self, app_id: str, required_keys: Sequence[str]) -> dict[str, str]:
        """Return a mapping of secret key -> plaintext value, or raise if unavailable."""
        ...


class NullSecretProvider:
    """M2 placeholder secret provider that succeeds only when no secrets are required."""

    def resolve_secrets(self, app_id: str, required_keys: Sequence[str]) -> dict[str, str]:
        del app_id
        if required_keys:
            raise MissingRequiredSecretsError(required_keys)
        return {}
