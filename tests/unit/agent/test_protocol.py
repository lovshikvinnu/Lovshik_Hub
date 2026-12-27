"""Unit tests for framed JSON-RPC IPC protocol and strict decoding."""

from __future__ import annotations

import json
import math
import socket
import struct

import pytest
from pydantic import ValidationError

from hub.agent.protocol import (
    FRAME_HEADER_STRUCT,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    AgentErrorCode,
    AgentErrorPayload,
    AgentOp,
    AgentRequest,
    AgentResponse,
    DeployStackParams,
    EffectiveConfig,
    InspectStackParams,
    ProtocolError,
    RollbackTarget,
    SourceSpec,
    encode_frame,
    parse_strict_json_object,
    read_frame,
    write_frame,
)
from hub.audit.sanitizer import REDACTED_VALUE


def _socket_pair_send_and_read(raw_bytes: bytes, *, max_bytes: int) -> dict[str, object]:
    left, right = socket.socketpair()
    try:
        left.sendall(raw_bytes)
        left.shutdown(socket.SHUT_WR)
        return read_frame(right, max_bytes=max_bytes)
    finally:
        left.close()
        right.close()


def test_frame_roundtrip_and_short_recv_handling() -> None:
    req = AgentRequest(
        request_id="req-ipc-1",
        op=AgentOp.PING.value,
        params={},
    )
    left, right = socket.socketpair()
    try:
        write_frame(left, req, max_bytes=MAX_REQUEST_BYTES)
        decoded = read_frame(right, max_bytes=MAX_REQUEST_BYTES)
        assert decoded["request_id"] == "req-ipc-1"
        assert decoded["op"] == "ping"
    finally:
        left.close()
        right.close()

    # Verify short recv loop handles 1-byte chunks cleanly.
    encoded = encode_frame(req, max_bytes=MAX_REQUEST_BYTES)

    class _ChunkedSock:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._pos = 0

        def recv(self, n: int) -> bytes:
            if self._pos >= len(self._data):
                return b""
            take = min(n, 3)
            chunk = self._data[self._pos : self._pos + take]
            self._pos += take
            return chunk

    decoded_chunked = read_frame(_ChunkedSock(encoded), max_bytes=MAX_REQUEST_BYTES)  # type: ignore[arg-type]
    assert decoded_chunked["request_id"] == "req-ipc-1"


def test_frame_rejects_zero_oversized_and_truncated_before_reading_payload() -> None:
    # Zero length rejected immediately.
    with pytest.raises(ProtocolError, match="length 0"):
        _socket_pair_send_and_read(FRAME_HEADER_STRUCT.pack(0), max_bytes=MAX_REQUEST_BYTES)

    # Request > MAX_REQUEST_BYTES rejected BEFORE attempting payload recv.
    class _GuardSock:
        def __init__(self, claimed_len: int) -> None:
            self._header = FRAME_HEADER_STRUCT.pack(claimed_len)
            self._sent_header = False

        def recv(self, n: int) -> bytes:
            if not self._sent_header:
                assert n == 4
                self._sent_header = True
                return self._header
            raise AssertionError("Payload buffer must NEVER be read for oversized frame!")

    with pytest.raises(ProtocolError, match="Invalid IPC frame length"):
        read_frame(_GuardSock(MAX_REQUEST_BYTES + 1), max_bytes=MAX_REQUEST_BYTES)  # type: ignore[arg-type]

    with pytest.raises(ProtocolError, match="Invalid IPC frame length"):
        read_frame(_GuardSock(MAX_RESPONSE_BYTES + 1), max_bytes=MAX_RESPONSE_BYTES)  # type: ignore[arg-type]

    # encode_frame also enforces max_bytes.
    big = {"data": "x" * (MAX_REQUEST_BYTES + 10)}
    with pytest.raises(ProtocolError, match="outside permitted range"):
        encode_frame(big, max_bytes=MAX_REQUEST_BYTES)

    # Truncated EOF in header or payload raises ProtocolError.
    with pytest.raises(ProtocolError, match="EOF"):
        _socket_pair_send_and_read(b"\x00\x00", max_bytes=MAX_REQUEST_BYTES)

    with pytest.raises(ProtocolError, match="EOF"):
        _socket_pair_send_and_read(struct.pack("!I", 20) + b'{"a":1}', max_bytes=MAX_REQUEST_BYTES)


@pytest.mark.parametrize(
    "bad_bytes",
    [
        b'{"a":1,"a":2}',
        b'{"x": NaN}',
        b'{"x": Infinity}',
        b'{"x": -Infinity}',
        b"\xff\xfe",
        b'{"a":"bad\x00val"}',
        b'{"a":"bad\\u0000val"}',
        b'{"bad\\u0000key":1}',
        b'["not", "an", "object"]',
        b'"plain string"',
        b"42",
    ],
)
def test_strict_json_object_rejects_malformed_inputs(bad_bytes: bytes) -> None:
    with pytest.raises(ProtocolError):
        parse_strict_json_object(bad_bytes)


