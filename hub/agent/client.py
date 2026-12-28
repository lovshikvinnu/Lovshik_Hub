"""Control-plane Unix socket IPC client for the restricted execution agent.

Plane-separation rule: this module must NEVER import ``docker``.
"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import stat
from typing import Any

from hub.agent.protocol import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    AgentCorrelation,
    AgentErrorCode,
    AgentOp,
    AgentRequest,
    AgentResponse,
    DeleteSecretParams,
    DeployStackParams,
    GetTelemetryParams,
    InspectStackParams,
    ListSecretKeysParams,
    ProtocolError,
    PurgeStackParams,
    ReadLogsParams,
    StopStackParams,
    SyncCaddyRouteParams,
    UpsertSecretsParams,
    read_frame,
    write_frame,
)
from hub.api.errors import ErrorCode, HubAPIError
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

            io_timeout = min(request.timeout_seconds + 2.0, 610.0)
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
