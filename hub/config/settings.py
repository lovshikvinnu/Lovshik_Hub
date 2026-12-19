"""Validated environment-based settings for Lovshik Hub."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Environment = Literal["production", "development"]

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRUE_VALUES = frozenset({"1", "true", "yes"})
_FALSE_VALUES = frozenset({"0", "false", "no"})


def _parse_bool(raw: str, var_name: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"{var_name} must be a boolean ('true'/'false'), got {raw!r}.")


def _canonicalize_projects_root(raw: str | Path) -> Path:
    """Resolve HUB_PROJECTS_ROOT to an absolute canonical path.

    Note: T1 canonicalizes only the configured root directory path. Application
    directory verification and bind-mount containment checks belong to T6.
    """
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError("HUB_PROJECTS_ROOT must be a non-empty valid path.")
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        expanded = (_DEFAULT_REPO_ROOT / expanded).resolve(strict=False)
    return Path(os.path.realpath(expanded))


class Settings(BaseModel):
    """Immutable, validated control-plane configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    env: Environment = "production"
    database_url: str = "sqlite:///data/hub.db"
    projects_root: Path = Field(default_factory=lambda: _canonicalize_projects_root("projects"))
    cookie_name: str = "hub_session"
    cookie_httponly: Literal[True] = True
    cookie_samesite: Literal["lax"] = "lax"
    cookie_secure: bool = True
    session_absolute_hours: int = 12
    session_idle_minutes: int = Field(default=30, ge=1, le=720)

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or "\x00" in stripped:
            raise ValueError("HUB_DATABASE_URL must not be empty.")
        if not stripped.startswith("sqlite:///"):
            raise ValueError("HUB_DATABASE_URL must use the 'sqlite:///' scheme in M1.")
        return stripped

    @field_validator("projects_root", mode="before")
    @classmethod
    def _validate_projects_root(cls, value: str | Path) -> Path:
        return _canonicalize_projects_root(value)

    @model_validator(mode="after")
    def _validate_cookie_security_policy(self) -> Settings:
        if self.env == "production" and not self.cookie_secure:
            raise ValueError(
                "Insecure session cookies (HUB_COOKIE_SECURE=false) are forbidden when HUB_ENV=production."
            )
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build validated Settings from environment variables."""
        source = os.environ if environ is None else environ

        kwargs: dict[str, object] = {}

        if "HUB_ENV" in source:
            kwargs["env"] = source["HUB_ENV"].strip().lower()
        if "HUB_DATABASE_URL" in source:
            kwargs["database_url"] = source["HUB_DATABASE_URL"]
        if "HUB_PROJECTS_ROOT" in source:
            kwargs["projects_root"] = source["HUB_PROJECTS_ROOT"]
        if "HUB_COOKIE_SECURE" in source:
            kwargs["cookie_secure"] = _parse_bool(source["HUB_COOKIE_SECURE"], "HUB_COOKIE_SECURE")
        if "HUB_SESSION_IDLE_MINUTES" in source:
            raw_idle = source["HUB_SESSION_IDLE_MINUTES"].strip()
            try:
                kwargs["session_idle_minutes"] = int(raw_idle)
            except ValueError as exc:
                raise ValueError(f"HUB_SESSION_IDLE_MINUTES must be an integer, got {raw_idle!r}.") from exc

        return cls(**kwargs)


def get_settings() -> Settings:
    """Return validated settings from the current process environment."""
    return Settings.from_env()
