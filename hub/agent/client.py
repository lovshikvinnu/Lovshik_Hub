"""Control-plane Unix socket IPC client for the restricted execution agent.

Plane-separation rule: this module must NEVER import ``docker``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
from pathlib import Path
import socket
import stat
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hub.api.errors import HubAPIError

from hub.agent.protocol import (
    FRAME_HEADER_STRUCT,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    MAX_STREAM_FRAME_BYTES,
    AgentCorrelation,
    AgentErrorCode,
    AgentOp,
    AgentRequest,
    AgentResponse,
    AgentStreamFrame,
    CheckBackupRepoParams,
    DeleteSecretParams,
    DeployStackParams,
    GetBackupRepoStatusParams,
    GetTelemetryParams,
    InitBackupRepoParams,
    InspectStackParams,
    ListSecretKeysParams,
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
    encode_frame,
    parse_strict_json_object,
    read_frame,
    write_frame,
)
from hub.config.settings import Settings


class AgentClientError(RuntimeError):
    """Structured error raised when an agent RPC returns ``ok=False``."""

    def __init__(
        self,
        *,
        code: AgentErrorCode,
        detail: str,
        phase: str | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.phase = phase
        self.retryable = retryable
        self.details = {} if details is None else dict(details)


class AgentUnavailableError(AgentClientError):
    """Raised when the execution agent socket/transport or backend is unavailable."""


def _validate_socket_path_before_connect(socket_path: Path) -> None:
    parent = socket_path.parent
    try:
        parent_st = os.lstat(parent)
    except OSError as exc:
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=True,
            detail="Execution agent socket directory is unavailable.",
        ) from exc

    if not stat.S_ISDIR(parent_st.st_mode):
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=False,
            detail="Execution agent socket directory failed safety validation.",
        )
    if (stat.S_IMODE(parent_st.st_mode) & 0o027) != 0:
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=False,
            detail="Execution agent socket directory has unsafe permissions.",
        )

    try:
        sock_st = os.lstat(socket_path)
    except OSError as exc:
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=True,
            detail="Execution agent socket is unavailable.",
        ) from exc

    if not stat.S_ISSOCK(sock_st.st_mode):
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=False,
            detail="Execution agent socket path is not a Unix domain socket.",
        )
    if (stat.S_IMODE(sock_st.st_mode) & 0o007) != 0:
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=False,
            detail="Execution agent socket has unsafe world-accessible permissions.",
        )


def map_agent_error_to_hub_api_error(exc: AgentClientError) -> HubAPIError:
    """Translate an ``AgentClientError`` into a control-plane RFC 9457 ``HubAPIError``."""
    from hub.api.errors import ErrorCode, HubAPIError

    if isinstance(exc, AgentUnavailableError) or exc.code in (
        AgentErrorCode.DOCKER_UNAVAILABLE,
        AgentErrorCode.CADDY_UNREACHABLE,
        AgentErrorCode.SOPS_UNAVAILABLE,
    ):
        return HubAPIError(ErrorCode.AGENT_UNAVAILABLE, exc.detail)

    if exc.code is AgentErrorCode.LOCK_HELD:
        return HubAPIError(ErrorCode.STATE_OR_LOCK_CONFLICT, exc.detail)

    if exc.code in (
        AgentErrorCode.SECURITY_VIOLATION,
        AgentErrorCode.COMPOSE_POLICY_VIOLATION,
        AgentErrorCode.BIND_MOUNT_ESCAPE,
    ):
        return HubAPIError(ErrorCode.COMPOSE_SECURITY_VIOLATION, exc.detail)

    if exc.code in (
        AgentErrorCode.VALIDATION_ERROR,
        AgentErrorCode.MISSING_REQUIRED_SECRETS,
    ):
        return HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, exc.detail)

    if exc.code is AgentErrorCode.ROUTE_CONFLICT:
        return HubAPIError(ErrorCode.DUPLICATE_APP_ID, exc.detail)

    return HubAPIError(ErrorCode.INTERNAL_ERROR, "Execution agent request failed.")


class AgentClient:
    """Synchronous framed JSON-RPC client speaking to the local execution agent."""

    def __init__(
        self,
        socket_path: Path,
        *,
        connect_timeout_s: float = 2.0,
    ) -> None:
        self._socket_path = Path(socket_path)
        self._connect_timeout_s = connect_timeout_s

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentClient:
        """Construct an ``AgentClient`` from validated Hub ``Settings``."""
        return cls(
            socket_path=settings.agent_socket_path,
            connect_timeout_s=settings.agent_connect_timeout_s,
        )

    def call(self, request: AgentRequest) -> dict[str, Any]:
        """Send one ``AgentRequest`` over a fresh ``AF_UNIX`` connection and return ``result``."""
        _validate_socket_path_before_connect(self._socket_path)

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self._connect_timeout_s)
            try:
                sock.connect(str(self._socket_path))
            except OSError as exc:
                raise AgentUnavailableError(
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="preflight",
                    retryable=True,
                    detail="Unable to connect to execution agent.",
                ) from exc

            io_timeout = min(request.timeout_seconds + 2.0, 7210.0)
            sock.settimeout(io_timeout)
            try:
                write_frame(sock, request, max_bytes=MAX_REQUEST_BYTES)
                raw_resp = read_frame(sock, max_bytes=MAX_RESPONSE_BYTES)
            except (ProtocolError, OSError) as exc:
                raise AgentUnavailableError(
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="agent_error",
                    retryable=True,
                    detail="Execution agent IPC transport failed.",
                ) from exc
        finally:
            sock.close()

        try:
            response = AgentResponse.model_validate(raw_resp)
        except Exception as exc:
            raise AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="agent_error",
                retryable=True,
                detail="Execution agent returned an invalid response envelope.",
            ) from exc

        if response.request_id != request.request_id:
            raise AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="agent_error",
                retryable=True,
                detail="Execution agent response request_id mismatch.",
            )

        if not response.ok:
            assert response.error is not None
            err = response.error
            err_cls = (
                AgentUnavailableError
                if err.code
                in (
                    AgentErrorCode.DOCKER_UNAVAILABLE,
                    AgentErrorCode.CADDY_UNREACHABLE,
                    AgentErrorCode.SOPS_UNAVAILABLE,
                )
                else AgentClientError
            )
            raise err_cls(
                code=err.code,
                detail=err.message,
                phase=err.phase,
                retryable=err.retryable,
                details=err.details,
            )

        return {} if response.result is None else response.result

    def ping(
        self,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> dict[str, Any]:
        """Probe execution agent, Docker daemon, Compose v2, and ``hub-caddy``."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.PING.value,
            timeout_seconds=timeout_seconds,
            params={},
        )
        return self.call(req)

    def inspect_stack(
        self,
        params: InspectStackParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        """Query read-only managed container status scoped by ``params``."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(
                actor_id=actor_id,
                app_id=params.app_id,
            ),
            op=AgentOp.INSPECT_STACK.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def deploy_stack(
        self,
        params: DeployStackParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 600.0,
    ) -> dict[str, Any]:
        """Execute deploy, start, restart, or rollback for a managed application."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(
                actor_id=actor_id,
                app_id=params.app_id,
                deployment_id=params.deployment_id,
            ),
            op=AgentOp.DEPLOY_STACK.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def stop_stack(
        self,
        params: StopStackParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 60.0,
    ) -> dict[str, Any]:
        """Non-destructively stop a managed application without removing volumes."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(
                actor_id=actor_id,
                app_id=params.app_id,
            ),
            op=AgentOp.STOP_STACK.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def purge_stack(
        self,
        params: PurgeStackParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 120.0,
    ) -> dict[str, Any]:
        """Destructively purge labeled resources for a managed application."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(
                actor_id=actor_id,
                app_id=params.app_id,
            ),
            op=AgentOp.PURGE_STACK.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def sync_caddy_route(
        self,
        params: SyncCaddyRouteParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        """Atomically stage, validate, swap, and reload a managed Caddy route snippet."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(
                actor_id=actor_id,
                app_id=params.app_id,
                deployment_id=params.deployment_id,
            ),
            op=AgentOp.SYNC_CADDY_ROUTE.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def list_secret_keys(
        self,
        app_id: str,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> dict[str, Any]:
        """Return encrypted secret key metadata without decrypting secret values."""
        params = ListSecretKeysParams(app_id=app_id)
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.LIST_SECRET_KEYS.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def upsert_secrets(
        self,
        params: UpsertSecretsParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 20.0,
    ) -> dict[str, Any]:
        """Write-only bulk merge-upsert of encrypted app secrets via the execution agent."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.UPSERT_SECRETS.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def delete_secret(
        self,
        params: DeleteSecretParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 20.0,
    ) -> dict[str, Any]:
        """Idempotently delete a single encrypted secret key via the execution agent."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.DELETE_SECRET.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def read_logs(
        self,
        params: ReadLogsParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """Read bounded historical container logs for a managed application."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.READ_LOGS.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def get_telemetry(
        self,
        params: GetTelemetryParams | None = None,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        """Fetch cached Linux host, Docker, Caddy, and container telemetry."""
        payload = GetTelemetryParams() if params is None else params
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=payload.app_id),
            op=AgentOp.GET_TELEMETRY.value,
            timeout_seconds=timeout_seconds,
            params=payload.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    async def open_log_stream(
        self,
        params: StreamLogsParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        connect_timeout_s: float | None = None,
        handshake_timeout_s: float = 5.0,
    ) -> AsyncLogStream:
        """Open a live async Unix-socket log stream against the execution agent."""
        return await open_log_stream(
            self._socket_path,
            params,
            request_id=request_id,
            actor_id=actor_id,
            connect_timeout_s=(
                self._connect_timeout_s if connect_timeout_s is None else connect_timeout_s
            ),
            handshake_timeout_s=handshake_timeout_s,
        )

    def get_backup_repo_status(
        self,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        """Probe restic availability, password custody, repo init status, and free space."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.GET_BACKUP_REPO_STATUS.value,
            timeout_seconds=timeout_seconds,
            params=GetBackupRepoStatusParams().model_dump(mode="json"),
        )
        return self.call(req)

    def init_backup_repo(
        self,
        params: InitBackupRepoParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 60.0,
    ) -> dict[str, Any]:
        """Initialize the configured local Restic repository idempotently."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.INIT_BACKUP_REPO.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def run_pre_backup_hook(
        self,
        params: RunPreBackupHookParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 180.0,
    ) -> dict[str, Any]:
        """Execute a validated Tier-1 pre-backup hook inside the target container."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.RUN_PRE_BACKUP_HOOK.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def run_backup(
        self,
        params: RunBackupParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 1800.0,
    ) -> dict[str, Any]:
        """Run a Layer 1 or Layer 2 backup into the configured local Restic repository."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.RUN_BACKUP.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def prune_backups(
        self,
        params: PruneBackupsParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 600.0,
    ) -> dict[str, Any]:
        """Run Restic forget/prune retention policy."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.PRUNE_BACKUPS.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def check_backup_repo(
        self,
        params: CheckBackupRepoParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 600.0,
    ) -> dict[str, Any]:
        """Run Restic repository integrity check."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.CHECK_BACKUP_REPO.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json"),
        )
        return self.call(req)

    def restore_backup(
        self,
        params: RestoreBackupParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 1800.0,
    ) -> dict[str, Any]:
        """Run a Layer 1/2 restore in drill, stage, or live mode."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
            op=AgentOp.RESTORE_BACKUP.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)

    def sync_backup_offsite(
        self,
        params: SyncBackupOffsiteParams,
        *,
        request_id: str,
        actor_id: str | None = None,
        timeout_seconds: float = 1800.0,
    ) -> dict[str, Any]:
        """Replicate succeeded local Restic snapshots to the configured S3 repository."""
        req = AgentRequest(
            request_id=request_id,
            correlation=AgentCorrelation(actor_id=actor_id),
            op=AgentOp.SYNC_BACKUP_OFFSITE.value,
            timeout_seconds=timeout_seconds,
            params=params.model_dump(mode="json", exclude_none=True),
        )
        return self.call(req)


AgentRemoteError = AgentClientError
AgentTimeoutError = TimeoutError


async def _async_read_raw_frame(
    reader: asyncio.StreamReader,
    *,
    max_bytes: int,
) -> dict[str, Any]:
    try:
        header = await reader.readexactly(FRAME_HEADER_STRUCT.size)
        (length,) = FRAME_HEADER_STRUCT.unpack(header)
        if length == 0 or length > max_bytes:
            raise ProtocolError(
                f"Invalid IPC frame length {length}; expected 1..{max_bytes} bytes."
            )
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise ProtocolError("Unexpected EOF while reading IPC frame.") from exc
    return parse_strict_json_object(body)


class AsyncLogStream:
    """Async iterator/context manager over a framed ``stream_logs`` Unix-socket session."""

    def __init__(
        self,
        *,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        handshake: dict[str, Any],
    ) -> None:
        self._reader = reader
        self._writer = writer
        self.handshake = handshake
        self._closed = False

    async def __aenter__(self) -> AsyncLogStream:
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        await self.aclose()

    async def iter_frames(self) -> AsyncIterator[AgentStreamFrame]:
        """Yield validated ``AgentStreamFrame`` items until ``end`` or socket close."""
        try:
            while not self._closed:
                raw = await _async_read_raw_frame(
                    self._reader,
                    max_bytes=MAX_STREAM_FRAME_BYTES,
                )
                try:
                    frame = AgentStreamFrame.model_validate(raw)
                except Exception as exc:
                    raise ProtocolError("Invalid stream frame payload.") from exc
                yield frame
                if frame.type == "end":
                    break
        except asyncio.CancelledError:
            raise
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        """Idempotently close the underlying Unix-socket stream writer."""
        if self._closed:
            return
        self._closed = True
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:
            pass


async def open_log_stream(
    socket_path: Path,
    params: StreamLogsParams,
    *,
    request_id: str,
    actor_id: str | None = None,
    connect_timeout_s: float = 2.0,
    handshake_timeout_s: float = 5.0,
) -> AsyncLogStream:
    """Validate socket path, connect asynchronously, complete handshake, and return stream."""
    path_obj = Path(socket_path)
    _validate_socket_path_before_connect(path_obj)

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(path_obj)),
            timeout=connect_timeout_s,
        )
    except (OSError, TimeoutError) as exc:
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="preflight",
            retryable=True,
            detail="Unable to connect to execution agent.",
        ) from exc

    req = AgentRequest(
        request_id=request_id,
        correlation=AgentCorrelation(actor_id=actor_id, app_id=params.app_id),
        op=AgentOp.STREAM_LOGS.value,
        timeout_seconds=max(10.0, handshake_timeout_s),
        params=params.model_dump(mode="json", exclude_none=True),
    )
    try:
        encoded = encode_frame(req, max_bytes=MAX_REQUEST_BYTES)
        writer.write(encoded)
        await asyncio.wait_for(writer.drain(), timeout=handshake_timeout_s)
        raw_resp = await asyncio.wait_for(
            _async_read_raw_frame(reader, max_bytes=MAX_RESPONSE_BYTES),
            timeout=handshake_timeout_s,
        )
    except (ProtocolError, OSError, TimeoutError) as exc:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="agent_error",
            retryable=True,
            detail="Execution agent stream handshake failed.",
        ) from exc

    try:
        response = AgentResponse.model_validate(raw_resp)
    except Exception as exc:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="agent_error",
            retryable=True,
            detail="Execution agent returned an invalid handshake envelope.",
        ) from exc

    if response.request_id != request_id:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        raise AgentUnavailableError(
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="agent_error",
            retryable=True,
            detail="Execution agent handshake request_id mismatch.",
        )

    if not response.ok:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        assert response.error is not None
        err = response.error
        err_cls = (
            AgentUnavailableError
            if err.code
            in (
                AgentErrorCode.DOCKER_UNAVAILABLE,
                AgentErrorCode.CADDY_UNREACHABLE,
                AgentErrorCode.SOPS_UNAVAILABLE,
            )
            else AgentRemoteError
        )
        raise err_cls(
            code=err.code,
            detail=err.message,
            phase=err.phase,
            retryable=err.retryable,
            details=err.details,
        )

    return AsyncLogStream(
        reader=reader,
        writer=writer,
        handshake={} if response.result is None else response.result,
    )
