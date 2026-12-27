"""Unit tests for M1 Task T1: settings, request-ID middleware, and RFC 9457 errors."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from hub.api.errors import (
    ERROR_REGISTRY,
    PROBLEM_MEDIA_TYPE,
    ErrorCode,
    HubAPIError,
    _format_validation_errors,
    register_exception_handlers,
)
from hub.api.middleware import RequestIDMiddleware, get_request_id
from hub.config.settings import Settings
from hub.schemas.common import ErrorDetail, ProblemDetails


class _EchoPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int
    secret_note: str | None = None

    @field_validator("secret_note")
    @classmethod
    def _reject_banned(cls, value: str | None) -> str | None:
        if value == "TRIGGER_SENSITIVE_VALIDATOR":
            raise ValueError("secret_note leaked submitted value: TRIGGER_SENSITIVE_VALIDATOR")
        return value


def test_settings_secure_defaults() -> None:
    settings = Settings.from_env({})
    assert settings.env == "production"
    assert settings.database_url == "sqlite:///data/hub.db"
    assert settings.cookie_httponly is True
    assert settings.cookie_samesite == "lax"
    assert settings.cookie_secure is True
    assert settings.session_absolute_hours == 12
    assert settings.session_idle_minutes == 30
    assert settings.projects_root.is_absolute()


def test_production_rejects_insecure_cookies() -> None:
    with pytest.raises(ValueError, match="HUB_COOKIE_SECURE=false"):
        Settings.from_env({"HUB_ENV": "production", "HUB_COOKIE_SECURE": "false"})

    with pytest.raises(ValueError, match="HUB_COOKIE_SECURE=false"):
        Settings.from_env({"HUB_COOKIE_SECURE": "0"})


def test_development_allows_explicit_insecure_cookies() -> None:
    settings = Settings.from_env({"HUB_ENV": "development", "HUB_COOKIE_SECURE": "false"})
    assert settings.env == "development"
    assert settings.cookie_secure is False
    assert settings.cookie_httponly is True
    assert settings.cookie_samesite == "lax"


def test_settings_invalid_values_rejected() -> None:
    with pytest.raises(ValueError, match="boolean"):
        Settings.from_env({"HUB_ENV": "development", "HUB_COOKIE_SECURE": "maybe"})

    with pytest.raises(ValueError, match="sqlite:///"):
        Settings.from_env({"HUB_DATABASE_URL": "postgresql://localhost/hub"})

    with pytest.raises(ValueError, match="integer"):
        Settings.from_env({"HUB_SESSION_IDLE_MINUTES": "abc"})

    with pytest.raises(ValueError):
        Settings.from_env({"HUB_SESSION_IDLE_MINUTES": "0"})


def test_projects_root_canonicalization(tmp_path: Path) -> None:
    real_base = tmp_path / "real_base"
    real_base.mkdir()
    target_projects = real_base / "projects"
    target_projects.mkdir()

    symlink_base = tmp_path / "link_base"
    symlink_base.symlink_to(real_base, target_is_directory=True)

    unnormalized = symlink_base / "sub" / ".." / "projects"
    settings = Settings.from_env({"HUB_PROJECTS_ROOT": str(unnormalized)})

    assert settings.projects_root == Path(os.path.realpath(target_projects))
    assert settings.projects_root.is_absolute()


def test_projects_root_rejects_empty_or_nul() -> None:
    with pytest.raises(ValueError, match="HUB_PROJECTS_ROOT"):
        Settings.from_env({"HUB_PROJECTS_ROOT": "   "})

    with pytest.raises(ValueError, match="HUB_PROJECTS_ROOT"):
        Settings.from_env({"HUB_PROJECTS_ROOT": "/tmp/bad\x00path"})


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)

    @app.get("/ok")
    def ok_route() -> dict[str, str | None]:
        return {"request_id": get_request_id()}

    @app.get("/query")
    def query_route(limit: int = 50) -> dict[str, int]:
        return {"limit": limit}

    @app.post("/echo")
    def echo_route(payload: _EchoPayload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/sensitive-http-error")
    def sensitive_http_error_route() -> None:
        raise StarletteHTTPException(
            status_code=401,
            detail="SQLite DB failure at /var/lib/lovshik/hub.db for user=admin",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.get("/http-500")
    def http_500_route() -> None:
        raise StarletteHTTPException(
            status_code=500,
            detail="sensitive message",
            headers={"X-Original-Header": "preserved"},
        )

    @app.get("/http-502")
    def http_502_route() -> None:
        raise StarletteHTTPException(
            status_code=502,
            detail="upstream internal address 10.0.0.5",
            headers={"Retry-After": "30"},
        )

    @app.get("/domain-error")
    def domain_error_route() -> None:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "Manifest validation failed.",
            errors=[ErrorDetail(field="runtime.internal_port", issue="Must be between 1 and 65535.")],
        )

    @app.get("/boom")
    def crash_route() -> None:
        raise RuntimeError("sensitive internal trace")

    @app.websocket("/ws")
    async def ws_route(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json(
            {
                "state_request_id": getattr(websocket.state, "request_id", None),
                "ctx_request_id": get_request_id(),
            }
        )
        await websocket.close()

    return app


def test_request_id_generation_and_validation() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")

    # Missing header generates req_<uuid-hex>
    res1 = client.get("/ok")
    assert res1.status_code == 200
    generated = res1.headers["X-Request-ID"]
    assert generated.startswith("req_")
    assert len(generated) == 36
    assert res1.json()["request_id"] == generated
    assert get_request_id() is None

    # Valid incoming header is preserved
    res2 = client.get("/ok", headers={"X-Request-ID": "client.req-123_abc"})
    assert res2.status_code == 200
    assert res2.headers["X-Request-ID"] == "client.req-123_abc"
    assert res2.json()["request_id"] == "client.req-123_abc"

    # Invalid incoming header (spaces / special chars / overlength) is replaced
    for bad_id in ["bad id with spaces", "bad/slash", "-leading-dash", "a" * 65]:
        res_bad = client.get("/ok", headers={"X-Request-ID": bad_id})
        assert res_bad.status_code == 200
        new_id = res_bad.headers["X-Request-ID"]
        assert new_id != bad_id
        assert new_id.startswith("req_")


def test_rfc9457_error_responses_and_request_id_propagation() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver", raise_server_exceptions=False)

    # 1. Domain HubAPIError -> 422 application/problem+json
    res_domain = client.get("/domain-error", headers={"X-Request-ID": "trace-422"})
    assert res_domain.status_code == 422
    assert res_domain.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_domain.headers["X-Request-ID"] == "trace-422"
    parsed = ProblemDetails.model_validate(res_domain.json())
    assert parsed.type == "urn:lovshik-hub:problem:manifest-validation-failed"
    assert parsed.title == "Manifest Validation Failed"
    assert parsed.status == 422
    assert parsed.instance == "/domain-error"
    assert parsed.code == "MANIFEST_VALIDATION_FAILED"
    assert parsed.request_id == "trace-422"
    assert parsed.errors == [ErrorDetail(field="runtime.internal_port", issue="Must be between 1 and 65535.")]

    # 2. Malformed JSON & invalid query param -> 400 INVALID_REQUEST
    res_bad_json = client.post(
        "/echo",
        content="{not-json",
        headers={"content-type": "application/json", "X-Request-ID": "trace-400-json"},
    )
    assert res_bad_json.status_code == 400
    assert res_bad_json.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_bad_json.json()["code"] == "INVALID_REQUEST"
    assert res_bad_json.json()["request_id"] == "trace-400-json"

    res_bad_query = client.get("/query?limit=notanint", headers={"X-Request-ID": "trace-400-query"})
    assert res_bad_query.status_code == 400
    assert res_bad_query.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_bad_query.json()["code"] == "INVALID_REQUEST"
    assert res_bad_query.json()["request_id"] == "trace-400-query"

    # 3. Unknown route -> 404 RESOURCE_NOT_FOUND
    res_404 = client.get("/does-not-exist", headers={"X-Request-ID": "trace-404"})
    assert res_404.status_code == 404
    assert res_404.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_404.json()["type"] == "urn:lovshik-hub:problem:resource-not-found"
    assert res_404.json()["code"] == "RESOURCE_NOT_FOUND"
    assert res_404.json()["request_id"] == "trace-404"

    # 4. Unhandled exception -> 500 INTERNAL_ERROR without leaking exception details
    res_500 = client.get("/boom", headers={"X-Request-ID": "trace-500"})
    assert res_500.status_code == 500
    assert res_500.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_500.headers["X-Request-ID"] == "trace-500"
    body_500 = res_500.json()
    assert body_500["type"] == "urn:lovshik-hub:problem:internal-error"
    assert body_500["code"] == "INTERNAL_ERROR"
    assert body_500["request_id"] == "trace-500"
    assert "sensitive internal trace" not in res_500.text
    assert get_request_id() is None


def test_http_exception_suppresses_sensitive_detail_and_preserves_headers() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")

    # 401 with sensitive internal detail + WWW-Authenticate header
    res_401 = client.get("/sensitive-http-error", headers={"X-Request-ID": "trace-401"})
    assert res_401.status_code == 401
    assert res_401.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_401.headers["WWW-Authenticate"] == "Bearer"
    assert res_401.headers["X-Request-ID"] == "trace-401"
    body = res_401.json()
    assert body["detail"] == "Authentication required."
    assert body["code"] == "AUTH_REQUIRED"
    assert body["request_id"] == "trace-401"
    assert "/var/lib/lovshik/hub.db" not in res_401.text
    assert "SQLite" not in res_401.text

    # 405 Method Not Allowed preserves Allow header with safe detail
    res_405 = client.post("/ok", headers={"X-Request-ID": "trace-405"})
    assert res_405.status_code == 405
    assert "Allow" in res_405.headers
    assert res_405.headers["X-Request-ID"] == "trace-405"
    assert res_405.json()["detail"] == "HTTP method not allowed."


def test_http_5xx_exception_maps_to_internal_error_safely() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")

    # Explicit StarletteHTTPException(status_code=500, detail="sensitive message")
    res_500 = client.get("/http-500", headers={"X-Request-ID": "trace-http-500"})
    assert res_500.status_code == 500
    assert res_500.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res_500.headers["X-Request-ID"] == "trace-http-500"
    assert res_500.headers["X-Original-Header"] == "preserved"
    body_500 = res_500.json()
    assert body_500["status"] == 500
    assert body_500["code"] == "INTERNAL_ERROR"
    assert body_500["type"] == "urn:lovshik-hub:problem:internal-error"
    assert body_500["title"] == "Internal Server Error"
    assert body_500["detail"] == "An unexpected internal error occurred."
    assert body_500["request_id"] == "trace-http-500"
    assert "sensitive message" not in res_500.text

    # Other 5xx HTTPException preserves status code and headers while mapping to INTERNAL_ERROR
    res_502 = client.get("/http-502", headers={"X-Request-ID": "trace-http-502"})
    assert res_502.status_code == 502
    assert res_502.headers["Retry-After"] == "30"
    assert res_502.headers["X-Request-ID"] == "trace-http-502"
    body_502 = res_502.json()
    assert body_502["status"] == 502
    assert body_502["code"] == "INTERNAL_ERROR"
    assert body_502["type"] == "urn:lovshik-hub:problem:internal-error"
    assert body_502["detail"] == "An unexpected internal error occurred."
    assert "10.0.0.5" not in res_502.text


def test_validation_errors_do_not_expose_submitted_values_or_raw_msgs() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")

    # Custom validator message containing sensitive submitted value must not leak
    res_custom = client.post(
        "/echo",
        json={"count": 1, "secret_note": "TRIGGER_SENSITIVE_VALIDATOR"},
        headers={"X-Request-ID": "trace-val-1"},
    )
    assert res_custom.status_code == 422
    assert res_custom.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert "TRIGGER_SENSITIVE_VALIDATOR" not in res_custom.text
    assert "secret_note leaked" not in res_custom.text
    body_custom = res_custom.json()
    assert body_custom["errors"] == [{"field": "body.secret_note", "issue": "Invalid value."}]

    # Type mismatch & extra forbidden field omit submitted input values
    res_types = client.post(
        "/echo",
        json={"count": "SENSITIVE_BAD_INT", "unexpected_secret": "SECRET_XYZ"},
        headers={"X-Request-ID": "trace-val-2"},
    )
    assert res_types.status_code == 422
    assert "SENSITIVE_BAD_INT" not in res_types.text
    assert "SECRET_XYZ" not in res_types.text
    assert res_types.json()["errors"] == [
        {"field": "body.count", "issue": "Must be a valid integer."},
        {"field": "body.unexpected_secret", "issue": "Unknown field is not permitted."},
    ]


def test_duplicate_request_id_headers_rejected_and_regenerated() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")
    res = client.get(
        "/ok",
        headers=[("X-Request-ID", "valid-first"), ("X-Request-ID", "valid-second")],
    )
    assert res.status_code == 200
    returned_id = res.headers["X-Request-ID"]
    assert returned_id not in ("valid-first", "valid-second")
    assert returned_id.startswith("req_")
    assert res.json()["request_id"] == returned_id
    assert get_request_id() is None


def test_websocket_request_id_propagation_and_cleanup() -> None:
    client = TestClient(_build_test_app(), base_url="https://testserver")

    with client.websocket_connect("/ws", headers={"X-Request-ID": "ws-trace-1"}) as ws:
        payload = ws.receive_json()
        assert payload["state_request_id"] == "ws-trace-1"
        assert payload["ctx_request_id"] == "ws-trace-1"
    assert get_request_id() is None

    # Duplicate X-Request-ID headers on a WebSocket ASGI scope trigger fresh ID generation
    sent_messages: list[dict[str, object]] = []
    observed_ctx: dict[str, str | None] = {}

    async def dummy_ws_app(scope: dict[str, object], receive: object, send: object) -> None:
        observed_ctx["state"] = scope["state"]["request_id"]  # type: ignore[index]
        observed_ctx["ctx"] = get_request_id()
        await send({"type": "websocket.accept"})  # type: ignore[operator]

    async def dummy_receive() -> dict[str, object]:
        return {"type": "websocket.connect"}

    async def capture_send(message: dict[str, object]) -> None:
        sent_messages.append(message)

    middleware = RequestIDMiddleware(dummy_ws_app)
    ws_scope = {
        "type": "websocket",
        "headers": [(b"x-request-id", b"dup-ws-1"), (b"x-request-id", b"dup-ws-2")],
    }
    asyncio.run(middleware(ws_scope, dummy_receive, capture_send))  # type: ignore[arg-type]

    assert observed_ctx["state"] is not None and observed_ctx["state"].startswith("req_")
    assert observed_ctx["ctx"] == observed_ctx["state"]
    assert dict(sent_messages[0]["headers"])[b"x-request-id"] == observed_ctx["state"].encode("latin-1")  # type: ignore[arg-type]
    assert get_request_id() is None


def test_unknown_validation_error_type_gets_generic_safe_message() -> None:
    exc = RequestValidationError(
        [
            {
                "type": "custom_unknown_error_type",
                "loc": ("body", "token"),
                "msg": "leaked internal detail SECRET_ABC",
                "input": "SECRET_ABC",
            }
        ]
    )
    status_code, details = _format_validation_errors(exc)
    assert status_code == 422
    assert details == [ErrorDetail(field="body.token", issue="Invalid value.")]


def test_error_registry_completeness() -> None:
    assert set(ERROR_REGISTRY.keys()) == set(ErrorCode)
