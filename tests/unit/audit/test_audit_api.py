"""Comprehensive unit and API tests for M1 T7 `/api/v1/audit-logs`."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from hub.api.errors import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE_PREFIX, ErrorCode, HubAPIError
from hub.api.pagination import encode_cursor
from hub.app import create_app
from hub.audit import REDACTED_VALUE, list_audit_events, record_event, record_failure_event
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import OrmSession, ensure_wal_mode
from hub.db.models import AuditActorType, AuditEvent, AuditOutcome
from hub.schemas.audit import AuditEventResponse


@pytest.fixture
def audit_settings(audit_db_path: Path, tmp_path: Path) -> Settings:
    projects_root = tmp_path / "projects"
    projects_root.mkdir(exist_ok=True)
    return Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{audit_db_path}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
        }
    )


@pytest.fixture
def audit_admin_client(
    audit_settings: Settings,
    audit_session_factory: sessionmaker[OrmSession],
) -> tuple[TestClient, str, str]:
    ensure_wal_mode(audit_session_factory.kw["bind"])
    with audit_session_factory() as db:
        admin = bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()
        admin_id = admin.id

    app = create_app(audit_settings, session_factory=audit_session_factory)
    client = TestClient(app, base_url="https://testserver")
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "AdminPassword!2026"},
    )
    assert resp.status_code == 200
    csrf_token = resp.json()["csrf_token"]
    return client, csrf_token, admin_id


def _make_non_canonical_b64url_cursor(ts: datetime, record_id: str) -> str:
    """Create a Base64URL cursor whose trailing unused bit is flipped."""
    b64_chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    valid = encode_cursor(ts, record_id)
    assert len(valid) % 4 in (2, 3), "Choose payload length producing trailing unused bits."
    last_idx = b64_chars.index(valid[-1])
    # Flip bit 0 (always unused when len % 4 in (2, 3)).
    tampered_last = b64_chars[last_idx ^ 1]
    return valid[:-1] + tampered_last


def _build_raw_audit_event(*, details_json: str) -> AuditEvent:
    return AuditEvent(
        id=str(uuid.uuid4()),
        created_at=datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc),
        request_id="req-corrupt-test",
        actor_id="admin-1",
        actor_type=AuditActorType.ADMIN.value,
        source_ip="127.0.0.1",
        action="app.register",
        target_type="app",
        target_id="akira",
        outcome=AuditOutcome.SUCCESS.value,
        details_json=details_json,
    )


def test_audit_logs_requires_authentication(
    audit_settings: Settings,
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    app = create_app(audit_settings, session_factory=audit_session_factory)
    anon = TestClient(app, base_url="https://testserver")

    resp = anon.get("/api/v1/audit-logs")
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["code"] == ErrorCode.AUTH_REQUIRED.value
    assert body["type"] == f"{PROBLEM_TYPE_PREFIX}auth-required"


def test_audit_logs_ordering_and_cursor_pagination(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, _csrf, admin_id = audit_admin_client

    # Seed 5 events: 3 share the exact same created_at timestamp to verify id ASC tie-breaking.
    shared_ts = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc)
    later_ts = datetime(2026, 12, 27, 12, 5, 0, tzinfo=timezone.utc)
    earlier_ts = datetime(2026, 12, 27, 11, 55, 0, tzinfo=timezone.utc)

    with audit_session_factory() as db:
        e1 = record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.register",
            target_type="app",
            target_id="app-1",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-1",
            details={"step": 1},
        )
        e2 = record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.register",
            target_type="app",
            target_id="app-2",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-2",
            details={"step": 2},
        )
        e3 = record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.register",
            target_type="app",
            target_id="app-3",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-3",
            details={"step": 3},
        )
        e4 = record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.update",
            target_type="app",
            target_id="app-1",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-4",
            details={"step": 4},
        )
        e5 = record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.unregister",
            target_type="app",
            target_id="app-2",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-5",
            details={"step": 5},
        )
        e1.created_at = shared_ts
        e2.created_at = shared_ts
        e3.created_at = shared_ts
        e4.created_at = earlier_ts
        e5.created_at = later_ts
        db.commit()

        expected_order = [
            row.id
            for row in db.scalars(
                select(AuditEvent).order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
            ).all()
        ]
        # Verify the 3 tied rows actually have deterministic sorted UUID order.
        tied_ids = [ev_id for ev_id in expected_order if ev_id in {e1.id, e2.id, e3.id}]
        assert tied_ids == sorted([e1.id, e2.id, e3.id])

    seen_ids: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, object] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        resp = client.get("/api/v1/audit-logs", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert body["pagination"]["limit"] == 2
        seen_ids.extend(item["id"] for item in body["items"])
        pages += 1
        cursor = body["pagination"]["next_cursor"]
        if not body["pagination"]["has_more"]:
            assert cursor is None
            break

    assert pages >= 3
    assert seen_ids == expected_order

    # Default limit=50 and max limit=200.
    r_default = client.get("/api/v1/audit-logs")
    assert r_default.status_code == 200
    assert r_default.json()["pagination"]["limit"] == 50
    assert r_default.json()["pagination"]["has_more"] is False
    assert [item["id"] for item in r_default.json()["items"]] == expected_order

    r_max = client.get("/api/v1/audit-logs", params={"limit": 200})
    assert r_max.status_code == 200
    assert r_max.json()["pagination"]["limit"] == 200


def test_audit_logs_invalid_cursor_and_limit(
    audit_admin_client: tuple[TestClient, str, str],
) -> None:
    client, _csrf, _admin_id = audit_admin_client

    ts = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)
    non_uuid_payload = json.dumps(
        {"created_at": ts.isoformat().replace("+00:00", "Z"), "id": "not-a-uuid"},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    non_uuid_cursor = base64.urlsafe_b64encode(non_uuid_payload).decode("ascii").rstrip("=")

    # Include fractional seconds so payload length (88 bytes -> 118 b64url chars, % 4 == 2)
    # produces unused trailing bits that we flip to create a non-canonical Base64URL string.
    ts_with_us = datetime(2026, 12, 27, 10, 0, 0, 123456, tzinfo=timezone.utc)
    non_canonical = _make_non_canonical_b64url_cursor(ts_with_us, "00000000-0000-0000-0000-000000000001")

    for bad_cursor in ("", "not-valid!!!", non_canonical, non_uuid_cursor):
        resp = client.get("/api/v1/audit-logs", params={"cursor": bad_cursor})
        assert resp.status_code == 400
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert resp.json()["code"] == ErrorCode.INVALID_CURSOR.value

    for bad_limit in (0, -1, 201, "abc"):
        resp = client.get("/api/v1/audit-logs", params={"limit": bad_limit})
        assert resp.status_code == 400
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert resp.json()["code"] == ErrorCode.INVALID_REQUEST.value


def test_audit_logs_exact_and_combined_filters_with_pagination(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, _csrf, admin_id = audit_admin_client

    with audit_session_factory() as db:
        for i in range(3):
            record_event(
                db,
                actor_type=AuditActorType.ADMIN,
                actor_id=admin_id,
                action="app.register",
                target_type="app",
                target_id="target-alpha",
                outcome=AuditOutcome.SUCCESS,
                request_id=f"req-match-{i}",
            )
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.update",
            target_type="app",
            target_id="target-alpha",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-other-action",
        )
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.register",
            target_type="config",
            target_id="target-beta",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-other-target",
        )
        db.commit()

    record_failure_event(
        session_factory=audit_session_factory,
        actor_type=AuditActorType.ADMIN,
        actor_id=admin_id,
        action="app.register",
        target_type="app",
        target_id="target-alpha",
        outcome=AuditOutcome.FAILURE,
        request_id="req-fail",
    )
    record_failure_event(
        session_factory=audit_session_factory,
        actor_type=AuditActorType.ADMIN,
        actor_id=admin_id,
        action="app.register",
        target_type="app",
        target_id="target-alpha",
        outcome=AuditOutcome.DENIED,
        request_id="req-denied",
    )

    # Individual filters
    r_action = client.get("/api/v1/audit-logs", params={"action": "app.update"})
    assert r_action.status_code == 200
    assert len(r_action.json()["items"]) == 1
    assert r_action.json()["items"][0]["request_id"] == "req-other-action"

    r_target_type = client.get("/api/v1/audit-logs", params={"target_type": "config"})
    assert r_target_type.status_code == 200
    assert [i["request_id"] for i in r_target_type.json()["items"]] == ["req-other-target"]

    r_target_id = client.get("/api/v1/audit-logs", params={"target_id": "target-beta"})
    assert r_target_id.status_code == 200
    assert [i["request_id"] for i in r_target_id.json()["items"]] == ["req-other-target"]

    r_outcome_denied = client.get("/api/v1/audit-logs", params={"outcome": "denied"})
    assert r_outcome_denied.status_code == 200
    assert [i["request_id"] for i in r_outcome_denied.json()["items"]] == ["req-denied"]

    r_outcome_failure = client.get("/api/v1/audit-logs", params={"outcome": "failure"})
    assert r_outcome_failure.status_code == 200
    assert [i["request_id"] for i in r_outcome_failure.json()["items"]] == ["req-fail"]

    # Combined filters + cursor pagination
    seen: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, object] = {
            "action": "app.register",
            "target_type": "app",
            "target_id": "target-alpha",
            "outcome": "success",
            "limit": 2,
        }
        if cursor is not None:
            params["cursor"] = cursor
        resp = client.get("/api/v1/audit-logs", params=params)
        assert resp.status_code == 200
        body = resp.json()
        seen.extend(item["request_id"] for item in body["items"])
        cursor = body["pagination"]["next_cursor"]
        if not body["pagination"]["has_more"]:
            assert cursor is None
            break

    assert seen == ["req-match-0", "req-match-1", "req-match-2"]

    # Unmatched filter & SQL-injection-like string return empty 200 page cleanly.
    for unmatched in ("nonexistent.action", "' OR '1'='1"):
        r_empty = client.get("/api/v1/audit-logs", params={"action": unmatched})
        assert r_empty.status_code == 200
        body = r_empty.json()
        assert body["items"] == []
        assert body["pagination"]["has_more"] is False
        assert body["pagination"]["next_cursor"] is None


def test_audit_logs_invalid_filters(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, _csrf, _admin_id = audit_admin_client

    for bad_params in (
        {"outcome": "invalid"},
        {"outcome": "SUCCESS"},
        {"outcome": " success "},
        {"action": ""},
        {"action": "   "},
        {"action": "a" * 65},
        {"target_type": ""},
        {"target_type": "t" * 33},
        {"target_id": ""},
        {"target_id": "i" * 65},
    ):
        resp = client.get("/api/v1/audit-logs", params=bad_params)
        assert resp.status_code == 400, f"Expected 400 for {bad_params!r}, got {resp.status_code}"
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert resp.json()["code"] == ErrorCode.INVALID_REQUEST.value

    # Direct service validation checks for bool limit and NUL bytes.
    with audit_session_factory() as db:
        for bad_limit in (True, False, 0, -5, 201):
            with pytest.raises(HubAPIError) as exc_info:
                list_audit_events(db, limit=bad_limit)  # type: ignore[arg-type]
            assert exc_info.value.code is ErrorCode.INVALID_REQUEST

        for kw in (
            {"action": "app\x00register"},
            {"target_type": "app\x00type"},
            {"target_id": "id\x001"},
            {"outcome": "SUCCESS"},
            {"outcome": " success"},
        ):
            with pytest.raises(HubAPIError) as exc_info:
                list_audit_events(db, **kw)
            assert exc_info.value.code is ErrorCode.INVALID_REQUEST


def test_audit_logs_returns_sanitized_parsed_details_dict_without_details_json(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, _csrf, admin_id = audit_admin_client

    secret_pw = "UltraSecretPassword!99"
    secret_tok = "ghp_0123456789abcdef0123456789"
    db_url = "postgresql://admin:secretpass@localhost:5432/hub"
    pem_key = "-----BEGIN PRIVATE KEY-----\nABCDEF\n-----END PRIVATE KEY-----"

    with audit_session_factory() as db:
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=admin_id,
            action="app.register",
            target_type="app",
            target_id="secret-app",
            outcome=AuditOutcome.SUCCESS,
            request_id="req-sanitized-ok",
            details={
                "password": secret_pw,
                "token": secret_tok,
                "note_db": db_url,
                "note_key": pem_key,
                "safe_count": 3,
            },
        )
        db.commit()

    record_failure_event(
        session_factory=audit_session_factory,
        actor_type=AuditActorType.ADMIN,
        actor_id=admin_id,
        action="app.register",
        target_type="app",
        target_id="secret-app",
        outcome=AuditOutcome.FAILURE,
        request_id="req-sanitized-fail",
        details={
            "api_token": secret_tok,
            "reason": "validation_error",
        },
    )

    r_ok = client.get(
        "/api/v1/audit-logs",
        params={"action": "app.register", "target_id": "secret-app"},
    )
    assert r_ok.status_code == 200
    items = r_ok.json()["items"]
    assert len(items) == 2

    by_req = {item["request_id"]: item for item in items}
    ok_item = by_req["req-sanitized-ok"]
    assert "details_json" not in ok_item
    assert isinstance(ok_item["details"], dict)
    assert ok_item["details"]["password"] == REDACTED_VALUE
    assert ok_item["details"]["token"] == REDACTED_VALUE
    assert ok_item["details"]["note_db"] == REDACTED_VALUE
    assert ok_item["details"]["note_key"] == REDACTED_VALUE
    assert ok_item["details"]["safe_count"] == 3
    for secret in (secret_pw, secret_tok, "secretpass", "BEGIN PRIVATE KEY"):
        assert secret not in r_ok.text

    fail_item = by_req["req-sanitized-fail"]
    assert "details_json" not in fail_item
    assert isinstance(fail_item["details"], dict)
    assert fail_item["details"]["api_token"] == REDACTED_VALUE
    assert fail_item["details"]["reason"] == "validation_error"


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{not-valid-json-SECRET_MARKER",
        '["SECRET_LIST_MARKER"]',
        '{"metric": NaN}',
        '{"metric": Infinity}',
        '{"metric": -Infinity}',
    ],
)
def test_audit_event_response_rejects_corrupt_details_json_without_leaking(
    bad_payload: str,
) -> None:
    event = _build_raw_audit_event(details_json=bad_payload)
    with pytest.raises(ValueError) as exc_info:
        AuditEventResponse.from_audit_event(event)
    message = str(exc_info.value)
    assert message == "Stored audit event details are invalid."
    assert "SECRET_MARKER" not in message
    assert "SECRET_LIST_MARKER" not in message
    assert "NaN" not in message
    assert "Infinity" not in message


def test_audit_logs_api_corrupt_db_row_returns_500_without_leaking(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, _csrf, _admin_id = audit_admin_client
    raw_marker = "INTERNAL_DB_LEAK_MARKER_XYZ"

    with audit_session_factory() as db:
        db.add(_build_raw_audit_event(details_json=f"{{corrupt:{raw_marker}"))
        db.commit()

    client_no_raise = TestClient(
        client.app,
        base_url="https://testserver",
        raise_server_exceptions=False,
    )
    for k, v in client.cookies.items():
        client_no_raise.cookies.set(k, v)

    resp = client_no_raise.get("/api/v1/audit-logs")
    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert resp.json()["code"] == ErrorCode.INTERNAL_ERROR.value
    assert raw_marker not in resp.text


def test_audit_logs_read_only_append_only_enforcement(
    audit_admin_client: tuple[TestClient, str, str],
    audit_session_factory: sessionmaker[OrmSession],
) -> None:
    client, csrf, _admin_id = audit_admin_client

    # Mutating HTTP verbs with valid CSRF token must return 405 RFC 9457.
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        resp = client.request(
            method,
            "/api/v1/audit-logs",
            headers={"X-CSRF-Token": csrf},
            json={},
        )
        assert resp.status_code == 405, f"Expected 405 for {method}, got {resp.status_code}"
        assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)

    # Trailing slash must return 404 (no redirect).
    r_slash = client.get("/api/v1/audit-logs/", follow_redirects=False)
    assert r_slash.status_code == 404

    # OpenAPI schema contains only GET for /api/v1/audit-logs (no trailing-slash or item route).
    openapi = client.app.openapi()
    paths = openapi["paths"]
    assert "/api/v1/audit-logs" in paths
    assert set(paths["/api/v1/audit-logs"].keys()) == {"get"}
    assert "/api/v1/audit-logs/" not in paths
    assert not any(p.startswith("/api/v1/audit-logs/") for p in paths)

    # GET /api/v1/audit-logs must not insert any new row into audit_events.
    with audit_session_factory() as db:
        before_count = db.scalar(select(func.count()).select_from(AuditEvent))

    r_get = client.get("/api/v1/audit-logs")
    assert r_get.status_code == 200

    with audit_session_factory() as db:
        after_count = db.scalar(select(func.count()).select_from(AuditEvent))

    assert after_count == before_count
