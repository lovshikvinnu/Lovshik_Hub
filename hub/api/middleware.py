"""Request-ID correlation middleware for Lovshik Hub."""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_request_id_ctx: ContextVar[str | None] = ContextVar("lovshik_request_id", default=None)


def generate_request_id() -> str:
    """Generate a UUID-based correlation request ID."""
    return f"req_{uuid.uuid4().hex}"


def resolve_request_id(raw_value: str | None) -> str:
    """Return a validated incoming request ID or generate a fresh UUID-based ID."""
    if raw_value is not None:
        candidate = raw_value.strip()
        if REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
    return generate_request_id()


def get_request_id(request: Request | None = None) -> str | None:
    """Retrieve the active request ID from request state or context."""
    if request is not None:
        state_id = getattr(request.state, "request_id", None)
        if isinstance(state_id, str):
            return state_id
    return _request_id_ctx.get()


class RequestIDMiddleware:
    """Pure ASGI middleware assigning and propagating X-Request-ID.

    Note: Lovshik Hub never trusts proxy forwarding headers such as
    ``X-Forwarded-For`` or ``X-Real-IP``. Peer addresses come strictly from the
    ASGI connection via ``hub.api.dependencies.get_client_ip``, which returns
    ``None`` cleanly over Unix domain sockets (when ``request.client`` is
    ``None``, empty, or a socket path).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        incoming_values = [
            header_value.decode("latin-1")
            for header_name, header_value in scope.get("headers", ())
            if header_name.lower() == b"x-request-id"
        ]
        request_id = resolve_request_id(incoming_values[0]) if len(incoming_values) == 1 else generate_request_id()
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id

        token = _request_id_ctx.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] in (
                "http.response.start",
                "websocket.accept",
                "websocket.http.response.start",
            ):
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _request_id_ctx.reset(token)
