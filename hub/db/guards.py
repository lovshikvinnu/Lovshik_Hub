"""External ORM-level audit immutability guards."""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session as OrmSession

from hub.db.exceptions import AuditImmutabilityError
from hub.db.models.audit_event import AuditEvent


def _prevent_audit_event_mutation(
    session: OrmSession,
    flush_context: object,
    instances: object,
) -> None:
    """Reject ORM updates or deletes against persistent ``AuditEvent`` rows."""
    del flush_context, instances

    for obj in session.deleted:
        if isinstance(obj, AuditEvent):
            raise AuditImmutabilityError(
                "AuditEvent records are append-only and cannot be deleted."
            )

    for obj in session.dirty:
        if isinstance(obj, AuditEvent) and session.is_modified(
            obj,
            include_collections=False,
        ):
            raise AuditImmutabilityError(
                "AuditEvent records are append-only and cannot be modified."
            )


def register_audit_immutability_guards(target: type[OrmSession] = OrmSession) -> None:
    """Idempotently attach the ``before_flush`` immutability guard."""
    if event.contains(target, "before_flush", _prevent_audit_event_mutation):
        return

    # Guard against duplicate listeners even if this module is reloaded in-process.
    clslevel = getattr(target.dispatch.before_flush, "_clslevel", None)
    existing = list(clslevel.get(target, ())) if clslevel is not None else []
    for listener in existing:
        if (
            getattr(listener, "__module__", None) == __name__
            and getattr(listener, "__qualname__", None)
            == _prevent_audit_event_mutation.__qualname__
        ):
            event.remove(target, "before_flush", listener)

    event.listen(target, "before_flush", _prevent_audit_event_mutation)


register_audit_immutability_guards()
