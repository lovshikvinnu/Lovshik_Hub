"""Unit tests for strict Base64URL ``(created_at, id)`` cursor pagination codec."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import uuid

import pytest

from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import decode_cursor, encode_cursor


def test_cursor_round_trip_and_timezone_normalization() -> None:
    record_id = str(uuid.uuid4())
    plus2 = timezone(timedelta(hours=2))
    dt = datetime(2026, 12, 21, 14, 30, 5, 123456, tzinfo=plus2)
    encoded = encode_cursor(dt, record_id)
    assert "=" not in encoded

    decoded = decode_cursor(encoded)
    assert decoded.id == record_id
    assert decoded.created_at == datetime(2026, 12, 21, 12, 30, 5, 123456, tzinfo=timezone.utc)


def test_encode_cursor_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        encode_cursor(datetime(2026, 12, 21, 12, 0, 0), str(uuid.uuid4()))


@pytest.mark.parametrize(
    "bad_cursor",
    [
        "",
        "not-valid-base64!!!",
        "a",
        "ab+cd/ef==",
        "x" * 600,
        base64.urlsafe_b64encode(b"not json").decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(b"[]").decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(json.dumps({"created_at": "2026-12-21T00:00:00Z"}).encode()).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(
            json.dumps({"created_at": "2026-12-21T00:00:00", "id": str(uuid.uuid4())}).encode()
        ).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(
            json.dumps({"created_at": "2026-12-21T00:00:00Z", "id": "not-a-uuid"}).encode()
        ).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(
            json.dumps({"created_at": "2026-12-21T00:00:00Z", "id": str(uuid.uuid4()), "extra": 1}).encode()
        ).decode("ascii").rstrip("="),
    ],
)
def test_decode_cursor_rejects_malformed_and_tampered_inputs(bad_cursor: str) -> None:
    with pytest.raises(HubAPIError) as exc_info:
        decode_cursor(bad_cursor)
    assert exc_info.value.code == ErrorCode.INVALID_CURSOR


def test_decode_cursor_rejects_non_canonical_trailing_bits() -> None:
    # Flip unused low padding bit in the final Base64URL character of a valid cursor.
    valid = encode_cursor(datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc), str(uuid.uuid4()))
    # Pick a string whose length % 4 == 2 or 3 by tweaking id slightly until trailing bits exist.
    raw = json.dumps(
        {"created_at": "2026-12-21T12:00:00Z", "id": str(uuid.uuid4())},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(b64) % 4 in (2, 3):
        last = b64[-1]
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        idx = alphabet.index(last)
        tampered = b64[:-1] + alphabet[idx ^ 1]
        with pytest.raises(HubAPIError) as exc_info:
            decode_cursor(tampered)
        assert exc_info.value.code == ErrorCode.INVALID_CURSOR
    else:
        assert decode_cursor(valid).created_at.tzinfo == timezone.utc
