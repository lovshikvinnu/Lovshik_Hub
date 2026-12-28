"""Unit tests for M4-T2 fixups, observability API routes, SSE streaming, and enforce mode."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
import pytest

from hub.agent.client import AgentClientError, AgentUnavailableError
from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_COMPOSE_SERVICE,
    LABEL_MANAGED,
    DockerUnavailableError,
)
from hub.agent.log_redactor import strip_unsafe_chars
from hub.agent.logs import (
    STREAM_QUEUE_MAXSIZE,
    LogCollector,
    _bound_log_frame,
    _iter_demuxed_lines,
)
from hub.agent.protocol import (
    MAX_STREAM_FRAME_BYTES,
    AgentErrorCode,
    AgentStreamFrame,
    GetTelemetryParams,
    StreamLogsParams,
)
from hub.agent.telemetry import TelemetryCollector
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

NO_SECRET_MANIFEST = """
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    type: git
    repository_url: https://github.com/example/akira.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 512
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

APP_COMPOSE = """
services:
  web:
    image: alpine:3.20
"""


class _FakeAsyncLogStream:
    def __init__(
        self,
        frames: list[AgentStreamFrame],
        *,
        block_after: int | None = None,
        raise_after: Exception | None = None,
    ) -> None:
        self._frames = frames
        self._block_after = block_after
        self._raise_after = raise_after
        self.closed = asyncio.Event()
        self.close_calls = 0
        self.gate = asyncio.Event()

    async def iter_frames(self) -> AsyncIterator[AgentStreamFrame]:
        for idx, frame in enumerate(self._frames):
            yield frame
            if self._block_after is not None and idx + 1 == self._block_after:
                await self.gate.wait()
        if self._raise_after is not None:
            raise self._raise_after

    async def aclose(self) -> None:
        self.close_calls += 1
        self.closed.set()


