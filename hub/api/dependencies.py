"""FastAPI dependencies for settings, database sessions, peer IP, and auth."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
import logging

from fastapi import Request
from sqlalchemy.orm import sessionmaker

from hub.api.middleware import get_request_id
from hub.auth.service import validate_session_and_csrf
from hub.config.settings import Settings, get_settings
from hub.db.models.session import Session
from hub.db.models.user import User
from hub.db.session import OrmSession, get_db, yield_db_session

logger = logging.getLogger(__name__)

CSRF_HEADER_NAME = "X-CSRF-Token"
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True)
class DetachedUser:
    """Plain detached admin user snapshot with zero SQLAlchemy ORM state."""

    id: str
    username: str
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class DetachedSession:
    """Plain detached session snapshot with zero SQLAlchemy ORM state."""

    id: str
    user_id: str
    csrf_token_hash: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    ip_address: str | None
    user_agent: str | None


@dataclass(frozen=True)
class AuthenticatedAdmin:
    """Verified administrator identity and active session (strictly detached primitives)."""

    user: DetachedUser
    session: DetachedSession


def detach_authenticated_admin(user: User, session_record: Session) -> AuthenticatedAdmin:
    """Copy scalar fields out of ORM instances before closing the worker ``OrmSession``."""
    return AuthenticatedAdmin(
        user=DetachedUser(
            id=user.id,
            username=user.username,
            role=user.role,
            is_active=bool(user.is_active),
            created_at=user.created_at,
            updated_at=user.updated_at,
        ),
        session=DetachedSession(
            id=session_record.id,
            user_id=session_record.user_id,
            csrf_token_hash=session_record.csrf_token_hash,
            created_at=session_record.created_at,
            last_seen_at=session_record.last_seen_at,
            expires_at=session_record.expires_at,
            revoked_at=session_record.revoked_at,
            ip_address=session_record.ip_address,
            user_agent=session_record.user_agent,
        ),
    )


def get_app_settings(request: Request) -> Settings:
    """Return validated settings attached to the FastAPI application."""
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


def resolve_session_factory(request: Request) -> sessionmaker[OrmSession] | None:
    """Return the app-bound session factory when configured, else None."""
    factory = getattr(request.app.state, "session_factory", None)
    return factory if callable(factory) else None


def get_client_ip(request: Request) -> str | None:
    """Return the ASGI connection peer address without trusting forwarding headers.

    Over Unix domain sockets (UDS), ASGI servers may supply ``client=None``, an
    empty host, or a socket path; all normalize safely to ``None``.
    """
    client = request.client
    if client is None:
        return None
    raw_host = getattr(client, "host", None)
    if not isinstance(raw_host, str):
        return None
    host = raw_host.strip()
    if not host or host.startswith("/") or host.lower().startswith("unix:"):
        return None
    return host[:45]


def get_request_db(request: Request) -> Iterator[OrmSession]:
    """Yield an explicit-commit ``OrmSession`` honoring app overrides and state factory."""
    override = request.app.dependency_overrides.get(get_db)
    if override is not None:
        result = override()
        if hasattr(result, "__next__"):
            yield from result
        else:
            yield result
        return

    app_factory = resolve_session_factory(request)
    if app_factory is not None:
        yield from yield_db_session(app_factory)
        return

    yield from get_db()


def finalize_request_db(
    db_gen: Iterator[OrmSession],
    *,
    primary_error: BaseException | None,
    request_id: str | None,
) -> None:
    """Finalize ``db_gen`` once, ensuring rollback on error without masking ``primary_error``."""
    if primary_error is not None:
        try:
            db_gen.throw(primary_error)  # type: ignore[attr-defined]
        except BaseException as exc:
            if exc is not primary_error:
                logger.exception(
                    "Database session cleanup failed after error for request_id=%s",
                    request_id,
                )
        finally:
            try:
                db_gen.close()  # type: ignore[attr-defined]
            except Exception:
                logger.exception(
                    "Database generator close failed after error for request_id=%s",
                    request_id,
                )
        return

    try:
        next(db_gen)
    except StopIteration:
        return
    except Exception:
        logger.exception(
            "Database session cleanup failed for request_id=%s",
            request_id,
        )
        raise
    finally:
        try:
            db_gen.close()  # type: ignore[attr-defined]
        except Exception:
            logger.exception(
                "Database generator close failed for request_id=%s",
                request_id,
            )


def authenticate_request(
    request: Request,
    db: OrmSession,
    *,
    settings: Settings,
) -> AuthenticatedAdmin:
    """Validate session cookie and CSRF header for ``request``, caching on ``request.state``."""
    cached = getattr(request.state, "auth", None)
    if isinstance(cached, AuthenticatedAdmin):
        return cached

    user, session_record = validate_session_and_csrf(
        db,
        raw_session_token=request.cookies.get(settings.cookie_name),
        raw_csrf_token=request.headers.get(CSRF_HEADER_NAME),
        require_csrf=request.method.upper() in STATE_CHANGING_METHODS,
        settings=settings,
    )
    auth = detach_authenticated_admin(user, session_record)
    request.state.auth = auth
    return auth


def require_authenticated_admin(request: Request) -> AuthenticatedAdmin:
    """FastAPI dependency requiring an active authenticated admin session (and CSRF)."""
    cached = getattr(request.state, "auth", None)
    if isinstance(cached, AuthenticatedAdmin):
        return cached

    settings = get_app_settings(request)
    request_id = get_request_id(request)
    db_gen = get_request_db(request)
    primary_error: BaseException | None = None
    try:
        db = next(db_gen)
        return authenticate_request(request, db, settings=settings)
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        finalize_request_db(
            db_gen,
            primary_error=primary_error,
            request_id=request_id,
        )
