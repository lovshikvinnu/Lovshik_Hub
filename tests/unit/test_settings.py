"""Unit tests for M1 Task T1: settings, request-ID middleware, and RFC 9457 errors."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from hub.api.errors import (
    ERROR_REGISTRY,
    PROBLEM_MEDIA_TYPE,
    ErrorCode,
    HubAPIError,
    register_exception_handlers,
)
from hub.api.middleware import RequestIDMiddleware, get_request_id
from hub.config.settings import Settings
from hub.schemas.common import ErrorDetail, ProblemDetails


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

    class EchoPayload(BaseModel):
        count: int

    @app.get("/ok")
    def ok_route() -> dict[str, str | None]:
        return {"request_id": get_request_id()}

    @app.get("/query")
    def query_route(limit: int = 50) -> dict[str, int]:
        return {"limit": limit}

    @app.post("/echo")
    def echo_route(payload: EchoPayload) -> dict[str, int]:
        return {"count": payload.count}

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


def test_error_registry_completeness() -> None:
    assert set(ERROR_REGISTRY.keys()) == set(ErrorCode)
