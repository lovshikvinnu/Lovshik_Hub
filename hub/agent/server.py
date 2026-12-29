"""Restricted local Unix socket execution agent server.

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
``hub.api.*``, or ``hub.db.engine``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import errno
import fcntl
import logging
import os
from pathlib import Path
import signal
import socket
import stat
import struct
import threading
import time
from typing import Any

from pydantic import ValidationError

from hub.agent.backup import BackupError
from hub.agent.caddy import CaddyReloadError, CaddyUnreachableError, CaddyValidateError
from hub.agent.compose import ComposeExecutionError, ComposePolicyError, StackLockError
from hub.agent.docker_inspect import DockerInspector, DockerUnavailableError
from hub.agent.git_source import GitSourceError
from hub.agent.protocol import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    AgentErrorCode,
    AgentErrorPayload,
    AgentOp,
    AgentRequest,
    AgentResponse,
    CheckBackupRepoParams,
    DeleteSecretParams,
    DeployStackParams,
    GetBackupRepoStatusParams,
    GetTelemetryParams,
    InitBackupRepoParams,
    InspectStackParams,
    ListSecretKeysParams,
    PingParams,
    ProtocolError,
    PruneBackupsParams,
    PurgeStackParams,
    ReadLogsParams,
    RestoreBackupParams,
    RunBackupParams,
    RunPreBackupHookParams,
    StopStackParams,
    StreamLogsParams,
    SyncBackupOffsiteParams,
    SyncCaddyRouteParams,
    UpsertSecretsParams,
    is_valid_request_id,
    read_frame,
    write_frame,
)
from hub.agent.secrets_provider import (
    MissingRequiredSecretsError,
    SopsOperationError,
    SopsUnavailableError,
)
from hub.config.settings import Settings

logger = logging.getLogger(__name__)

_PEERCRED_STRUCT = struct.Struct("3i")
_SNDTIMEO_STRUCT = struct.Struct("ll")
_STREAM_SEND_TIMEOUT_S = 5
_BACKUP_EXCLUSIVE_OPS = frozenset(
    {
        AgentOp.INIT_BACKUP_REPO.value,
        AgentOp.RUN_PRE_BACKUP_HOOK.value,
        AgentOp.RUN_BACKUP.value,
        AgentOp.PRUNE_BACKUPS.value,
        AgentOp.CHECK_BACKUP_REPO.value,
        AgentOp.RESTORE_BACKUP.value,
        AgentOp.SYNC_BACKUP_OFFSITE.value,
    }
)


class AgentAlreadyRunningError(RuntimeError):
    """Raised when another execution agent holds the runtime lock or live socket."""


class AgentSecurityError(RuntimeError):
    """Raised when socket path, parent directory, or configuration fails security checks."""


@dataclass(frozen=True)
class AgentServerConfig:
    """Validated runtime configuration for ``AgentServer``."""

    socket_path: Path
    runtime_dir: Path
    env: str = "production"
    allowed_peer_uids: frozenset[int] = frozenset()
    request_read_timeout_s: float = 2.0
    max_concurrent_connections: int = 8
    max_concurrent_streams: int = 4
    max_streams_per_app: int = 2

    def __post_init__(self) -> None:
        if self.env not in ("production", "development"):
            raise ValueError(f"Unsupported HUB_ENV value: {self.env!r}.")
        if self.env == "production" and not self.allowed_peer_uids:
            raise AgentSecurityError(
                "HUB_AGENT_ALLOWED_PEER_UID must be configured when HUB_ENV=production."
            )
        if not self.allowed_peer_uids:
            raise AgentSecurityError("allowed_peer_uids must not be empty.")
        if self.max_concurrent_connections < 1:
            raise ValueError("max_concurrent_connections must be >= 1.")
        if self.max_concurrent_streams < 1:
            raise ValueError("max_concurrent_streams must be >= 1.")
        if self.max_streams_per_app < 1:
            raise ValueError("max_streams_per_app must be >= 1.")
        if self.request_read_timeout_s <= 0:
            raise ValueError("request_read_timeout_s must be > 0.")

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentServerConfig:
        """Build a fail-closed ``AgentServerConfig`` from ``Settings``."""
        if settings.agent_allowed_peer_uid is None:
            if settings.env == "production":
                raise AgentSecurityError(
                    "HUB_AGENT_ALLOWED_PEER_UID must be set when HUB_ENV=production."
                )
            allowed_uids = frozenset({os.getuid()})
        else:
            allowed_uids = frozenset({settings.agent_allowed_peer_uid})
        return cls(
            socket_path=settings.agent_socket_path,
            runtime_dir=settings.agent_runtime_dir,
            env=settings.env,
            allowed_peer_uids=allowed_uids,
            max_concurrent_streams=settings.log_max_concurrent_streams,
        )


def _get_peer_uid(conn: socket.socket) -> int:
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED_STRUCT.size)
    _pid, uid, _gid = _PEERCRED_STRUCT.unpack(raw)
    return uid


def _ensure_secure_socket_dir(parent: Path, *, env: str) -> None:
    expected_mode = 0o750 if env == "production" else 0o700
    if not os.path.lexists(parent):
        os.makedirs(parent, mode=expected_mode, exist_ok=True)
        os.chmod(parent, expected_mode)
        return

    st = os.lstat(parent)
    if not stat.S_ISDIR(st.st_mode):
        raise AgentSecurityError(
            f"Agent socket parent directory must be a real directory (not a symlink): {parent}"
        )
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o027) != 0:
        raise AgentSecurityError(
            f"Agent socket parent directory has unsafe permissions ({oct(mode)}): {parent}"
        )


def _cleanup_stale_socket(socket_path: Path) -> None:
    if not os.path.lexists(socket_path):
        return
    st = os.lstat(socket_path)
    if not stat.S_ISSOCK(st.st_mode):
        raise AgentSecurityError(
            f"Refusing to remove non-socket file at agent socket path: {socket_path}"
        )
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(str(socket_path))
    except ConnectionRefusedError:
        os.unlink(socket_path)
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            os.unlink(socket_path)
        else:
            raise AgentSecurityError(
                f"Unable to verify stale socket state at {socket_path}."
            ) from exc
    else:
        raise AgentAlreadyRunningError(
            f"Another agent instance is already listening on {socket_path}."
        )
    finally:
        probe.close()


def _acquire_runtime_lock(runtime_dir: Path) -> int:
    if not os.path.lexists(runtime_dir):
        os.makedirs(runtime_dir, mode=0o700, exist_ok=True)
        os.chmod(runtime_dir, 0o700)
    else:
        st = os.lstat(runtime_dir)
        if not stat.S_ISDIR(st.st_mode):
            raise AgentSecurityError(
                f"Agent runtime_dir must be a real directory (not a symlink): {runtime_dir}"
            )
        mode = stat.S_IMODE(st.st_mode)
        if (mode & 0o077) != 0:
            raise AgentSecurityError(
                f"Agent runtime_dir has unsafe permissions ({oct(mode)}): {runtime_dir}"
            )

    lock_path = runtime_dir / "agent.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            raise AgentAlreadyRunningError(
                f"Another agent instance already holds lock {lock_path}."
            ) from exc
        raise
    return fd


class AgentServer:
    """Restricted Unix socket JSON-RPC server supporting ``ping`` and ``inspect_stack``."""

    def __init__(
        self,
        config: AgentServerConfig,
        inspector: DockerInspector | Any | None = None,
        stack_manager: Any | None = None,
        caddy_manager: Any | None = None,
        secret_provider: Any | None = None,
        log_collector: Any | None = None,
        telemetry_collector: Any | None = None,
        backup_manager: Any | None = None,
    ) -> None:
        self.config = config
        self._inspector = DockerInspector() if inspector is None else inspector
        self._stack_manager = stack_manager
        self._caddy_manager = caddy_manager
        self._secret_provider = secret_provider
        self._log_collector = log_collector
        self._telemetry_collector = telemetry_collector
        self._backup_manager = backup_manager
        self._lock_fd: int | None = None
        self._listen_sock: socket.socket | None = None
        self._socket_identity: tuple[int, int] | None = None
        self._stop_event = threading.Event()
        # Isolated execution pools (HQ Condition 3):
        # - pre_read reads the initial frame with a 2.0s timeout before touching RPC or stream pools.
        # - _rpc_semaphore / _rpc_executor serve short RPCs exclusively.
        # - _stream_semaphore / _stream_executor serve live stream_logs exclusively.
        # - _backup_semaphore(1) / _backup_executor serialize backup/hook/prune/check/restore ops.
        pre_read_cap = config.max_concurrent_connections + config.max_concurrent_streams + 16
        self._pre_read_semaphore = threading.BoundedSemaphore(pre_read_cap)
        self._rpc_semaphore = threading.BoundedSemaphore(config.max_concurrent_connections)
        # Backwards-compatible alias for legacy unit tests inspecting the RPC semaphore.
        self._conn_semaphore = self._rpc_semaphore
        self._stream_semaphore = threading.BoundedSemaphore(config.max_concurrent_streams)
        self._backup_semaphore = threading.BoundedSemaphore(1)
        self._backup_busy_lock = threading.Lock()
        self._backup_busy = False
        self._effective_per_app_stream_cap = min(
            config.max_streams_per_app,
            config.max_concurrent_streams,
        )
        self._stream_counts_lock = threading.Lock()
        self._active_streams_by_app: dict[str, int] = {}
        self._pre_read_executor: ThreadPoolExecutor | None = None
        self._rpc_executor: ThreadPoolExecutor | None = None
        self._stream_executor: ThreadPoolExecutor | None = None
        self._backup_executor: ThreadPoolExecutor | None = None

    def bind(self) -> None:
        """Acquire lock, validate directories, handle stale socket, and bind securely."""
        if self._listen_sock is not None:
            return

        lock_fd = _acquire_runtime_lock(self.config.runtime_dir)
        sock: socket.socket | None = None
        try:
            _ensure_secure_socket_dir(self.config.socket_path.parent, env=self.config.env)
            _cleanup_stale_socket(self.config.socket_path)

            expected_mode = 0o660 if self.config.env == "production" else 0o600
            bind_umask = 0o117 if self.config.env == "production" else 0o177

            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            # Zero bind-time permission race: narrow umask around bind() before starting workers.
            old_umask = os.umask(bind_umask)
            try:
                sock.bind(str(self.config.socket_path))
            finally:
                os.umask(old_umask)

            os.chmod(self.config.socket_path, expected_mode)
            st_after = os.lstat(self.config.socket_path)
            if (
                not stat.S_ISSOCK(st_after.st_mode)
                or (stat.S_IMODE(st_after.st_mode) & 0o007) != 0
            ):
                raise AgentSecurityError("Bound agent socket failed permission verification.")

            sock.listen(self.config.max_concurrent_connections * 2)
            sock.settimeout(0.25)

            self._lock_fd = lock_fd
            self._listen_sock = sock
            self._socket_identity = (st_after.st_dev, st_after.st_ino)
        except Exception:
            if sock is not None:
                sock.close()
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
            raise

    def request_stop(self) -> None:
        """Signal the accept loop to stop cleanly."""
        self._stop_event.set()

    def close(self) -> None:
        """Shut down listening socket, executor, owned socket file, and runtime lock."""
        self._stop_event.set()
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
            self._listen_sock = None

        if self._pre_read_executor is not None:
            self._pre_read_executor.shutdown(wait=True, cancel_futures=False)
            self._pre_read_executor = None

        if self._stream_executor is not None:
            self._stream_executor.shutdown(wait=True, cancel_futures=False)
            self._stream_executor = None

        if self._backup_executor is not None:
            self._backup_executor.shutdown(wait=True, cancel_futures=False)
            self._backup_executor = None

        if self._rpc_executor is not None:
            self._rpc_executor.shutdown(wait=True, cancel_futures=False)
            self._rpc_executor = None

        if self._secret_provider is not None:
            clear_fn = getattr(self._secret_provider, "clear_redaction_cache", None)
            if callable(clear_fn):
                try:
                    clear_fn()
                except Exception:
                    logger.exception("Failed to clear secret redaction cache during shutdown.")

        if self._socket_identity is not None:
            try:
                st = os.lstat(self.config.socket_path)
                if (st.st_dev, st.st_ino) == self._socket_identity:
                    os.unlink(self.config.socket_path)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Failed to unlink agent socket during shutdown.")
            self._socket_identity = None

        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None

    def serve_forever(self) -> None:
        """Bind (if needed) and process connections until ``request_stop()`` is called."""
        self.bind()
        assert self._listen_sock is not None
        pre_read_cap = (
            self.config.max_concurrent_connections + self.config.max_concurrent_streams + 16
        )
        self._pre_read_executor = ThreadPoolExecutor(
            max_workers=pre_read_cap,
            thread_name_prefix="hub-agent-accept",
        )
        self._rpc_executor = ThreadPoolExecutor(
            max_workers=self.config.max_concurrent_connections,
            thread_name_prefix="hub-agent-rpc",
        )
        self._stream_executor = ThreadPoolExecutor(
            max_workers=self.config.max_concurrent_streams,
            thread_name_prefix="hub-agent-stream",
        )
        self._backup_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="hub-agent-backup",
        )
        try:
            while not self._stop_event.is_set():
                try:
                    conn, _addr = self._listen_sock.accept()
                except socket.timeout:
                    continue
                except OSError as exc:
                    if self._stop_event.is_set() or exc.errno == errno.EBADF:
                        break
                    logger.warning("Agent accept error (errno=%s).", exc.errno)
                    continue

                if not self._pre_read_semaphore.acquire(blocking=False):
                    logger.warning("Agent pre-read capacity reached; closing connection.")
                    conn.close()
                    continue

                try:
                    self._pre_read_executor.submit(self._accept_and_route, conn)
                except Exception:
                    logger.exception("Failed to submit accepted connection for initial frame read.")
                    try:
                        conn.close()
                    except OSError:
                        pass
                    self._pre_read_semaphore.release()
        finally:
            self.close()

    def _handle_connection_guarded(self, conn: socket.socket) -> None:
        """Backwards-compatible pre-read + route entry point for unit tests."""
        try:
            peer_uid = _get_peer_uid(conn)
            if peer_uid not in self.config.allowed_peer_uids:
                return
        except OSError:
            return
        finally:
            self._safe_close_conn(conn)
            self._rpc_semaphore.release()

    def _safe_close_conn(self, conn: socket.socket) -> None:
        try:
            conn.close()
        except OSError:
            pass

    def _send_pool_busy_and_close(
        self,
        conn: socket.socket,
        *,
        request_id: str,
        started: float,
        message: str,
    ) -> None:
        response = AgentResponse(
            request_id=request_id,
            ok=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            error=AgentErrorPayload(
                code=AgentErrorCode.LOCK_HELD,
                phase="preflight",
                retryable=True,
                message=message,
                details={"retry_after_s": 5},
            ),
        )
        self._try_write_response(conn, response)
        self._safe_close_conn(conn)

    def _accept_and_route(self, conn: socket.socket) -> None:
        """Verify peer UID and read initial frame (2.0s timeout) BEFORE acquiring any pool slot."""
        handed_off = False
        try:
            try:
                peer_uid = _get_peer_uid(conn)
            except OSError:
                logger.warning("Failed to read SO_PEERCRED; closing connection.")
                return

            if peer_uid not in self.config.allowed_peer_uids:
                logger.warning("Rejected unauthorized peer UID=%d on agent socket.", peer_uid)
                return

            # Strict 2.0s initial-frame read timeout before routing to RPC or stream pool.
            conn.settimeout(self.config.request_read_timeout_s)
            try:
                raw_payload = read_frame(conn, max_bytes=MAX_REQUEST_BYTES)
            except (ProtocolError, OSError):
                logger.warning(
                    "Rejected invalid, timed-out, or oversized IPC frame from UID=%d.",
                    peer_uid,
                )
                return

            started = time.monotonic()
            raw_req_id = raw_payload.get("request_id")
            fallback_req_id = raw_req_id if is_valid_request_id(raw_req_id) else "unknown"

            try:
                request = AgentRequest.model_validate(raw_payload)
            except ValidationError:
                response = AgentResponse(
                    request_id=fallback_req_id,
                    ok=False,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=AgentErrorPayload(
                        code=AgentErrorCode.INVALID_REQUEST,
                        phase="validation",
                        retryable=False,
                        message="Invalid agent request payload.",
                    ),
                )
                self._try_write_response(conn, response)
                return

            if request.op == AgentOp.STREAM_LOGS.value:
                handed_off = self._route_stream_request(conn, request, started)
            elif request.op in _BACKUP_EXCLUSIVE_OPS:
                handed_off = self._route_backup_request(conn, request, started)
            else:
                handed_off = self._route_rpc_request(conn, request, started)
        finally:
            if not handed_off:
                self._safe_close_conn(conn)
            self._pre_read_semaphore.release()

    def _is_backup_busy(self) -> bool:
        with self._backup_busy_lock:
            return self._backup_busy

    def _route_backup_request(
        self,
        conn: socket.socket,
        request: AgentRequest,
        started: float,
    ) -> bool:
        if self._backup_manager is None:
            response = AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=AgentErrorPayload(
                    code=AgentErrorCode.UNSUPPORTED_OPERATION,
                    phase="preflight",
                    retryable=False,
                    message=f"Operation is not supported: {request.op}",
                ),
            )
            self._try_write_response(conn, response)
            return False

        if self._backup_executor is None or not self._backup_semaphore.acquire(blocking=False):
            response = AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=AgentErrorPayload(
                    code=AgentErrorCode.LOCK_HELD,
                    phase="preflight",
                    retryable=True,
                    message="Another backup, hook, or restore operation is currently running.",
                    details={"retry_after_s": 10},
                ),
            )
            self._try_write_response(conn, response)
            self._safe_close_conn(conn)
            return True

        with self._backup_busy_lock:
            self._backup_busy = True
        try:
            self._backup_executor.submit(self._run_backup_guarded, conn, request, started)
            return True
        except Exception:
            logger.exception("Failed to submit backup request to executor.")
            with self._backup_busy_lock:
                self._backup_busy = False
            self._backup_semaphore.release()
            return False

    def _run_backup_guarded(
        self,
        conn: socket.socket,
        request: AgentRequest,
        started: float,
    ) -> None:
        try:
            response = self._dispatch(request, started)
            self._try_write_response(conn, response)
        finally:
            self._safe_close_conn(conn)
            with self._backup_busy_lock:
                self._backup_busy = False
            self._backup_semaphore.release()

    def _route_rpc_request(
        self,
        conn: socket.socket,
        request: AgentRequest,
        started: float,
    ) -> bool:
        if self._rpc_executor is None or not self._rpc_semaphore.acquire(blocking=False):
            self._send_pool_busy_and_close(
                conn,
                request_id=request.request_id,
                started=started,
                message="Agent RPC worker pool is temporarily full.",
            )
            return True
        try:
            self._rpc_executor.submit(self._run_rpc_guarded, conn, request, started)
            return True
        except Exception:
            logger.exception("Failed to submit RPC request to executor.")
            self._rpc_semaphore.release()
            return False

    def _run_rpc_guarded(
        self,
        conn: socket.socket,
        request: AgentRequest,
        started: float,
    ) -> None:
        try:
            response = self._dispatch(request, started)
            self._try_write_response(conn, response)
        finally:
            self._safe_close_conn(conn)
            self._rpc_semaphore.release()

    def _route_stream_request(
        self,
        conn: socket.socket,
        request: AgentRequest,
        started: float,
    ) -> bool:
        if self._log_collector is None:
            response = AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=AgentErrorPayload(
                    code=AgentErrorCode.UNSUPPORTED_OPERATION,
                    phase="preflight",
                    retryable=False,
                    message=f"Operation is not supported: {request.op}",
                ),
            )
            self._try_write_response(conn, response)
            return False

        try:
            params = StreamLogsParams.model_validate(request.params)
        except ValidationError:
            response = AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=AgentErrorPayload(
                    code=AgentErrorCode.INVALID_REQUEST,
                    phase="validation",
                    retryable=False,
                    message="Invalid parameters for stream_logs.",
                ),
            )
            self._try_write_response(conn, response)
            return False

        if self._stream_executor is None or not self._stream_semaphore.acquire(blocking=False):
            self._send_pool_busy_and_close(
                conn,
                request_id=request.request_id,
                started=started,
                message="Maximum concurrent log streams reached.",
            )
            return True

        with self._stream_counts_lock:
            cur_app_streams = self._active_streams_by_app.get(params.app_id, 0)
            if cur_app_streams >= self._effective_per_app_stream_cap:
                self._stream_semaphore.release()
                self._send_pool_busy_and_close(
                    conn,
                    request_id=request.request_id,
                    started=started,
                    message=f"Per-app log stream limit reached for '{params.app_id}'.",
                )
                return True
            self._active_streams_by_app[params.app_id] = cur_app_streams + 1

        try:
            self._stream_executor.submit(
                self._run_stream_guarded,
                conn,
                request,
                params,
                started,
            )
            return True
        except Exception:
            logger.exception("Failed to submit stream_logs request to executor.")
            with self._stream_counts_lock:
                remaining = self._active_streams_by_app.get(params.app_id, 1) - 1
                if remaining <= 0:
                    self._active_streams_by_app.pop(params.app_id, None)
                else:
                    self._active_streams_by_app[params.app_id] = remaining
            self._stream_semaphore.release()
            return False

    def _run_stream_guarded(
        self,
        conn: socket.socket,
        request: AgentRequest,
        params: StreamLogsParams,
        started: float,
    ) -> None:
        handshake_sent = [False]

        def _elapsed_ms() -> int:
            return int((time.monotonic() - started) * 1000)

        def _on_handshake(result_payload: dict[str, Any]) -> None:
            handshake_sent[0] = True
            self._try_write_response(
                conn,
                AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result_payload,
                ),
            )

        try:
            conn.settimeout(None)
            try:
                conn.setsockopt(
                    socket.SOL_SOCKET,
                    socket.SO_SNDTIMEO,
                    _SNDTIMEO_STRUCT.pack(_STREAM_SEND_TIMEOUT_S, 0),
                )
            except OSError:
                pass

            assert self._log_collector is not None
            self._log_collector.stream_logs(
                params,
                conn=conn,
                shutdown_event=self._stop_event,
                on_handshake=_on_handshake,
            )
        except (SopsUnavailableError, SopsOperationError) as exc:
            if not handshake_sent[0]:
                self._try_write_response(
                    conn,
                    AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.SOPS_UNAVAILABLE,
                            phase="secrets",
                            retryable=isinstance(exc, SopsUnavailableError),
                            message=str(exc),
                        ),
                    ),
                )
        except DockerUnavailableError:
            if not handshake_sent[0]:
                self._try_write_response(
                    conn,
                    AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.DOCKER_UNAVAILABLE,
                            phase="preflight",
                            retryable=True,
                            message="Docker daemon is unavailable.",
                        ),
                    ),
                )
        except Exception:
            logger.exception(
                "Unhandled stream_logs error (request_id=%s, app_id=%s).",
                request.request_id,
                params.app_id,
            )
            if not handshake_sent[0]:
                self._try_write_response(
                    conn,
                    AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="agent_error",
                            retryable=False,
                            message="An internal execution agent error occurred.",
                        ),
                    ),
                )
        finally:
            self._safe_close_conn(conn)
            with self._stream_counts_lock:
                remaining = self._active_streams_by_app.get(params.app_id, 1) - 1
                if remaining <= 0:
                    self._active_streams_by_app.pop(params.app_id, None)
                else:
                    self._active_streams_by_app[params.app_id] = remaining
            self._stream_semaphore.release()

    def _try_write_response(self, conn: socket.socket, response: AgentResponse) -> None:
        try:
            write_frame(conn, response, max_bytes=MAX_RESPONSE_BYTES)
        except (ProtocolError, OSError):
            logger.warning(
                "Failed to write IPC response (request_id=%s).",
                response.request_id,
            )

    def _dispatch(self, request: AgentRequest, started: float) -> AgentResponse:
        def _elapsed_ms() -> int:
            return int((time.monotonic() - started) * 1000)

        try:
            if request.op == AgentOp.PING.value:
                try:
                    PingParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for ping.",
                        ),
                    )
                result = self._inspector.ping()
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.INSPECT_STACK.value:
                try:
                    params = InspectStackParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for inspect_stack.",
                        ),
                    )
                result = self._inspector.inspect_stack(params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.DEPLOY_STACK.value and self._stack_manager is not None:
                try:
                    deploy_params = DeployStackParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for deploy_stack.",
                        ),
                    )
                result = self._stack_manager.deploy_stack(deploy_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.STOP_STACK.value and self._stack_manager is not None:
                try:
                    stop_params = StopStackParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for stop_stack.",
                        ),
                    )
                result = self._stack_manager.stop_stack(stop_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.PURGE_STACK.value and self._stack_manager is not None:
                try:
                    purge_params = PurgeStackParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for purge_stack.",
                        ),
                    )
                result = self._stack_manager.purge_stack(purge_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.SYNC_CADDY_ROUTE.value and self._caddy_manager is not None:
                try:
                    route_params = SyncCaddyRouteParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for sync_caddy_route.",
                        ),
                    )
                result = self._caddy_manager.sync_route(route_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.LIST_SECRET_KEYS.value and self._secret_provider is not None:
                try:
                    list_params = ListSecretKeysParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for list_secret_keys.",
                        ),
                    )
                result = self._secret_provider.list_keys(list_params.app_id)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.UPSERT_SECRETS.value and self._secret_provider is not None:
                try:
                    upsert_params = UpsertSecretsParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for upsert_secrets.",
                        ),
                    )
                try:
                    result = self._secret_provider.upsert_secrets(
                        upsert_params.app_id,
                        upsert_params.secrets,
                    )
                except ValueError as exc:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.VALIDATION_ERROR,
                            phase="secrets",
                            retryable=False,
                            message=str(exc),
                        ),
                    )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.DELETE_SECRET.value and self._secret_provider is not None:
                try:
                    del_params = DeleteSecretParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for delete_secret.",
                        ),
                    )
                result = self._secret_provider.delete_secret(
                    del_params.app_id,
                    del_params.key_name,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.READ_LOGS.value and self._log_collector is not None:
                try:
                    logs_params = ReadLogsParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for read_logs.",
                        ),
                    )
                result = self._log_collector.read_logs(logs_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.GET_TELEMETRY.value and self._telemetry_collector is not None:
                try:
                    tel_params = GetTelemetryParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for get_telemetry.",
                        ),
                    )
                result = self._telemetry_collector.get_telemetry(tel_params)
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.GET_BACKUP_REPO_STATUS.value and self._backup_manager is not None:
                try:
                    GetBackupRepoStatusParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for get_backup_repo_status.",
                        ),
                    )
                result = self._backup_manager.get_repo_status(repo_busy=self._is_backup_busy())
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.INIT_BACKUP_REPO.value and self._backup_manager is not None:
                try:
                    init_params = InitBackupRepoParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for init_backup_repo.",
                        ),
                    )
                result = self._backup_manager.init_repo(
                    confirm_init=init_params.confirm_init,
                    repo_backend=init_params.repo_backend,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.RUN_PRE_BACKUP_HOOK.value and self._backup_manager is not None:
                try:
                    hook_params = RunPreBackupHookParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for run_pre_backup_hook.",
                        ),
                    )
                result = self._backup_manager.run_pre_backup_hook(
                    app_id=hook_params.app_id,
                    service=hook_params.service,
                    executable=hook_params.executable,
                    args=hook_params.args,
                    timeout_s=hook_params.timeout_s,
                    working_dir=hook_params.working_dir,
                    backup_volume_mount_paths=hook_params.backup_volume_mount_paths,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.RUN_BACKUP.value and self._backup_manager is not None:
                try:
                    bkp_params = RunBackupParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for run_backup.",
                        ),
                    )
                result = self._backup_manager.run_backup(
                    backup_id=bkp_params.backup_id,
                    layer=bkp_params.layer,
                    app_id=bkp_params.app_id,
                    staging_subdir=bkp_params.staging_subdir,
                    volumes=bkp_params.volumes,
                    tags=bkp_params.tags,
                    consistency_mode=bkp_params.consistency_mode,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.PRUNE_BACKUPS.value and self._backup_manager is not None:
                try:
                    prune_params = PruneBackupsParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for prune_backups.",
                        ),
                    )
                result = self._backup_manager.prune_backups(
                    keep_last=prune_params.keep_last,
                    keep_daily=prune_params.keep_daily,
                    keep_weekly=prune_params.keep_weekly,
                    keep_monthly=prune_params.keep_monthly,
                    dry_run=prune_params.dry_run,
                    confirm_prune=prune_params.confirm_prune,
                    tags=prune_params.tags,
                    repo_backend=prune_params.repo_backend,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.CHECK_BACKUP_REPO.value and self._backup_manager is not None:
                try:
                    chk_params = CheckBackupRepoParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for check_backup_repo.",
                        ),
                    )
                result = self._backup_manager.check_repo(
                    read_data_subset=chk_params.read_data_subset,
                    repo_backend=chk_params.repo_backend,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.SYNC_BACKUP_OFFSITE.value and self._backup_manager is not None:
                try:
                    sync_params = SyncBackupOffsiteParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for sync_backup_offsite.",
                        ),
                    )
                result = self._backup_manager.sync_backup_offsite(
                    snapshot_ids=sync_params.snapshot_ids,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            if request.op == AgentOp.RESTORE_BACKUP.value and self._backup_manager is not None:
                try:
                    res_params = RestoreBackupParams.model_validate(request.params)
                except ValidationError:
                    return AgentResponse(
                        request_id=request.request_id,
                        ok=False,
                        duration_ms=_elapsed_ms(),
                        error=AgentErrorPayload(
                            code=AgentErrorCode.INVALID_REQUEST,
                            phase="validation",
                            retryable=False,
                            message="Invalid parameters for restore_backup.",
                        ),
                    )
                result = self._backup_manager.restore_backup(
                    restore_job_id=res_params.restore_job_id,
                    snapshot_id=res_params.snapshot_id,
                    target_layer=res_params.target_layer,
                    mode=res_params.mode,
                    app_id=res_params.app_id,
                    target_volumes=res_params.target_volumes,
                    repo_backend=res_params.repo_backend,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    ok=True,
                    duration_ms=_elapsed_ms(),
                    result=result,
                )

            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.UNSUPPORTED_OPERATION,
                    phase="preflight",
                    retryable=False,
                    message=f"Operation is not supported: {request.op}",
                ),
            )
        except BackupError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=exc.code,
                    phase=exc.phase,
                    retryable=exc.retryable,
                    message=str(exc),
                    details=exc.details,
                ),
            )
        except CaddyUnreachableError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.CADDY_UNREACHABLE,
                    phase="caddy",
                    retryable=True,
                    message=str(exc),
                ),
            )
        except CaddyValidateError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.CADDY_VALIDATE_FAILED,
                    phase="caddy",
                    retryable=False,
                    message=str(exc),
                ),
            )
        except CaddyReloadError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.CADDY_RELOAD_FAILED,
                    phase="caddy",
                    retryable=True,
                    message=str(exc),
                ),
            )
        except (SopsUnavailableError, SopsOperationError) as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.SOPS_UNAVAILABLE,
                    phase="secrets",
                    retryable=isinstance(exc, SopsUnavailableError),
                    message=str(exc),
                ),
            )
        except MissingRequiredSecretsError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.MISSING_REQUIRED_SECRETS,
                    phase="secrets",
                    retryable=False,
                    message=str(exc),
                    details={"missing_keys": list(exc.missing_keys)},
                ),
            )
        except GitSourceError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.GIT_FAILED,
                    phase="source",
                    retryable=False,
                    message=str(exc),
                ),
            )
        except ComposePolicyError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=exc.code,
                    phase=exc.phase,
                    retryable=False,
                    message=str(exc),
                ),
            )
        except StackLockError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.LOCK_HELD,
                    phase="preflight",
                    retryable=True,
                    message=str(exc),
                ),
            )
        except ComposeExecutionError as exc:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=exc.code,
                    phase=exc.phase,
                    retryable=exc.retryable,
                    message=str(exc),
                    details=exc.details,
                ),
            )
        except DockerUnavailableError:
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.DOCKER_UNAVAILABLE,
                    phase="preflight",
                    retryable=True,
                    message="Docker daemon is unavailable.",
                ),
            )
        except Exception:
            logger.exception(
                "Unhandled agent error (op=%s, request_id=%s).",
                request.op,
                request.request_id,
            )
            return AgentResponse(
                request_id=request.request_id,
                ok=False,
                duration_ms=_elapsed_ms(),
                error=AgentErrorPayload(
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="agent_error",
                    retryable=False,
                    message="An internal execution agent error occurred.",
                ),
            )


def install_signal_handlers(server: AgentServer) -> None:
    """Attach SIGTERM and SIGINT handlers for graceful shutdown."""

    def _handle_signal(_signum: int, _frame: object) -> None:
        server.request_stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
