"""Async threadpool, detachment, streaming passthrough, and UI carve-out tests for ApiV1AuthMiddleware."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
import httpx

from hub.api.dependencies import AuthenticatedAdmin, DetachedSession, DetachedUser
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _setup_app(
    tmp_path: Path,
    *,
    serve_ui: bool = False,
    ui_dist_dir: Path | None = None,
) -> tuple[FastAPI, object, list[tuple[str, int]]]:
    db_file = tmp_path / "auth_async.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    raw_sf = create_session_factory(engine)
    with raw_sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    events: list[tuple[str, int]] = []

    def instrumented_sf():
        sess = raw_sf()
        events.append(("open", threading.get_ident()))
        orig_close = sess.close

        def tracked_close() -> None:
            events.append(("close", threading.get_ident()))
            return orig_close()

        sess.close = tracked_close  # type: ignore[method-assign]
        return sess

    kwargs: dict[str, object] = {
        "env": "development",
        "database_url": f"sqlite:///{db_file}",
        "cookie_secure": False,
        "serve_ui": serve_ui,
    }
    if ui_dist_dir is not None:
        kwargs["ui_dist_dir"] = ui_dist_dir

    settings = Settings(**kwargs)  # type: ignore[arg-type]
    app = create_app(settings, session_factory=instrumented_sf)  # type: ignore[arg-type]
    return app, engine, events


def test_auth_runs_and_closes_session_on_worker_thread_and_detaches_primitives(tmp_path: Path) -> None:
    app, engine, events = _setup_app(tmp_path)
    captured: dict[str, object] = {}

    @app.get("/api/v1/_test_auth_state")
    async def inspect_auth_state(request: Request) -> dict[str, object]:
        captured["loop_tid"] = threading.get_ident()
        auth = request.state.auth
        captured["auth"] = auth
        return {"ok": True, "username": auth.user.username}

    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            assert login.status_code == 200
            csrf = login.json()["csrf_token"]

            # 200 path: session opens and closes on the same worker thread (!= event-loop thread).
            events.clear()
            res_ok = client.get("/api/v1/_test_auth_state")
            assert res_ok.status_code == 200
            assert len(events) >= 2
            open_events = [tid for kind, tid in events if kind == "open"]
            close_events = [tid for kind, tid in events if kind == "close"]
            assert len(open_events) == 1
            assert len(close_events) == 1
            assert open_events[0] == close_events[0]
            assert open_events[0] != captured["loop_tid"]

            auth = captured["auth"]
            assert isinstance(auth, AuthenticatedAdmin)
            assert isinstance(auth.user, DetachedUser)
            assert isinstance(auth.session, DetachedSession)
            assert "_sa_instance_state" not in vars(auth.user)
            assert "_sa_instance_state" not in vars(auth.session)
            assert not hasattr(auth.user, "sessions")
            assert not hasattr(auth.session, "user")

            # 403 CSRF-missing path: session opens and closes on the same worker thread.
            events.clear()
            res_403 = client.post("/api/v1/apps", json={})
            assert res_403.status_code == 403
            open_403 = [tid for kind, tid in events if kind == "open"]
            close_403 = [tid for kind, tid in events if kind == "close"]
            assert len(open_403) == 1
            assert open_403 == close_403

            # 401 unauthenticated path: session is still opened and closed on the same worker thread.
            client.cookies.clear()
            events.clear()
            res_401 = client.get("/api/v1/apps", headers={"X-CSRF-Token": csrf})
            assert res_401.status_code == 401
            open_401 = [tid for kind, tid in events if kind == "open"]
            close_401 = [tid for kind, tid in events if kind == "close"]
            assert len(open_401) == 1
            assert open_401 == close_401
    finally:
        reset_session_factory()
        engine.dispose()  # type: ignore[attr-defined]


def test_pure_asgi_streaming_passthrough_and_disconnect_cancellation(tmp_path: Path) -> None:
    app, engine, _events = _setup_app(tmp_path)
    gate_chunk2 = asyncio.Event()
    cancelled = asyncio.Event()

    @app.get("/api/v1/_test_stream")
    async def test_stream() -> StreamingResponse:
        async def gen():
            try:
                yield b"chunk-1\n"
                await gate_chunk2.wait()
                yield b"chunk-2\n"
            except asyncio.CancelledError:
                cancelled.set()
                raise

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def exercise() -> None:
        # Obtain a real session cookie via httpx ASGITransport login first.
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            assert login.status_code == 200
            cookie_val = login.cookies["hub_session"]

        # Drive the full ASGI stack directly to prove unbuffered passthrough & disconnect handling.
        # (httpx.ASGITransport buffers entire ASGI responses internally.)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/_test_stream",
            "raw_path": b"/api/v1/_test_stream",
            "query_string": b"",
            "headers": [(b"cookie", f"hub_session={cookie_val}".encode("latin-1"))],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

        disconnect_event = asyncio.Event()
        sent_disconnect = False
        received_chunks: list[bytes] = []
        status_codes: list[int] = []
        first_chunk_arrived = asyncio.Event()

        async def receive():
            nonlocal sent_disconnect
            if not sent_disconnect:
                await disconnect_event.wait()
                sent_disconnect = True
                return {"type": "http.disconnect"}
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status_codes.append(message["status"])
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    received_chunks.append(body)
                    first_chunk_arrived.set()

        task = asyncio.create_task(app(scope, receive, send))
        try:
            # First chunk MUST arrive immediately while gen() is still blocked on gate_chunk2!
            await asyncio.wait_for(first_chunk_arrived.wait(), timeout=2.0)
            assert status_codes == [200]
            assert received_chunks == [b"chunk-1\n"]
            assert not task.done()

            # Simulate client disconnect; generator must be cancelled cleanly.
            disconnect_event.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            if not task.done():
                gate_chunk2.set()
                task.cancel()

        assert cancelled.is_set()

    try:
        asyncio.run(exercise())
    finally:
        reset_session_factory()
        engine.dispose()  # type: ignore[attr-defined]


def test_serve_ui_carve_out_and_api_default_deny_preserved(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html><body>hub-spa</body></html>", encoding="utf-8")

    app, engine, _events = _setup_app(tmp_path, serve_ui=True, ui_dist_dir=dist_dir)
    try:
        with TestClient(app) as client:
            assert client.get("/").status_code == 200
            assert client.get("/apps/akira").status_code == 200
            assert client.head("/apps/akira").status_code == 200
            assert client.post("/apps/akira").status_code == 401
            assert client.get("/api/v1/apps").status_code == 401
            assert client.get("/api").status_code == 401
    finally:
        reset_session_factory()
        engine.dispose()  # type: ignore[attr-defined]
