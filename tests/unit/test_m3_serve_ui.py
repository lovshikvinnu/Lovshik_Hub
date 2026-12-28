"""Unit tests for M3 HUB_SERVE_UI static serving and ApiV1AuthMiddleware carve-out."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from hub.app import create_app
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"


def _make_db(tmp_path: Path):
    db_file = tmp_path / "ui.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    return db_file, engine, sf


def _create_dist(tmp_path: Path) -> tuple[Path, Path]:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>Lovshik Hub SPA</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('hub');", encoding="utf-8")
    (dist_dir / ".env").write_text("SECRET=should-never-serve", encoding="utf-8")

    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("OUTSIDE-SECRET-DATA", encoding="utf-8")
    (dist_dir / "leak.txt").symlink_to(outside_secret)
    return dist_dir, outside_secret


def _assert_security_headers(headers) -> None:
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "same-origin"
    csp = headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp


def test_serve_ui_false_keeps_all_ui_routes_default_deny(tmp_path: Path) -> None:
    db_file, engine, sf = _make_db(tmp_path)
    try:
        settings = Settings(
            env="development",
            database_url=f"sqlite:///{db_file}",
            cookie_secure=False,
            serve_ui=False,
        )
        app = create_app(settings, session_factory=sf)
        assert not any("CORSMiddleware" in repr(m.cls) for m in app.user_middleware)
        with TestClient(app) as client:
            for path in ("/", "/login", "/apps", "/api/v1/apps"):
                resp = client.get(path)
                assert resp.status_code == 401
                assert resp.json()["code"] == "AUTH_REQUIRED"
    finally:
        reset_session_factory()
        engine.dispose()


def test_serve_ui_true_allows_spa_and_assets_while_blocking_api_mutations_and_traversal(
    tmp_path: Path,
) -> None:
    db_file, engine, sf = _make_db(tmp_path)
    dist_dir, _outside = _create_dist(tmp_path)
    try:
        settings = Settings(
            env="development",
            database_url=f"sqlite:///{db_file}",
            cookie_secure=False,
            serve_ui=True,
            ui_dist_dir=dist_dir,
        )
        app = create_app(settings, session_factory=sf)
        assert not any("CORSMiddleware" in repr(m.cls) for m in app.user_middleware)

        with TestClient(app) as client:
            # SPA shell routes (GET and HEAD)
            for path in ("/", "/login", "/apps/akira", "/routes", "/audit-logs"):
                r = client.get(path)
                assert r.status_code == 200
                assert "Lovshik Hub SPA" in r.text
                assert r.headers.get("Cache-Control") == "no-store"
                _assert_security_headers(r.headers)

            h = client.head("/")
            assert h.status_code == 200
            assert h.headers.get("Cache-Control") == "no-store"
            _assert_security_headers(h.headers)

            # Static asset gets immutable caching + security headers
            asset = client.get("/assets/app.js")
            assert asset.status_code == 200
            assert "console.log('hub')" in asset.text
            assert asset.headers.get("Cache-Control") == "public, max-age=31536000, immutable"
            _assert_security_headers(asset.headers)

            # Missing asset returns 404 (not index.html)
            missing_asset = client.get("/assets/missing.js")
            assert missing_asset.status_code == 404
            assert "Lovshik Hub SPA" not in missing_asset.text

            # /api namespace stays strictly default-deny
            for api_path in ("/api", "/api/v1/apps", "/api/v1/auth/me", "/api/nonexistent"):
                r_api = client.get(api_path)
                assert r_api.status_code == 401
                assert r_api.json()["code"] == "AUTH_REQUIRED"

            # Mutating methods on UI paths stay strictly default-deny
            for method, path in (("POST", "/login"), ("DELETE", "/apps")):
                r_mut = client.request(method, path)
                assert r_mut.status_code == 401
                assert r_mut.json()["code"] == "AUTH_REQUIRED"

            # Traversal, dotfiles, and symlinks escaping dist_dir never leak contents
            for bad_path in ("/%2e%2e/secret.txt", "/.env", "/leak.txt"):
                r_bad = client.get(bad_path)
                assert r_bad.status_code in (400, 404)
                assert "OUTSIDE-SECRET-DATA" not in r_bad.text
                assert "SECRET=should-never-serve" not in r_bad.text

            # Note: httpx normalizes /../../etc/passwd client-side to /etc/passwd; verify both
            # client-side and raw unnormalized ASGI scope never return /etc/passwd contents.
            r_norm = client.get("/../../etc/passwd")
            assert "root:x:0:0" not in r_norm.text

            import asyncio

            raw_status: int | None = None
            raw_body = bytearray()

            async def _call_raw_traversal() -> None:
                nonlocal raw_status
                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": "/../../etc/passwd",
                    "raw_path": b"/../../etc/passwd",
                    "query_string": b"",
                    "headers": [],
                    "client": ("127.0.0.1", 12345),
                    "server": ("testserver", 80),
                }

                async def _receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _send(message):
                    nonlocal raw_status
                    if message["type"] == "http.response.start":
                        raw_status = message["status"]
                    elif message["type"] == "http.response.body":
                        raw_body.extend(message.get("body", b""))

                await app(scope, _receive, _send)

            asyncio.run(_call_raw_traversal())
            assert raw_status in (400, 404)
            assert b"root:x:0:0" not in raw_body
    finally:
        reset_session_factory()
        engine.dispose()


def test_serve_ui_true_missing_dist_boots_cleanly(tmp_path: Path) -> None:
    db_file, engine, sf = _make_db(tmp_path)
    try:
        settings = Settings(
            env="development",
            database_url=f"sqlite:///{db_file}",
            cookie_secure=False,
            serve_ui=True,
            ui_dist_dir=tmp_path / "does-not-exist",
        )
        app = create_app(settings, session_factory=sf)
        with TestClient(app) as client:
            r = client.get("/health")
            assert r.status_code == 200
            assert client.get("/api/v1/apps").status_code == 401
    finally:
        reset_session_factory()
        engine.dispose()
