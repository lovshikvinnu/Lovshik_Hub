"""Real local AF_UNIX IPC tests for isolated streaming pool, timeouts, and shutdown."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import threading
import time
from typing import Any

from hub.agent.client import AgentClient
from hub.agent.protocol import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    MAX_STREAM_FRAME_BYTES,
    AgentErrorCode,
    AgentOp,
    AgentRequest,
    AgentResponse,
    read_frame,
    read_stream_frame,
    write_frame,
    write_stream_frame,
)
from hub.agent.protocol import AgentStreamFrame
from hub.agent.server import AgentServer, AgentServerConfig


class _FakeInspector:
    def ping(self) -> dict[str, Any]:
        return {"docker_reachable": True, "compose_available": True, "caddy_reachable": False}


class _FakeSecretProvider:
    def __init__(self) -> None:
        self.cleared = threading.Event()

    def clear_redaction_cache(self) -> None:
        self.cleared.set()


class _FakeLogCollector:
    """Blocks streams until client disconnects or server shuts down, tracking active slots."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.closed_events: list[str] = []
        self.all_entered = threading.Event()

    def stream_logs(
        self,
        params: Any,
        *,
        conn: socket.socket | None,
        shutdown_event: threading.Event,
        on_handshake: Any,
    ) -> str:
        with self.lock:
            self.active += 1
        on_handshake(
            {
                "stream_started": True,
                "app_id": params.app_id,
                "services": ["web"],
                "max_duration_s": 60,
                "idle_timeout_s": 60,
                "heartbeat_s": 15.0,
            }
        )
        try:
            assert conn is not None
            conn.settimeout(0.1)
            while not shutdown_event.is_set():
                try:
                    peek = conn.recv(1, socket.MSG_PEEK | getattr(socket, "MSG_DONTWAIT", 0))
                    if peek == b"":
                        with self.lock:
                            self.closed_events.append(params.app_id)
                        return "client_disconnected"
                except (BlockingIOError, TimeoutError):
                    pass
                except OSError:
                    with self.lock:
                        self.closed_events.append(params.app_id)
                    return "client_disconnected"
                time.sleep(0.03)
            write_stream_frame(
                conn,
                AgentStreamFrame(type="end", data={"reason": "agent_shutdown"}),
                max_bytes=MAX_STREAM_FRAME_BYTES,
            )
            return "agent_shutdown"
        finally:
            with self.lock:
                self.active -= 1


def _open_stream(sock_path: Path, req_id: str, app_id: str) -> tuple[socket.socket, AgentResponse]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(3.0)
    sock.connect(str(sock_path))
    req = AgentRequest(
        request_id=req_id,
        op=AgentOp.STREAM_LOGS.value,
        params={"app_id": app_id},
    )
    write_frame(sock, req, max_bytes=MAX_REQUEST_BYTES)
    resp = AgentResponse.model_validate(read_frame(sock, max_bytes=MAX_RESPONSE_BYTES))
    return sock, resp


def test_silent_client_times_out_without_holding_pool_slots(tmp_path: Path) -> None:
    sock_dir = tmp_path / "sock"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    runtime_dir = tmp_path / "runtime"
    cfg = AgentServerConfig(
        socket_path=sock_path,
        runtime_dir=runtime_dir,
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
        request_read_timeout_s=0.3,
        max_concurrent_connections=2,
        max_concurrent_streams=2,
    )
    server = AgentServer(cfg, inspector=_FakeInspector(), log_collector=_FakeLogCollector())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.02)

        silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        silent.connect(str(sock_path))
        try:
            # While silent client waits for initial frame timeout, RPC still succeeds immediately.
            client = AgentClient(sock_path)
            assert client.ping(request_id="ping-during-silent")["docker_reachable"] is True
            silent.settimeout(1.5)
            assert silent.recv(1) == b""
        finally:
            silent.close()
    finally:
        server.request_stop()
        thread.join(timeout=3.0)


def test_isolated_stream_pool_per_app_cap_disconnect_and_shutdown_clear(tmp_path: Path) -> None:
    sock_dir = tmp_path / "sock"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    runtime_dir = tmp_path / "runtime"
    cfg = AgentServerConfig(
        socket_path=sock_path,
        runtime_dir=runtime_dir,
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
        request_read_timeout_s=2.0,
        max_concurrent_connections=2,
        max_concurrent_streams=3,
        max_streams_per_app=2,
    )
    secrets_prov = _FakeSecretProvider()
    collector = _FakeLogCollector()
    server = AgentServer(
        cfg,
        inspector=_FakeInspector(),
        secret_provider=secrets_prov,
        log_collector=collector,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opened: list[socket.socket] = []
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.02)

        # Open 2 streams on app1 (hits per-app cap of 2 even though global cap is 3).
        s1, r1 = _open_stream(sock_path, "s1", "app-one")
        opened.append(s1)
        assert r1.ok is True and r1.result and r1.result["stream_started"] is True

        s2, r2 = _open_stream(sock_path, "s2", "app-one")
        opened.append(s2)
        assert r2.ok is True

        s3_rejected, r3 = _open_stream(sock_path, "s3", "app-one")
        try:
            assert r3.ok is False and r3.error is not None
            assert r3.error.code is AgentErrorCode.LOCK_HELD
            assert r3.error.details["retry_after_s"] == 5
        finally:
            s3_rejected.close()

        # Open 3rd global stream on a different app -> succeeds and fills global cap (3/3).
        s4, r4 = _open_stream(sock_path, "s4", "app-two")
        opened.append(s4)
        assert r4.ok is True

        # 4th global stream rejected immediately with retry_after_s=5.
        s5_rejected, r5 = _open_stream(sock_path, "s5", "app-three")
        try:
            assert r5.ok is False and r5.error is not None
            assert r5.error.details["retry_after_s"] == 5
        finally:
            s5_rejected.close()

        # HQ Condition 3: while ALL stream slots are full, RPC ping still succeeds immediately!
        client = AgentClient(sock_path)
        assert client.ping(request_id="ping-under-full-streams")["docker_reachable"] is True

        # Disconnect s1 -> slot frees within 2.0s and new stream for app-one succeeds.
        s1.close()
        opened.remove(s1)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with collector.lock:
                if collector.active == 2:
                    break
            time.sleep(0.03)
        assert collector.active == 2

        s6, r6 = _open_stream(sock_path, "s6", "app-one")
        opened.append(s6)
        assert r6.ok is True

        # Shutdown emits agent_shutdown end frame and clears secret redaction cache.
        server.request_stop()
        end_frame = read_stream_frame(s6)
        assert end_frame.type == "end"
        assert end_frame.data["reason"] == "agent_shutdown"
        thread.join(timeout=3.0)
        assert secrets_prov.cleared.is_set()
    finally:
        for s in opened:
            try:
                s.close()
            except OSError:
                pass
        server.request_stop()
        thread.join(timeout=3.0)
