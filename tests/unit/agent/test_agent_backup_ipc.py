"""Real local AF_UNIX IPC tests for _backup_semaphore(1) isolation and all 7 backup RPCs."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Any

from pydantic import ValidationError
import pytest

from hub.agent.client import AgentClient, AgentClientError
from hub.agent.protocol import (
    AgentErrorCode,
    CheckBackupRepoParams,
    InitBackupRepoParams,
    PruneBackupsParams,
    RestoreBackupParams,
    RunBackupParams,
    RunPreBackupHookParams,
    SyncBackupOffsiteParams,
)
from hub.agent.server import AgentServer, AgentServerConfig


class _FakeInspector:
    def ping(self) -> dict[str, Any]:
        return {"docker_reachable": True, "compose_available": True, "caddy_reachable": True}


class _FakeBackupManager:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def get_repo_status(self, *, repo_busy: bool = False) -> dict[str, Any]:
        return {"backend": "local", "restic_available": True, "repo_busy": repo_busy}

    def init_repo(self, *, confirm_init: bool, repo_backend: str = "local") -> dict[str, Any]:
        return {"backend": repo_backend, "initialized": confirm_init, "already_initialized": False}

    def run_pre_backup_hook(self, **_kwargs: Any) -> dict[str, Any]:
        return {"executed": True, "exit_code": 0, "timed_out": False, "output_excerpt": "ok"}

    def run_backup(self, **_kwargs: Any) -> dict[str, Any]:
        self.entered.set()
        self.release.wait(timeout=5.0)
        return {"snapshot_id": "abcdef12", "repo_backend": "local"}

    def prune_backups(self, **_kwargs: Any) -> dict[str, Any]:
        return {"dry_run": True, "removed_count": 0}

    def check_repo(self, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "errors_found": False}

    def restore_backup(self, **_kwargs: Any) -> dict[str, Any]:
        return {"mode": "drill", "target_layer": "layer2", "tar_validated": True}

    def sync_backup_offsite(self, **_kwargs: Any) -> dict[str, Any]:
        return {"copied": [], "copied_count": 0, "skipped_count": 0, "duration_ms": 5, "output_excerpt": "ok"}


def test_backup_semaphore_isolation_and_all_7_client_rpcs(tmp_path: Path) -> None:
    sock_dir = tmp_path / "sock"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    cfg = AgentServerConfig(
        socket_path=sock_path,
        runtime_dir=tmp_path / "runtime",
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
        max_concurrent_connections=2,
        max_concurrent_streams=2,
    )
    mgr = _FakeBackupManager()
    server = AgentServer(cfg, inspector=_FakeInspector(), backup_manager=mgr)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.02)

        client = AgentClient(sock_path)
        assert client.get_backup_repo_status(request_id="st-0")["repo_busy"] is False

        # Start slow backup holding _backup_semaphore(1).
        bkp_result: list[dict[str, Any]] = []
        bkp_thread = threading.Thread(
            target=lambda: bkp_result.append(
                client.run_backup(
                    RunBackupParams(backup_id="b1", layer="layer1", staging_subdir="b1"),
                    request_id="bkp-1",
                    timeout_seconds=10.0,
                )
            ),
            daemon=True,
        )
        bkp_thread.start()
        assert mgr.entered.wait(timeout=2.0)

        # While _backup_semaphore is held, ping AND get_backup_repo_status succeed immediately!
        assert client.ping(request_id="ping-busy")["docker_reachable"] is True
        assert client.get_backup_repo_status(request_id="st-busy")["repo_busy"] is True

        # Second backup/check/restore immediately return LOCK_HELD with retry_after_s=10!
        for req_id, fn in (
            ("bkp-2", lambda: client.run_backup(RunBackupParams(backup_id="b2", layer="layer1", staging_subdir="b2"), request_id="bkp-2")),
            ("chk-busy", lambda: client.check_backup_repo(CheckBackupRepoParams(), request_id="chk-busy")),
            ("rst-busy", lambda: client.restore_backup(RestoreBackupParams(restore_job_id="r1", snapshot_id="abcdef12", target_layer="layer1", mode="drill"), request_id="rst-busy")),
            ("sync-busy", lambda: client.sync_backup_offsite(SyncBackupOffsiteParams(snapshot_ids=["abcdef12"]), request_id="sync-busy")),
        ):
            with pytest.raises(AgentClientError) as exc_info:
                fn()
            assert exc_info.value.code is AgentErrorCode.LOCK_HELD, req_id
            assert exc_info.value.details["retry_after_s"] == 10

        mgr.release.set()
        bkp_thread.join(timeout=3.0)
        assert bkp_result and bkp_result[0]["snapshot_id"] == "abcdef12"

        # Round-trip remaining client ops after lock release.
        assert client.init_backup_repo(InitBackupRepoParams(confirm_init=True), request_id="init-1")["initialized"] is True
        assert client.run_pre_backup_hook(RunPreBackupHookParams(app_id="akira", service="db", executable="redis-cli", args=["SAVE"]), request_id="hk-1")["executed"] is True
        assert client.prune_backups(PruneBackupsParams(dry_run=True), request_id="pr-1")["dry_run"] is True
        assert client.check_backup_repo(CheckBackupRepoParams(read_data_subset="none"), request_id="chk-1")["ok"] is True
        assert client.restore_backup(RestoreBackupParams(restore_job_id="r2", snapshot_id="abcdef12", target_layer="layer2", mode="drill", app_id="akira", target_volumes=["akira_data"]), request_id="rst-1")["tar_validated"] is True
        assert client.sync_backup_offsite(SyncBackupOffsiteParams(snapshot_ids=["abcdef12"]), request_id="sync-1", timeout_seconds=1800.0)["copied_count"] == 0

        # repo_backend defaults to "local" on init/check/prune/restore.
        assert InitBackupRepoParams(confirm_init=True).repo_backend == "local"
        assert CheckBackupRepoParams().repo_backend == "local"
        assert PruneBackupsParams().repo_backend == "local"
        assert RestoreBackupParams(restore_job_id="r3", snapshot_id="abcdef12", target_layer="layer1", mode="drill").repo_backend == "local"

        # Invalid snapshot IDs (including leading -) rejected.
        for bad_snap in (["--from-repo"], ["UPPERHEX12"], ["short"], ["abcdef12!"]):
            with pytest.raises(ValidationError):
                SyncBackupOffsiteParams(snapshot_ids=bad_snap)

        # extra="forbid" rejects unexpected fields.
        with pytest.raises(ValidationError):
            RunBackupParams(backup_id="b3", layer="layer1", staging_subdir="b3", unexpected="no")  # type: ignore[call-arg]
    finally:
        mgr.release.set()
        server.request_stop()
        thread.join(timeout=3.0)


def test_agent_client_allows_long_backup_socket_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket as _socket

    from hub.agent.protocol import AgentOp, AgentRequest, AgentResponse

    sock_dir = tmp_path / "sock_t"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    cfg = AgentServerConfig(
        socket_path=sock_path,
        runtime_dir=tmp_path / "runtime_t",
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
    )
    server = AgentServer(cfg, inspector=_FakeInspector(), backup_manager=_FakeBackupManager())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.02)

        timeouts_seen: list[float | None] = []
        orig_socket = _socket.socket

        class _RecordingSocket(orig_socket):  # type: ignore[misc,valid-type]
            def settimeout(self, value: float | None) -> None:
                timeouts_seen.append(value)
                super().settimeout(value)

        monkeypatch.setattr("hub.agent.client.socket.socket", _RecordingSocket)

        client = AgentClient(sock_path)
        req = AgentRequest(
            request_id="long-1",
            op=AgentOp.CHECK_BACKUP_REPO.value,
            timeout_seconds=1800.0,
            params={},
        )
        res = client.call(req)
        assert res["ok"] is True
        assert 1802.0 in timeouts_seen
        assert 610.0 not in timeouts_seen

        # Non-backup op still rejected above 600.0s by AgentRequest.
        with pytest.raises(ValidationError):
            AgentRequest(request_id="bad-t", op=AgentOp.PING.value, timeout_seconds=601.0)
        del AgentResponse
    finally:
        server.request_stop()
        thread.join(timeout=3.0)
