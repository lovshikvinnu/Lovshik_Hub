"""Pydantic request and response schemas for M1 single-admin authentication."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """Credentials submitted to ``POST /api/v1/auth/login``."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class AuthUserResponse(BaseModel):
    """Safe public representation of the authenticated administrator."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    username: str
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AuthSessionMetadata(BaseModel):
    """Non-secret metadata for the active server-side session."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


class LoginResponse(BaseModel):
    """Response returned once upon successful login (never includes session token)."""

    model_config = ConfigDict(extra="forbid")

    user: AuthUserResponse
    csrf_token: str
    expires_at: datetime


class AuthMeResponse(BaseModel):
    """Response returned by ``GET /api/v1/auth/me``."""

    model_config = ConfigDict(extra="forbid")

    user: AuthUserResponse
    session: AuthSessionMetadata
    csrf_token: str


class LogoutResponse(BaseModel):
    """Response returned by ``POST /api/v1/auth/logout``."""

    model_config = ConfigDict(extra="forbid")

    status: str = "logged_out"
