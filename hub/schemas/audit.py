"""Pydantic schemas for M1 append-only audit log query APIs."""

from __future__ import annotations

from datetime import datetime
import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from hub.db.models.audit_event import AuditEvent

_INVALID_DETAILS_ERROR = "Stored audit event details are invalid."


def _reject_nonstandard_json(_value: str) -> Any:
    raise ValueError(_INVALID_DETAILS_ERROR)


class AuditEventResponse(BaseModel):
    """Safe, read-only audit event representation returned by ``GET /api/v1/audit-logs``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    created_at: datetime
    request_id: str | None
    actor_id: str | None
    actor_type: str
    source_ip: str | None
    action: str
    target_type: str
    target_id: str
    outcome: str
    details: dict[str, Any]

    @classmethod
    def from_audit_event(cls, event: AuditEvent) -> AuditEventResponse:
        """Build an ``AuditEventResponse`` from an ORM ``AuditEvent`` safely.

        Parses ``details_json`` strictly (rejecting NaN/Infinity/-Infinity and
        non-object JSON payloads) without leaking stored DB content on error.
        """
        raw_details = event.details_json
        if not isinstance(raw_details, str):
            raise ValueError(_INVALID_DETAILS_ERROR)
        try:
            parsed = json.loads(raw_details, parse_constant=_reject_nonstandard_json)
        except ValueError:
            raise ValueError(_INVALID_DETAILS_ERROR) from None
        if not isinstance(parsed, dict):
            raise ValueError(_INVALID_DETAILS_ERROR)

        return cls(
            id=event.id,
            created_at=event.created_at,
            request_id=event.request_id,
            actor_id=event.actor_id,
            actor_type=event.actor_type,
            source_ip=event.source_ip,
            action=event.action,
            target_type=event.target_type,
            target_id=event.target_id,
            outcome=event.outcome,
            details=parsed,
        )