class _FakeAgentClient:
    def __init__(self) -> None:
        self.read_logs_res: dict[str, Any] = {
            "app_id": "akira",
            "service": None,
            "services": ["web"],
            "since": None,
            "tail": 200,
            "truncated": False,
            "last_event_id": "2026-12-28T10:00:00.000000001Z|abcdef123456|1",
            "entries": [
                {
                    "event_id": "2026-12-28T10:00:00.000000001Z|abcdef123456|1",
                    "timestamp": "2026-12-28T10:00:00.000000001Z",
                    "container_id": "abcdef123456",
                    "service": "web",
                    "stream": "stdout",
                    "message": "hello",
                    "truncated": False,
                }
            ],
        }
        self.read_logs_exc: Exception | None = None
        self.stream_open_exc: Exception | None = None
        self.stream_obj: _FakeAsyncLogStream | None = None
        self.last_stream_params: StreamLogsParams | None = None
        self.telemetry_exc: Exception | None = None
        self.telemetry_res: dict[str, Any] = {
            "collected_at": "2026-12-28T10:00:00Z",
            "host": {
                "cpu_percent": 12.5,
                "cpu_count": 4,
                "load_avg": [0.2, 0.2, 0.1],
                "uptime_seconds": 1000.0,
                "memory": {
                    "total_bytes": 4096 * 1024 * 1024,
                    "available_bytes": 2500 * 1024 * 1024,
                    "used_bytes": 1596 * 1024 * 1024,
                    "swap_total_bytes": 0,
                    "swap_used_bytes": 0,
                },
                "disks": [
                    {
                        "mount": "/",
                        "total_bytes": 100_000,
                        "used_bytes": 20_000,
                        "available_bytes": 80_000,
                        "used_percent": 20.0,
                        "same_fs_as_root": False,
                    }
                ],
            },
            "docker": {
                "reachable": True,
                "version": "29.1.3",
                "api_version": "1.52",
                "compose_available": True,
                "compose_version": "2.40.3",
                "cgroup_driver": "systemd",
                "cgroup_version": "2",
                "mem_limit_supported": True,
                "swap_limit_supported": True,
                "pids_limit_supported": True,
            },
            "caddy": {"reachable": True, "status": "running", "uptime_seconds": 500.0},
            "containers_summary": {
                "total": 1,
                "running": 1,
                "stopped": 0,
                "unhealthy": 0,
                "restarting": 0,
            },
            "memory_budget": {
                "mode": "warn",
                "reserve_mb": 1536,
                "total_mb": 4096,
                "allocatable_mb": 2560,
                "allocated_limits_mb": 512,
                "available_mb": 2500,
            },
            "warnings": [],
            "apps": [
                {
                    "app_id": "akira",
                    "containers": [
                        {
                            "id": "abcdef123456",
                            "name": "akira-web-1",
                            "service": "web",
                            "state": "running",
                            "health_status": "healthy",
                            "restart_count": 0,
                            "oom_killed": False,
                            "exit_code": 0,
                            "started_at": "2026-12-28T09:50:00Z",
                            "uptime_seconds": 600.0,
                            "cpu_percent": 5.0,
                            "cpu_limit_cores": 1.0,
                            "mem_usage_bytes": 100 * 1024 * 1024,
                            "mem_limit_bytes": 512 * 1024 * 1024,
                            "mem_percent": 19.53,
                            "pids_current": 8,
                            "pids_limit": 256,
                            "net_rx_bytes": 100,
                            "net_tx_bytes": 200,
                        }
                    ],
                }
            ],
        }
        self.deploy_calls = 0

    def ping(self, **_kwargs: Any) -> dict[str, Any]:
        return {"docker_reachable": True, "compose_available": True, "caddy_reachable": True}

    def read_logs(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
        del params
        if self.read_logs_exc is not None:
            raise self.read_logs_exc
        return self.read_logs_res

    async def open_log_stream(self, params: StreamLogsParams, **_kwargs: Any) -> _FakeAsyncLogStream:
        self.last_stream_params = params
        if self.stream_open_exc is not None:
            raise self.stream_open_exc
        assert self.stream_obj is not None
        return self.stream_obj

    def get_telemetry(self, _params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        if self.telemetry_exc is not None:
            raise self.telemetry_exc
        return self.telemetry_res

    def deploy_stack(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        self.deploy_calls += 1
        return {
            "source_revision": "a" * 40,
            "override_sha256": "b" * 64,
            "override_yaml": "services: {}",
            "image_tags": {"web": "lovshik-hub/akira/web:abcdef123456"},
            "log_tail": "ok",
            "derived_actual_state": "running_healthy",
        }


def _make_app(tmp_path: Path, **setting_overrides: Any):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "obs.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    raw_sf = create_session_factory(engine)
    with raw_sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    session_events: list[tuple[str, int]] = []

    def instrumented_sf():
        sess = raw_sf()
        session_events.append(("open", threading.get_ident()))
        orig_close = sess.close

        def tracked_close() -> None:
            session_events.append(("close", threading.get_ident()))
            return orig_close()

        sess.close = tracked_close  # type: ignore[method-assign]
        return sess

    settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        cookie_secure=False,
        **setting_overrides,
    )
    app = create_app(settings, session_factory=instrumented_sf)  # type: ignore[arg-type]
    agent = _FakeAgentClient()
    app.state.agent_client = agent
    return app, engine, agent, session_events


def _login_and_register(client: TestClient) -> str:
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    reg = client.post(
        "/api/v1/apps",
        headers={"X-CSRF-Token": csrf},
        json={"manifest_yaml": NO_SECRET_MANIFEST, "compose_yaml": APP_COMPOSE},
    )
    assert reg.status_code == 201
    return csrf


# --- M4-T2 fixup unit tests ---


def test_fixup_control_chars_frame_cap_and_no_newline_buffer_cap() -> None:
    # Fix #3a: non-printable C0/DEL stripped while \t and \n preserved.
    cleaned = strip_unsafe_chars("a\x00b\x07c\x08d\x0be\x0cf\x1fg\x7fh\ti\nj")
    assert cleaned == "abcdefgh\ti\nj"

    # Fix #3b: oversized JSON-escaped message trimmed cleanly <= MAX_STREAM_FRAME_BYTES.
    huge_quotes = '"' * 50_000
    frame = _bound_log_frame(
        event_id="2026-12-28T10:00:00.000000001Z|abcdef123456|1",
        timestamp="2026-12-28T10:00:00.000000001Z",
        container_id="abcdef123456",
        service="web",
        stream_name="stdout",
        message=huge_quotes,
        truncated=False,
    )
    raw = json.dumps(frame.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert len(raw) <= MAX_STREAM_FRAME_BYTES
    assert frame.data["truncated"] is True

    # Fix #3c: no-newline chunk larger than 36,864 bytes emits bounded segments immediately.
    chunks = iter([(b"Z" * 80_000, None)])
    lines = list(_iter_demuxed_lines(chunks, stream_filter="all"))
    assert len(lines) == 3
    assert len(lines[0][1]) == 36_864
    assert len(lines[1][1]) == 36_864
    assert len(lines[2][1]) == 80_000 - 2 * 36_864


def test_fixup_full_queue_never_drops_done_and_pre_handshake_errors_propagate() -> None:
    # Fix #1: emit > STREAM_QUEUE_MAXSIZE lines with zero blocking and guaranteed 'end'.
    burst = [
        (f"2026-12-28T10:00:00.{i:09d}Z line-{i}\n".encode("utf-8"), None)
        for i in range(STREAM_QUEUE_MAXSIZE + 80)
    ]

    class _FakeContainer:
        id = "abcdef1234567890"
        name = "akira-web-1"
        attrs = {
            "Config": {"Labels": {LABEL_MANAGED: "true", LABEL_APP_ID: "akira", LABEL_COMPOSE_SERVICE: "web"}}
        }

        def logs(self, **_kwargs: Any):
            return iter(burst)

    class _FakeClient:
        class _C:
            def list(self, **_kwargs: Any):
                return [_FakeContainer()]

        containers = _C()

        def close(self) -> None:
            pass

    frames: list[AgentStreamFrame] = []
    collector = LogCollector(client_factory=lambda: _FakeClient())
    reason = collector.stream_logs(
        StreamLogsParams(app_id="akira"),
        conn=None,
        shutdown_event=threading.Event(),
        on_handshake=lambda _h: None,
        send_frame=frames.append,
    )
    assert reason == "container_stopped"
    assert frames[-1].type == "end" and frames[-1].data["reason"] == "container_stopped"

    # Fix #2: pre-handshake OSError translates to DockerUnavailableError (never silent disconnect).
    def _boom_factory():
        raise OSError("socket missing")

    collector_fail = LogCollector(client_factory=_boom_factory)
    with pytest.raises(DockerUnavailableError):
        collector_fail.stream_logs(
            StreamLogsParams(app_id="akira"),
            conn=None,
            shutdown_event=threading.Event(),
            on_handshake=lambda _h: None,
            send_frame=lambda _f: None,
        )


def test_fixup_telemetry_hung_stats_does_not_block_past_timeout(tmp_path: Path) -> None:
    proc_dir = tmp_path / "proc"
    proc_dir.mkdir()
    (proc_dir / "stat").write_text("cpu  100 0 100 800 0\n", encoding="utf-8")
    (proc_dir / "meminfo").write_text(
        "MemTotal: 4096000 kB\nMemAvailable: 2048000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n",
        encoding="utf-8",
    )
    (proc_dir / "uptime").write_text("100.0 200.0\n", encoding="utf-8")
    release = threading.Event()

    class _HungContainer:
        id = "111111111111aaaa"
        name = "akira-web-1"
        status = "running"
        attrs = {
            "Id": "111111111111aaaa",
            "Config": {"Labels": {LABEL_MANAGED: "true", LABEL_APP_ID: "akira", LABEL_COMPOSE_SERVICE: "web"}},
            "State": {"Status": "running", "StartedAt": "2026-12-28T09:50:00Z"},
            "HostConfig": {},
        }

        def stats(self, **_kwargs: Any):
            release.wait(timeout=15.0)
            return {}

    class _FakeInspector:
        def ping(self) -> dict[str, Any]:
            return {"docker_reachable": True, "compose_available": True, "caddy_reachable": False}

    class _FakeClient:
        class _C:
            def list(self, **_kwargs: Any):
                return [_HungContainer()]

            def get(self, _name: str):
                raise type("NotFound", (Exception,), {"__module__": "docker.errors"})("missing")

        containers = _C()

        def info(self) -> dict[str, Any]:
            return {}

        def close(self) -> None:
            pass

    collector = TelemetryCollector(
        data_dir=tmp_path / "data",
        projects_root=tmp_path / "projects",
        inspector=_FakeInspector(),  # type: ignore[arg-type]
        client_factory=lambda: _FakeClient(),
        proc_dir=proc_dir,
    )
    t0 = time.monotonic()
    try:
        snap = collector.get_telemetry(GetTelemetryParams(include_apps=True))
    finally:
        release.set()
    elapsed = time.monotonic() - t0
    assert elapsed < 4.5
    assert snap["apps"][0]["containers"][0]["mem_usage_bytes"] is None


# --- FastAPI Observability Routes ---


def test_logs_endpoint_auth_validation_mapping_and_errors(tmp_path: Path) -> None:
    app, engine, agent, _events = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/apps/akira/logs").status_code == 401
            _login_and_register(client)

            assert client.get("/api/v1/apps/missing/logs").status_code == 404
            assert client.get("/api/v1/apps/akira/logs?tail=5000").status_code == 400
            assert client.get("/api/v1/apps/akira/logs?since=not-a-timestamp").status_code == 400
            assert client.get("/api/v1/apps/akira/logs?stream=invalid").status_code == 400
            assert client.get("/api/v1/apps/akira/logs?service=bad%20svc").status_code == 400

            ok = client.get("/api/v1/apps/akira/logs")
            assert ok.status_code == 200
            assert ok.headers["cache-control"] == "no-store"
            body = ok.json()
            assert body["entries"][0]["id"] == "2026-12-28T10:00:00.000000001Z|abcdef123456|1"
            assert "event_id" not in body["entries"][0]

            agent.read_logs_exc = AgentClientError(
                code=AgentErrorCode.LOCK_HELD,
                detail="busy",
                retryable=True,
                details={"retry_after_s": 5},
            )
            busy = client.get("/api/v1/apps/akira/logs")
            assert busy.status_code == 503
            assert busy.headers["retry-after"] == "5"

            agent.read_logs_exc = AgentUnavailableError(
                code=AgentErrorCode.DOCKER_UNAVAILABLE,
                detail="docker down",
                retryable=True,
            )
            assert client.get("/api/v1/apps/akira/logs").status_code == 503
    finally:
        reset_session_factory()
        engine.dispose()


def test_logs_stream_sse_headers_events_busy_disconnect_and_zero_pinned_db(tmp_path: Path) -> None:
    app, engine, agent, session_events = _make_app(tmp_path)

    async def exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/api/v1/apps/akira/logs/stream")).status_code == 401
            login = await client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            csrf = login.json()["csrf_token"]
            cookie_val = login.cookies["hub_session"]
            await client.post(
                "/api/v1/apps",
                headers={"X-CSRF-Token": csrf},
                json={"manifest_yaml": NO_SECRET_MANIFEST, "compose_yaml": APP_COMPOSE},
            )

            assert (await client.get("/api/v1/apps/missing/logs/stream")).status_code == 404

            # Pre-commit 503 + Retry-After when stream pool busy.
            agent.stream_open_exc = AgentClientError(
                code=AgentErrorCode.LOCK_HELD,
                detail="max streams",
                retryable=True,
                details={"retry_after_s": 5},
            )
            busy = await client.get("/api/v1/apps/akira/logs/stream")
            assert busy.status_code == 503
            assert busy.headers["retry-after"] == "5"
            agent.stream_open_exc = None

            # Malformed Last-Event-ID safely ignored (forwarded as None), valid forwarded verbatim.
            agent.stream_obj = _FakeAsyncLogStream(
                [
                    AgentStreamFrame(
                        type="log",
                        event_id="2026-12-28T10:00:00.000000001Z|abcdef123456|1",
                        data={"message": "hi", "service": "web", "stream": "stdout"},
                    ),
                    AgentStreamFrame(type="heartbeat", data={"ts": "2026-12-28T10:00:15Z"}),
                    AgentStreamFrame(type="end", data={"reason": "container_stopped"}),
                ]
            )
            ok = await client.get(
                "/api/v1/apps/akira/logs/stream",
                headers={"Last-Event-ID": "bad\x00header"},
            )
            assert ok.status_code == 200
            assert agent.last_stream_params is not None
            assert agent.last_stream_params.last_event_id is None
            assert ok.headers["x-accel-buffering"] == "no"
            assert "no-store" in ok.headers["cache-control"]
            assert "no-transform" in ok.headers["cache-control"]
            text = ok.text
            assert text.startswith("retry: 3000\n\n")
            assert "event: log\n" in text
            assert "id: 2026-12-28T10:00:00.000000001Z|abcdef123456|1\n" in text
            assert "event: heartbeat\n" in text
            assert "event: end\n" in text
            assert "last_event_id" in text
            assert agent.stream_obj.close_calls >= 1

            # Mid-stream socket drop emits event: error cleanly.
            agent.stream_obj = _FakeAsyncLogStream(
                [AgentStreamFrame(type="log", event_id="id1", data={"message": "part"})],
                raise_after=OSError("broken pipe"),
            )
            dropped = await client.get("/api/v1/apps/akira/logs/stream")
            assert dropped.status_code == 200
            assert "event: error\n" in dropped.text
            assert "AGENT_UNAVAILABLE" in dropped.text

        # Direct ASGI disconnect check: zero DB sessions remain open during streaming & aclose() runs!
        blocking_stream = _FakeAsyncLogStream(
            [AgentStreamFrame(type="log", event_id="live-1", data={"message": "live"})],
            block_after=1,
        )
        agent.stream_obj = blocking_stream
        session_events.clear()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/apps/akira/logs/stream",
            "raw_path": b"/api/v1/apps/akira/logs/stream",
            "query_string": b"",
            "headers": [
                (b"cookie", f"hub_session={cookie_val}".encode("latin-1")),
                (b"last-event-id", b"2026-12-28T10:00:00.000000001Z|abcdef123456|1"),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        disconnect_ev = asyncio.Event()
        got_log = asyncio.Event()
        chunks: list[bytes] = []

        async def receive():
            await disconnect_ev.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            if msg["type"] == "http.response.body" and msg.get("body"):
                chunks.append(msg["body"])
                if b"event: log" in b"".join(chunks):
                    got_log.set()

        task = asyncio.create_task(app(scope, receive, send))
        try:
            await asyncio.wait_for(got_log.wait(), timeout=2.0)
            # Every DB session opened before stream start is already closed!
            opens = [tid for kind, tid in session_events if kind == "open"]
            closes = [tid for kind, tid in session_events if kind == "close"]
            assert len(opens) == len(closes) and len(opens) >= 1
            assert opens == closes
            assert agent.last_stream_params is not None
            assert agent.last_stream_params.last_event_id == "2026-12-28T10:00:00.000000001Z|abcdef123456|1"

            disconnect_ev.set()
            await asyncio.wait_for(task, timeout=2.0)
            assert blocking_stream.closed.is_set()
        finally:
            if not task.done():
                blocking_stream.gate.set()
                task.cancel()

    try:
        asyncio.run(exercise())
    finally:
        reset_session_factory()
        engine.dispose()


def test_system_status_degraded_200_and_app_metrics_strict_503(tmp_path: Path) -> None:
    app, engine, agent, _events = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            _login_and_register(client)

            st_ok = client.get("/api/v1/system/status")
            assert st_ok.status_code == 200
            assert st_ok.json()["status"] == "healthy"
            assert st_ok.json()["agent_reachable"] is True

            # Critical warning flips status to degraded (still 200).
            agent.telemetry_res["warnings"] = [
                {"code": "OOM_KILLED", "severity": "critical", "target": "akira/web", "message": "oom"}
            ]
            st_warn = client.get("/api/v1/system/status")
            assert st_warn.status_code == 200
            assert st_warn.json()["status"] == "degraded"

            # Metrics filters warnings to target app.
            m_ok = client.get("/api/v1/apps/akira/metrics")
            assert m_ok.status_code == 200
            assert len(m_ok.json()["warnings"]) == 1
            assert client.get("/api/v1/apps/missing/metrics").status_code == 404

            # Agent unreachable -> system/status returns degraded 200; metrics returns strict 503.
            agent.telemetry_exc = AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR,
                detail="agent down",
                retryable=True,
            )
            st_down = client.get("/api/v1/system/status")
            assert st_down.status_code == 200
            assert st_down.json()["status"] == "degraded"
            assert st_down.json()["agent_reachable"] is False
            assert st_down.json()["warnings"][0]["code"] == "AGENT_UNAVAILABLE"

            assert client.get("/api/v1/apps/akira/metrics").status_code == 503

            # Docker unreachable inside telemetry -> metrics returns strict 503.
            agent.telemetry_exc = None
            agent.telemetry_res["docker"]["reachable"] = False
            assert client.get("/api/v1/apps/akira/metrics").status_code == 503
    finally:
        reset_session_factory()
        engine.dispose()


def test_memory_budget_enforce_mode_blocks_over_budget_and_warn_allows(tmp_path: Path) -> None:
    # Enforce mode: over budget -> 409; redeploying own 512 MB limit subtracts existing without double-count!
    app_enf, eng_enf, agent_enf, _ = _make_app(tmp_path / "enf", memory_budget_mode="enforce")
    try:
        with TestClient(app_enf) as client:
            csrf = _login_and_register(client)
            agent_enf.telemetry_res["memory_budget"] = {
                "mode": "enforce",
                "reserve_mb": 1536,
                "total_mb": 4096,
                "allocatable_mb": 2560,
                "allocated_limits_mb": 2400,
                "available_mb": 2000,
            }
            # akira currently has 512 MB running -> (2400 - 512) + 512 = 2400 <= 2560 -> ALLOWED!
            ok = client.post("/api/v1/apps/akira/deploy", headers={"X-CSRF-Token": csrf})
            assert ok.status_code == 202

            # Now set existing running container to another app (no subtraction) -> 2400 + 512 = 2912 > 2560 -> 409!
            agent_enf.telemetry_res["apps"] = []
            # Wait for previous deployment lock to finish.
            dep_id = ok.json()["deployment_id"]
            for _ in range(50):
                if client.get(f"/api/v1/deployments/{dep_id}").json()["status"] in ("succeeded", "failed"):
                    break
                time.sleep(0.05)

            blocked = client.post("/api/v1/apps/akira/deploy", headers={"X-CSRF-Token": csrf})
            assert blocked.status_code == 409
    finally:
        reset_session_factory()
        eng_enf.dispose()

    # Default warn mode stays non-blocking even when over budget.
    app_warn, eng_warn, agent_warn, _ = _make_app(tmp_path / "warn", memory_budget_mode="warn")
    try:
        with TestClient(app_warn) as client:
            csrf = _login_and_register(client)
            agent_warn.telemetry_res["memory_budget"]["available_mb"] = 100
            agent_warn.telemetry_res["apps"] = []
            res = client.post("/api/v1/apps/akira/deploy", headers={"X-CSRF-Token": csrf})
            assert res.status_code == 202
    finally:
        reset_session_factory()
        eng_warn.dispose()


def test_agent_client_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.agent.client; "
        "bad = [m for m in ('fastapi', 'starlette', 'sqlalchemy', 'docker', 'hub.db.engine') if m in sys.modules]; "
        "assert not bad, f'Forbidden modules loaded: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