def test_protocol_models_validation_and_error_redaction() -> None:
    # extra="forbid"
    with pytest.raises(ValidationError):
        AgentRequest(request_id="r1", op="ping", unexpected="nope")  # type: ignore[call-arg]

    # bool/NaN/inf timeout rejected
    for bad_timeout in (True, False, math.nan, math.inf, 0.0, 601.0):
        with pytest.raises(ValidationError):
            AgentRequest(request_id="r1", op="ping", timeout_seconds=bad_timeout)  # type: ignore[arg-type]

    # InspectStackParams mutual exclusion & app_id regex
    assert InspectStackParams(all_managed=True).all_managed is True
    assert InspectStackParams(app_id="akira").app_id == "akira"

    with pytest.raises(ValidationError):
        InspectStackParams(all_managed=True, app_id="akira")
    with pytest.raises(ValidationError):
        InspectStackParams(all_managed=True, app_row_id="row-1")
    with pytest.raises(ValidationError):
        InspectStackParams(all_managed=False)
    for bad_app_id in ("A", "UPPER", "bad_underscore", "-leading", "trailing-", "a"):
        with pytest.raises(ValidationError):
            InspectStackParams(app_id=bad_app_id)

    # AgentResponse ok/error envelope invariants
    err = AgentErrorPayload(
        code=AgentErrorCode.INTERNAL_ERROR,
        message="Traceback (most recent call last): secret /root/key",
        details={
            "password": "super-secret-password",
            "token": "ghp_0123456789abcdef0123456789",
            "safe": "ok",
        },
    )
    assert "Traceback" not in err.message
    assert err.details["password"] == REDACTED_VALUE
    assert err.details["token"] == REDACTED_VALUE
    assert err.details["safe"] == "ok"

    # ok=True with error rejected; ok=False without error or with result rejected.
    with pytest.raises(ValidationError):
        AgentResponse(request_id="r1", ok=True, duration_ms=1, error=err)
    with pytest.raises(ValidationError):
        AgentResponse(request_id="r1", ok=False, duration_ms=1)
    with pytest.raises(ValidationError):
        AgentResponse(request_id="r1", ok=False, duration_ms=1, result={"a": 1}, error=err)
    with pytest.raises(ValidationError):
        AgentResponse(request_id="r1", ok=True, duration_ms=True)  # type: ignore[arg-type]

    # Valid JSON dump round-trip
    resp = AgentResponse(request_id="r1", ok=False, duration_ms=5, error=err)
    assert json.loads(resp.model_dump_json())["error"]["details"]["password"] == REDACTED_VALUE


def test_deeply_nested_json_raises_protocol_error_not_recursion_error() -> None:
    nested = ('{"a":' * 1500) + "1" + ("}" * 1500)
    with pytest.raises(ProtocolError, match="nesting depth"):
        parse_strict_json_object(nested.encode("utf-8"))


@pytest.mark.parametrize(
    "sensitive_msg",
    [
        "Authorization failed: Bearer supersecrettoken12345",
        "DB error at postgres://admin:secretpass@localhost:5432/hub",
        "Hash mismatch: $argon2id$v=19$m=65536,t=3,p=4$abcdef",
    ],
)
def test_error_message_redacts_full_sensitive_value_patterns(sensitive_msg: str) -> None:
    payload = AgentErrorPayload(code=AgentErrorCode.INTERNAL_ERROR, message=sensitive_msg)
    assert payload.message == "Operation failed; sensitive detail redacted."
    assert sensitive_msg not in payload.message


def test_deploy_stack_params_validators_intact() -> None:
    base_kwargs: dict[str, object] = {
        "action": "deploy",
        "app_row_id": "row-1",
        "app_id": "akira",
        "deployment_id": "dep-1",
        "source": SourceSpec(
            type="git",
            source_url="https://github.com/example/akira.git",
            source_ref="main",
        ),
        "manifest_yaml": 'schema_version: "1.0"\n',
        "compose_yaml": "services: {}\n",
        "effective_config": EffectiveConfig(
            memory_mb=512.0,
            cpus=1.0,
            internal_port=8000,
            entrypoint_service="web",
        ),
    }
    rb_target = RollbackTarget(source_revision="a" * 40, image_tags={"web": "lovshik-hub/akira/web:111111111111"})

    # Valid baseline deploy
    assert DeployStackParams(**base_kwargs).action == "deploy"  # type: ignore[arg-type]

    # rollback_target pairing
    with pytest.raises(ValidationError):
        DeployStackParams(**{**base_kwargs, "action": "rollback", "rollback_target": None})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        DeployStackParams(**{**base_kwargs, "action": "deploy", "rollback_target": rb_target})  # type: ignore[arg-type]
    assert DeployStackParams(**{**base_kwargs, "action": "rollback", "rollback_target": rb_target}).action == "rollback"  # type: ignore[arg-type]

    # pinned_image_tags allowed ONLY on start/restart
    tags = {"web": "lovshik-hub/akira/web:111111111111"}
    with pytest.raises(ValidationError):
        DeployStackParams(**{**base_kwargs, "action": "deploy", "pinned_image_tags": tags})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        DeployStackParams(**{**base_kwargs, "action": "rollback", "rollback_target": rb_target, "pinned_image_tags": tags})  # type: ignore[arg-type]
    assert DeployStackParams(**{**base_kwargs, "action": "start", "pinned_image_tags": tags}).pinned_image_tags == tags  # type: ignore[arg-type]
    assert DeployStackParams(**{**base_kwargs, "action": "restart", "pinned_image_tags": tags}).pinned_image_tags == tags  # type: ignore[arg-type]

    # manifest_yaml / compose_yaml empty, NUL, oversized rejected
    for field in ("manifest_yaml", "compose_yaml"):
        for bad_yaml in ("", "   ", "a\x00b", "x" * (MAX_REQUEST_BYTES // 2 + 1)):
            with pytest.raises(ValidationError):
                DeployStackParams(**{**base_kwargs, field: bad_yaml})  # type: ignore[arg-type]

    # bool and out-of-range numeric bounds rejected
    for field, bad_vals in (
        ("health_wait_timeout_s", (True, False, 9, 1801)),
        ("health_poll_interval_s", (True, False, 1, 31)),
        ("retain_image_tags", (True, False, 0, 11)),
    ):
        for bad in bad_vals:
            with pytest.raises(ValidationError):
                DeployStackParams(**{**base_kwargs, field: bad})  # type: ignore[arg-type]
