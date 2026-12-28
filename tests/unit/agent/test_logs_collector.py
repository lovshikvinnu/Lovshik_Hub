"""Unit tests for LogCollector historical merge, redaction, live streaming, and teardown."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from hub.agent.docker_inspect import LABEL_APP_ID, LABEL_COMPOSE_SERVICE, LABEL_MANAGED
from hub.agent.log_redactor import LineLogRedactor, compile_exact_secrets_pattern
from hub.agent.logs import (
    MAX_READ_LOGS_BYTES,
    LogCollector,
    parse_last_event_id,
)
from hub.agent.protocol import AgentStreamFrame, ReadLogsParams, StreamLogsParams
from hub.agent.secrets_provider import SopsUnavailableError


class _FakeDockerStream:
    def __init__(self, items: list[Any], *, block_event: threading.Event | None = None) -> None:
        self._items = items
        self._block_event = block_event
        self.closed = False
        self._response = _FakeResponse()

    def close(self) -> None:
        self.closed = True
        if self._block_event is not None:
            self._block_event.set()

    def __iter__(self):
        for item in self._items:
            if self.closed:
                return
            yield item
        if self._block_event is not None:
            self._block_event.wait(timeout=5.0)


class _FakeResponse:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeContainer:
    def __init__(
        self,
        cid: str,
        service: str,
        *,
        logs_return: Any = b"",
        logs_stream_obj: _FakeDockerStream | None = None,
        supports_demux: bool = True,
    ) -> None:
        self.id = cid
        self.name = f"akira-{service}-1"
        self.attrs = {
            "Id": cid,
            "Name": f"/akira-{service}-1",
            "Config": {
                "Labels": {
                    LABEL_MANAGED: "true",
                    LABEL_APP_ID: "akira",
                    LABEL_COMPOSE_SERVICE: service,
                },
                "Env": ["SUPER_SECRET=should-never-appear"],
                "Cmd": ["python", "secret.py"],
            },
        }
        self._logs_return = logs_return
        self._logs_stream_obj = logs_stream_obj
        self._supports_demux = supports_demux
        self.calls: list[dict[str, Any]] = []

    def logs(self, **kwargs: Any) -> Any:
        if not self._supports_demux and "demux" in kwargs:
            raise TypeError("unexpected keyword argument 'demux'")
        self.calls.append(dict(kwargs))
        if kwargs.get("stream"):
            assert self._logs_stream_obj is not None
            return self._logs_stream_obj
        return self._logs_return


class _FakeClient:
    def __init__(self, containers: list[_FakeContainer]) -> None:
        self._containers = containers
        self.closed = False

        class _Containers:
            def __init__(self, outer: _FakeClient) -> None:
                self._outer = outer

            def list(self, *, all: bool = True, filters: dict[str, Any] | None = None):
                del all, filters
                return self._outer._containers

        self.containers = _Containers(self)

    def close(self) -> None:
        self.closed = True


class _FakeSecretProvider:
    def __init__(self, secrets: list[str] | None = None, *, error: Exception | None = None) -> None:
        self._secrets = secrets or []
        self._error = error

    def get_secret_redaction_pattern(self, app_id: str):
        del app_id
        if self._error is not None:
            raise self._error
        return compile_exact_secrets_pattern(self._secrets)


def test_parse_last_event_id_valid_and_malformed() -> None:
    parsed = parse_last_event_id("2026-12-28T10:00:00.123456789Z|abcdef123456|7")
    assert parsed is not None
    ts_iso, epoch_ns, cid12, seq = parsed
    assert ts_iso == "2026-12-28T10:00:00.123456789Z"
    assert epoch_ns > 0
    assert cid12 == "abcdef123456"
    assert seq == 7

    assert parse_last_event_id("malformed") is None
    assert parse_last_event_id("2026-12-28T10:00:00Z|SHORT|1") is None
    assert parse_last_event_id("") is None
    assert parse_last_event_id(None) is None


def test_read_logs_cross_container_merge_demux_tty_and_pem_isolation() -> None:
    c1 = _FakeContainer(
        "111111111111aaaa",
        "web",
        logs_return=(
            b"2026-12-28T10:00:01.000000100Z -----BEGIN RSA PRIVATE KEY-----\n"
            b"2026-12-28T10:00:03.000000100Z SECRETKEYLINE\n"
            b"2026-12-28T10:00:04.000000100Z -----END RSA PRIVATE KEY-----\n"
            b"2026-12-28T10:00:05.000000100Z after-pem ExactTok99\n",
            b"2026-12-28T10:00:02.000000200Z web-stderr\n",
        ),
    )
    # TTY container returns plain bytes (no demux tuple).
    c2 = _FakeContainer(
        "222222222222bbbb",
        "worker",
        logs_return=b"2026-12-28T10:00:02.500000000Z worker-line-not-in-pem\n",
        supports_demux=False,
    )
    collector = LogCollector(
        client_factory=lambda: _FakeClient([c1, c2]),
        secret_provider=_FakeSecretProvider(["ExactTok99"]),
        log_redactor=LineLogRedactor(),
    )
    res = collector.read_logs(ReadLogsParams(app_id="akira", tail=100))
    assert res["services"] == ["web", "worker"]
    assert res["truncated"] is False
    entries = res["entries"]
    assert len(entries) == 6
    assert [e["timestamp"] for e in entries] == sorted(e["timestamp"] for e in entries)

    # web's PEM state must NOT corrupt worker's interleaved log line.
    worker_entry = next(e for e in entries if e["service"] == "worker")
    assert worker_entry["stream"] == "stdout"
    assert worker_entry["message"] == "worker-line-not-in-pem"

    stderr_entry = next(e for e in entries if e["stream"] == "stderr")
    assert stderr_entry["message"] == "web-stderr"

    rendered = json.dumps(res)
    assert "SECRETKEYLINE" not in rendered
    assert "ExactTok99" not in rendered
    assert "SUPER_SECRET" not in rendered
    assert res["last_event_id"] == entries[-1]["event_id"]


def test_read_logs_zero_containers_and_2mib_byte_cap_keeps_newest() -> None:
    empty = LogCollector(client_factory=lambda: _FakeClient([]))
    res_empty = empty.read_logs(ReadLogsParams(app_id="akira"))
    assert res_empty["entries"] == []
    assert res_empty["services"] == []
    assert res_empty["last_event_id"] is None
    assert res_empty["truncated"] is False

    # Emit > 2 MiB of lines; collector must keep newest and set truncated=True.
    big_msg = "A" * 10_000
    lines = [
        f"2026-12-28T10:00:{i // 60:02d}.{i:09d}Z idx={i:04d} {big_msg}\n".encode("utf-8")
        for i in range(250)
    ]
    c = _FakeContainer("333333333333cccc", "web", logs_return=(b"".join(lines), b""))
    collector = LogCollector(client_factory=lambda: _FakeClient([c]))
    res = collector.read_logs(ReadLogsParams(app_id="akira", tail=500))
    assert res["truncated"] is True
    payload_bytes = sum(
        len(json.dumps(e, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) + 1
        for e in res["entries"]
    )
    assert payload_bytes <= MAX_READ_LOGS_BYTES
    assert "idx=0249" in res["entries"][-1]["message"]


def test_read_logs_fail_closed_on_sops_error() -> None:
    collector = LogCollector(
        client_factory=lambda: _FakeClient([]),
        secret_provider=_FakeSecretProvider(error=SopsUnavailableError("age key locked")),
    )
    with pytest.raises(SopsUnavailableError):
        collector.read_logs(ReadLogsParams(app_id="akira"))


def test_stream_logs_last_event_id_dedup_and_malformed_fallback() -> None:
    stream = _FakeDockerStream(
        [
            (b"2026-12-28T10:00:01.000000000Z old-line\n", None),
            (b"2026-12-28T10:00:02.000000000Z dup-line\n", None),
            (b"2026-12-28T10:00:02.000000000Z dup-line\n", None),
            (b"2026-12-28T10:00:03.000000000Z new-line\n", None),
        ]
    )
    c = _FakeContainer("abcdef1234567890", "web", logs_stream_obj=stream)
    frames: list[AgentStreamFrame] = []
    handshakes: list[dict[str, Any]] = []
    collector = LogCollector(client_factory=lambda: _FakeClient([c]))
    reason = collector.stream_logs(
        StreamLogsParams(
            app_id="akira",
            tail=50,
            last_event_id="2026-12-28T10:00:02.000000000Z|abcdef123456|1",
        ),
        conn=None,
        shutdown_event=threading.Event(),
        on_handshake=handshakes.append,
        send_frame=frames.append,
    )
    assert reason == "container_stopped"
    assert handshakes and handshakes[0]["stream_started"] is True
    assert c.calls[0]["tail"] == 0
    log_msgs = [f.data["message"] for f in frames if f.type == "log"]
    assert log_msgs == ["dup-line", "new-line"]
    assert frames[-1].type == "end" and frames[-1].data["reason"] == "container_stopped"

    # Malformed Last-Event-ID falls back safely to tail=0 (or requested since).
    stream2 = _FakeDockerStream([(b"2026-12-28T10:00:05.000000000Z ok-line\n", None)])
    c2 = _FakeContainer("abcdef1234567890", "web", logs_stream_obj=stream2)
    frames2: list[AgentStreamFrame] = []
    collector2 = LogCollector(client_factory=lambda: _FakeClient([c2]))
    reason2 = collector2.stream_logs(
        StreamLogsParams(app_id="akira", tail=10, last_event_id="not-a-valid-id"),
        conn=None,
        shutdown_event=threading.Event(),
        on_handshake=lambda _h: None,
        send_frame=frames2.append,
    )
    assert reason2 == "container_stopped"
    assert [f.data["message"] for f in frames2 if f.type == "log"] == ["ok-line"]


def test_stream_logs_shutdown_closes_docker_stream_and_idle_max_duration() -> None:
    # 1. Shutdown closes blocking Docker stream immediately.
    block_ev = threading.Event()
    stream = _FakeDockerStream([(b"2026-12-28T10:00:01.000000000Z first\n", None)], block_event=block_ev)
    c = _FakeContainer("1234561234560000", "web", logs_stream_obj=stream)
    shutdown_ev = threading.Event()
    frames: list[AgentStreamFrame] = []

    def _trigger_shutdown() -> None:
        time.sleep(0.1)
        shutdown_ev.set()

    t = threading.Thread(target=_trigger_shutdown, daemon=True)
    t.start()
    collector = LogCollector(client_factory=lambda: _FakeClient([c]), heartbeat_s=0.05)
    reason = collector.stream_logs(
        StreamLogsParams(app_id="akira"),
        conn=None,
        shutdown_event=shutdown_ev,
        on_handshake=lambda _h: None,
        send_frame=frames.append,
    )
    assert reason == "agent_shutdown"
    assert stream.closed is True
    assert stream._response.closed is True
    assert frames[-1].type == "end" and frames[-1].data["reason"] == "agent_shutdown"

    # 2. Idle timeout end reason with advancing fake clock.
    now = [0.0]

    def _idle_clock() -> float:
        now[0] += 2.0
        return now[0]

    block_ev2 = threading.Event()
    stream2 = _FakeDockerStream([], block_event=block_ev2)
    c2 = _FakeContainer("1234561234560001", "web", logs_stream_obj=stream2)
    frames_idle: list[AgentStreamFrame] = []
    collector_idle = LogCollector(
        client_factory=lambda: _FakeClient([c2]),
        idle_timeout_s=3,
        max_duration_s=100,
        heartbeat_s=50.0,
        clock=_idle_clock,
    )
    reason_idle = collector_idle.stream_logs(
        StreamLogsParams(app_id="akira"),
        conn=None,
        shutdown_event=threading.Event(),
        on_handshake=lambda _h: None,
        send_frame=frames_idle.append,
    )
    assert reason_idle == "idle_timeout"
    assert stream2.closed is True

    # 3. Max duration reached end reason.
    now2 = [0.0]

    def _max_clock() -> float:
        now2[0] += 10.0
        return now2[0]

    block_ev3 = threading.Event()
    stream3 = _FakeDockerStream([], block_event=block_ev3)
    c3 = _FakeContainer("1234561234560002", "web", logs_stream_obj=stream3)
    collector_max = LogCollector(
        client_factory=lambda: _FakeClient([c3]),
        idle_timeout_s=100,
        max_duration_s=5,
        heartbeat_s=50.0,
        clock=_max_clock,
    )
    reason_max = collector_max.stream_logs(
        StreamLogsParams(app_id="akira"),
        conn=None,
        shutdown_event=threading.Event(),
        on_handshake=lambda _h: None,
        send_frame=lambda _f: None,
    )
    assert reason_max == "max_duration_reached"
    assert stream3.closed is True
