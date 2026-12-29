"""Unit tests for UDS peer IP handling in get_client_ip and auth/audit logging."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
import httpx
import pytest
from sqlalchemy import select
from starlette.requests import Request

from hub.api.dependencies import get_client_ip
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models import AuditEvent, Session

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _make_request(
    *,
    client: tuple[str, int] | None,
    headers: dict[str, str] | None = None,
) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/auth/me",
        "headers": raw_headers,
        "client": client,
    }
    return Request(scope)


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (None, None),
        (("", 0), None),
        (("   ", 0), None),
        (("/run/lovshik-hub-web/hub-api.sock", 0), None),
        (("unix:/run/lovshik-hub-web/hub-api.sock", 0), None),
        (("UNIX:///run/lovshik-hub-web/hub-api.sock", 0), None),
        (("10.0.0.5", 43210), "10.0.0.5"),
        (("2001:db8::1", 43210), "2001:db8::1"),
        (("1" * 60, 1234), "1" * 45),
    ],
)
def test_get_client_ip_uds_and_ignores_forwarding_headers(
    client: tuple[str, int] | None,
    expected: str | None,
) -> None:
    req = _make_request(
        client=client,
        headers={
            "X-Forwarded-For": "203.0.113.99, 198.51.100.1",
            "X-Real-IP": "203.0.113.88",
        },
    )
    assert get_client_ip(req) == expected


@pytest.mark.anyio
async def test_login_over_uds_client_none_writes_null_source_ip_without_crashing(
    tmp_path: Path,
) -> None:
    reset_session_factory()
    db_file = tmp_path / "uds.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    settings = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
        }
    )
    app = create_app(settings, session_factory=sf)

    # Custom ASGI wrapper forcing scope["client"] = None (as Uvicorn may send over UDS).
    async def _uds_app(scope, receive, send):
        if scope["type"] == "http":
            scope = dict(scope)
            scope["client"] = None
        await app(scope, receive, send)

    try:
        transport = httpx.ASGITransport(app=_uds_app)
        async with httpx.AsyncClient(transport=transport, base_url="https://hub.internal.example.invalid") as client:
            resp = await client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "AdminPassword!2026"},
                headers={
                    "X-Forwarded-For": "203.0.113.99",
                    "X-Real-IP": "203.0.113.88",
                },
            )
            assert resp.status_code == 200
            with sf() as db:
                sess = db.scalars(select(Session)).one()
                assert sess.ip_address is None
                ev = db.scalars(
                    select(AuditEvent).where(AuditEvent.action == "auth.login.success")
                ).one()
                assert ev.source_ip is None
    finally:
        engine.dispose()
        reset_session_factory()
