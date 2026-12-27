"""Strict Base64URL cursor encoding and decoding for ``(created_at, id)`` pagination."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import uuid

from hub.api.errors import ErrorCode, HubAPIError

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
_MAX_CURSOR_LENGTH = 512


@dataclass(frozen=True)
class DecodedCursor:
    """Validated keyset pagination cursor ordered by ``(created_at, id)``."""

    created_at: datetime
    id: str


def encode_cursor(created_at: datetime, record_id: str) -> str:
    """Encode an aware UTC ``(created_at, id)`` keyset cursor as unpadded Base64URL."""
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("Cursor timestamp must be timezone-aware.")
    utc_dt = created_at.astimezone(timezone.utc)
    payload = {
        "created_at": utc_dt.isoformat().replace("+00:00", "Z"),
        "id": record_id,
    }
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")


def decode_cursor(raw_cursor: str) -> DecodedCursor:
    """Strictly decode and validate a Base64URL ``(created_at, id)`` cursor."""
    if (
        not isinstance(raw_cursor, str)
        or not raw_cursor
        or len(raw_cursor) > _MAX_CURSOR_LENGTH
        or not _BASE64URL_RE.match(raw_cursor)
    ):
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    unpadded = raw_cursor.rstrip("=")
    if len(unpadded) % 4 == 1:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    padded = unpadded + ("=" * ((4 - len(unpadded) % 4) % 4))
    try:
        decoded_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.") from exc

    # Reject non-canonical trailing bits in tampered Base64URL strings.
    reencoded = base64.urlsafe_b64encode(decoded_bytes).decode("ascii").rstrip("=")
    if reencoded != unpadded:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    try:
        payload = json.loads(decoded_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.") from exc

    if not isinstance(payload, dict) or set(payload.keys()) != {"created_at", "id"}:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    raw_ts = payload["created_at"]
    raw_id = payload["id"]
    if not isinstance(raw_ts, str) or not raw_ts or not isinstance(raw_id, str) or not raw_id:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    try:
        parsed_dt = datetime.fromisoformat(raw_ts)
    except ValueError as exc:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.") from exc

    if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    try:
        parsed_uuid = uuid.UUID(raw_id)
    except ValueError as exc:
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.") from exc

    if str(parsed_uuid) != raw_id.lower():
        raise HubAPIError(ErrorCode.INVALID_CURSOR, "Invalid pagination cursor.")

    return DecodedCursor(
        created_at=parsed_dt.astimezone(timezone.utc),
        id=str(parsed_uuid),
    )
