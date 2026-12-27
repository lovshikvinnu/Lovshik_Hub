"""Unit tests for Unix socket AgentServer, AgentClient, SO_PEERCRED, and plane separation."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
from unittest.mock import patch

import pytest

from hub.agent.client import (
    AgentClient,
    AgentClientError,
    AgentUnavailableError,
    map_agent_error_to_hub_api_error,
)
from hub.agent.docker_inspect import DockerUnavailableError
from hub.agent.protocol import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    AgentErrorCode,
    AgentOp,
    AgentRequest,
    AgentResponse,
    InspectStackParams,
    read_frame,
    write_frame,
)
from hub.agent.server import (
    AgentAlreadyRunningError,
    AgentSecurityError,
    AgentServer,
    AgentServerConfig,
)
from hub.api.errors import ErrorCode
from hub.config.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeInspector:
    def __init__(self, *, raise_unavailable: bool = False) -> None:
        self.raise_unavailable = raise_unavailable

    def ping(self) -> dict[str, object]:
        if self.raise_unavailable:
            raise DockerUnavailableError("daemon down")
        return {
            "docker_reachable": True,
            "docker_version": "29.1.3",
            "docker_api_version": "1.52",
            "compose_available": True,
            "compose_version": "2.40.3",
            "caddy_reachable": False,
            "caddy_status": None,
        }

    def inspect_stack(self, params: InspectStackParams) -> dict[str, object]:
        if self.raise_unavailable:
            raise DockerUnavailableError("daemon down")
        return {
            "apps": [
                {
                    "app_id": params.app_id or "akira",
                    "app_row_id": params.app_row_id,
                    "deployment_id": "dep-1",
                    "source_rev": "a" * 40,
                    "manifest_version": "1.0",
                    "derived_actual_state": "running_healthy",
                    "containers": [],
                }
            ]
        }


def _start_server_thread(
    server: AgentServer,
) -> threading.Thread:
    server.bind()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def _make_dev_config(tmp_path: Path) -> AgentServerConfig:
    sock_dir = tmp_path / "run"
    sock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return AgentServerConfig(
        socket_path=sock_dir / "agent.sock",
        runtime_dir=runtime_dir,
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
    )


def test_ipc_ping_inspect_and_unsupported_ops_roundtrip(tmp_path: Path) -> None:
    cfg = _make_dev_config(tmp_path)
    server = AgentServer(cfg, inspector=_FakeInspector())
    thread = _start_server_thread(server)
    try:
        client = AgentClient(cfg.socket_path, connect_timeout_s=2.0)

        ping_res = client.ping(request_id="req-ping-1", actor_id="admin-1")
        assert ping_res["docker_reachable"] is True
        assert ping_res["compose_version"] == "2.40.3"

        inspect_res = client.inspect_stack(
            InspectStackParams(app_id="akira", app_row_id="row-1"),
            request_id="req-inspect-1",
            actor_id="admin-1",
        )
        assert inspect_res["apps"][0]["app_id"] == "akira"
        assert inspect_res["apps"][0]["derived_actual_state"] == "running_healthy"

        # Reserved and arbitrary operations must return UNSUPPORTED_OPERATION.
        for op in (
            AgentOp.DEPLOY_STACK.value,
            AgentOp.STOP_STACK.value,
            AgentOp.SYNC_CADDY_ROUTE.value,
            AgentOp.PURGE_STACK.value,
            "stream_logs",
            "exec",
        ):
            with pytest.raises(AgentClientError) as exc_info:
                client.call(AgentRequest(request_id=f"req-{op}", op=op, params={}))
            assert exc_info.value.code is AgentErrorCode.UNSUPPORTED_OPERATION
    finally:
        server.request_stop()
        thread.join(timeout=3.0)
        assert not cfg.socket_path.exists()


def test_ipc_docker_unavailable_maps_to_503(tmp_path: Path) -> None:
    cfg = _make_dev_config(tmp_path)
    server = AgentServer(cfg, inspector=_FakeInspector(raise_unavailable=True))
    thread = _start_server_thread(server)
    try:
        client = AgentClient(cfg.socket_path)
        with pytest.raises(AgentUnavailableError) as exc_info:
            client.ping(request_id="req-unavail-1")
        assert exc_info.value.code is AgentErrorCode.DOCKER_UNAVAILABLE
        api_err = map_agent_error_to_hub_api_error(exc_info.value)
        assert api_err.code is ErrorCode.AGENT_UNAVAILABLE
    finally:
        server.request_stop()
        thread.join(timeout=3.0)


def test_client_rejects_unsafe_socket_paths_and_permissions(tmp_path: Path) -> None:
    # 1. Missing socket
    missing = tmp_path / "missing_dir" / "agent.sock"
    with pytest.raises(AgentUnavailableError):
        AgentClient(missing).ping(request_id="r1")

    # 2. Symlinked parent directory
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir(mode=0o700)
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(AgentUnavailableError):
        AgentClient(link_dir / "agent.sock").ping(request_id="r2")

    # 3. Group-writable parent directory (0770)
    gw_dir = tmp_path / "gw_dir"
    gw_dir.mkdir(mode=0o700)
    os.chmod(gw_dir, 0o770)
    with pytest.raises(AgentUnavailableError):
        AgentClient(gw_dir / "agent.sock").ping(request_id="r3")

    # 4. Regular file at socket path
    ok_dir = tmp_path / "ok_dir"
    ok_dir.mkdir(mode=0o700)
    reg_file = ok_dir / "agent.sock"
    reg_file.write_text("not a socket")
    os.chmod(reg_file, 0o600)
    with pytest.raises(AgentUnavailableError):
        AgentClient(reg_file).ping(request_id="r4")

    # 5. Symlinked socket path
    cfg = _make_dev_config(tmp_path / "real_srv")
    server = AgentServer(cfg, inspector=_FakeInspector())
    thread = _start_server_thread(server)
    try:
        sym_sock = ok_dir / "sym.sock"
        sym_sock.symlink_to(cfg.socket_path)
        with pytest.raises(AgentUnavailableError):
            AgentClient(sym_sock).ping(request_id="r5")

        # 6. World-accessible socket (0666)
        os.chmod(cfg.socket_path, 0o666)
        with pytest.raises(AgentUnavailableError):
            AgentClient(cfg.socket_path).ping(request_id="r6")
    finally:
        server.request_stop()
        thread.join(timeout=3.0)


def test_so_peercred_rejects_unauthorized_uid_before_reading(tmp_path: Path) -> None:
    cfg = _make_dev_config(tmp_path)
    server = AgentServer(cfg, inspector=_FakeInspector())

    fake_uid = os.getuid() + 12345
    fake_cred = struct.pack("3i", 9999, fake_uid, 9999)

    class _FakeConn:
        def __init__(self) -> None:
            self.closed = False

        def getsockopt(self, level: int, optname: int, buflen: int) -> bytes:
            assert level == socket.SOL_SOCKET
            assert optname == socket.SO_PEERCRED
            return fake_cred

        def settimeout(self, _timeout: float) -> None:
            raise AssertionError("Must close unauthorized peer without setting read timeout!")

        def recv(self, _n: int) -> bytes:
            raise AssertionError("Must NOT read any bytes from unauthorized peer!")

        def close(self) -> None:
            self.closed = True

    conn = _FakeConn()
    assert server._conn_semaphore.acquire(blocking=False)
    server._handle_connection_guarded(conn)  # type: ignore[arg-type]
    assert conn.closed is True


def test_production_without_allowed_peer_uid_fails_closed(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_AGENT_SOCKET_PATH": str(tmp_path / "run" / "agent.sock"),
            "HUB_AGENT_RUNTIME_DIR": str(tmp_path / "runtime"),
        }
    )
    with pytest.raises(AgentSecurityError, match="HUB_AGENT_ALLOWED_PEER_UID"):
        AgentServerConfig.from_settings(settings)


def test_flock_prevents_second_server_and_stale_socket_cleanup(tmp_path: Path) -> None:
    cfg = _make_dev_config(tmp_path)
    srv1 = AgentServer(cfg, inspector=_FakeInspector())
    srv1.bind()
    try:
        srv2 = AgentServer(cfg, inspector=_FakeInspector())
        with pytest.raises(AgentAlreadyRunningError):
            srv2.bind()
    finally:
        srv1.close()

    # Non-socket file at socket path is never unlinked.
    cfg.socket_path.write_text("keep-me")
    srv_file = AgentServer(cfg, inspector=_FakeInspector())
    with pytest.raises(AgentSecurityError, match="non-socket"):
        srv_file.bind()
    assert cfg.socket_path.exists()
    cfg.socket_path.unlink()

    # Dead stale socket (ECONNREFUSED) is unlinked and replaced cleanly.
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(cfg.socket_path))
    dead.close()
    assert cfg.socket_path.exists()

    srv3 = AgentServer(cfg, inspector=_FakeInspector())
    srv3.bind()
    try:
        assert cfg.socket_path.exists()
    finally:
        srv3.close()
    assert not cfg.socket_path.exists()


def test_map_agent_error_to_hub_api_error_covers_all_codes() -> None:
    cases = [
        (AgentErrorCode.DOCKER_UNAVAILABLE, ErrorCode.AGENT_UNAVAILABLE),
        (AgentErrorCode.CADDY_UNREACHABLE, ErrorCode.AGENT_UNAVAILABLE),
        (AgentErrorCode.LOCK_HELD, ErrorCode.STATE_OR_LOCK_CONFLICT),
        (AgentErrorCode.SECURITY_VIOLATION, ErrorCode.COMPOSE_SECURITY_VIOLATION),
        (AgentErrorCode.COMPOSE_POLICY_VIOLATION, ErrorCode.COMPOSE_SECURITY_VIOLATION),
        (AgentErrorCode.BIND_MOUNT_ESCAPE, ErrorCode.COMPOSE_SECURITY_VIOLATION),
        (AgentErrorCode.VALIDATION_ERROR, ErrorCode.MANIFEST_VALIDATION_FAILED),
        (AgentErrorCode.MISSING_REQUIRED_SECRETS, ErrorCode.MANIFEST_VALIDATION_FAILED),
        (AgentErrorCode.ROUTE_CONFLICT, ErrorCode.DUPLICATE_APP_ID),
        (AgentErrorCode.INVALID_REQUEST, ErrorCode.INTERNAL_ERROR),
        (AgentErrorCode.UNSUPPORTED_OPERATION, ErrorCode.INTERNAL_ERROR),
        (AgentErrorCode.INTERNAL_ERROR, ErrorCode.INTERNAL_ERROR),
    ]
    for agent_code, expected_hub_code in cases:
        err = AgentClientError(code=agent_code, detail="safe detail")
        mapped = map_agent_error_to_hub_api_error(err)
        assert mapped.code is expected_hub_code


def test_plane_separation_import_rules() -> None:
    # Importing control-plane & protocol modules must NOT import docker.
    proc_cp = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.agent.protocol, hub.agent.client, hub.app; "
                "assert 'docker' not in sys.modules, 'docker leaked into control plane!'"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc_cp.returncode == 0

    # Importing agent server & docker_inspect must NOT import fastapi, starlette, or hub.db.engine.
    proc_agent = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.agent.server, hub.agent.docker_inspect; "
                "assert 'fastapi' not in sys.modules, 'fastapi leaked into agent!'; "
                "assert 'starlette' not in sys.modules, 'starlette leaked into agent!'; "
                "assert 'hub.db.engine' not in sys.modules, 'hub.db.engine leaked into agent!'"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc_agent.returncode == 0


def test_invalid_request_id_returns_structured_invalid_request_unknown(tmp_path: Path) -> None:
    cfg = _make_dev_config(tmp_path)
    server = AgentServer(cfg, inspector=_FakeInspector())
    thread = _start_server_thread(server)
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        try:
            sock.connect(str(cfg.socket_path))
            write_frame(
                sock,
                {"protocol_version": "1.0", "request_id": "bad id!", "op": "ping", "params": {}},
                max_bytes=MAX_REQUEST_BYTES,
            )
            raw_resp = read_frame(sock, max_bytes=MAX_RESPONSE_BYTES)
        finally:
            sock.close()

        resp = AgentResponse.model_validate(raw_resp)
        assert resp.ok is False
        assert resp.request_id == "unknown"
        assert resp.error is not None
        assert resp.error.code is AgentErrorCode.INVALID_REQUEST
    finally:
        server.request_stop()
        thread.join(timeout=3.0)


@pytest.mark.parametrize("bad_mode", [0o770, 0o777])
def test_runtime_dir_unsafe_permissions_rejected(tmp_path: Path, bad_mode: int) -> None:
    cfg = _make_dev_config(tmp_path)
    os.chmod(cfg.runtime_dir, bad_mode)
    server = AgentServer(cfg, inspector=_FakeInspector())
    with pytest.raises(AgentSecurityError, match="runtime_dir has unsafe permissions"):
        server.bind()
