"""Browser authentication endpoints (login, logout, current-user)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from hub.api.dependencies import (
    AuthenticatedAdmin,
    get_app_settings,
    get_client_ip,
    get_request_db,
    require_authenticated_admin,
    resolve_session_factory,
)
from hub.api.middleware import get_request_id
from hub.auth.service import (
    authenticate_login,
    recover_csrf_token_for_session,
    revoke_session_logout,
)
from hub.config.settings import Settings
from hub.db.models.session import Session
from hub.db.session import OrmSession
from hub.schemas.auth import (
    AuthMeResponse,
    AuthSessionMetadata,
    AuthUserResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
)

public_auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
protected_auth_router = APIRouter(prefix="/auth", tags=["auth"])


def _set_session_cookie(
    response: Response,
    *,
    token: str,
    expires_at: datetime,
    settings: Settings,
) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.session_absolute_hours * 3600,
        expires=expires_at,
        path="/",
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )


def _clear_session_cookie(response: Response, *, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )


@public_auth_router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LoginResponse:
    """Authenticate single admin credentials and issue HttpOnly session cookie + CSRF token."""
    result = authenticate_login(
        db,
        username=payload.username,
        password=payload.password,
        settings=settings,
        request_id=get_request_id(request),
        source_ip=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        audit_session_factory=resolve_session_factory(request),
    )
    _set_session_cookie(
        response,
        token=result.raw_session_token,
        expires_at=result.session.expires_at,
        settings=settings,
    )
    return LoginResponse(
        user=AuthUserResponse.model_validate(result.user),
        csrf_token=result.raw_csrf_token,
        expires_at=result.session.expires_at,
    )


@protected_auth_router.post("/logout", response_model=LogoutResponse)
def logout(
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    db: Annotated[OrmSession, Depends(get_request_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LogoutResponse:
    """Revoke the active server-side session and clear the session cookie."""
    session_in_db = db.get(Session, auth.session.id)
    if session_in_db is not None:
        revoke_session_logout(
            db,
            user=auth.user,
            session_record=session_in_db,
            request_id=get_request_id(request),
            source_ip=get_client_ip(request),
        )
    _clear_session_cookie(response, settings=settings)
    return LogoutResponse()


@protected_auth_router.get("/me", response_model=AuthMeResponse)
def get_me(
    request: Request,
    response: Response,
    auth: Annotated[AuthenticatedAdmin, Depends(require_authenticated_admin)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthMeResponse:
    """Return the authenticated administrator profile, session metadata, and derived CSRF token."""
    csrf_token = recover_csrf_token_for_session(
        raw_session_token=request.cookies.get(settings.cookie_name),
        session_record=auth.session,
    )
    response.headers["Cache-Control"] = "no-store"
    return AuthMeResponse(
        user=AuthUserResponse.model_validate(auth.user),
        session=AuthSessionMetadata.model_validate(auth.session),
        csrf_token=csrf_token,
    )
