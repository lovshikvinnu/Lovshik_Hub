"""External ORM-level audit and deployment provenance immutability guards."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session as OrmSession

from hub.db.exceptions import (
    AuditImmutabilityError,
    DeploymentImmutabilityError,
    OverrideImmutabilityError,
)
from hub.db.models.app_config_override import AppConfigOverride
from hub.db.models.audit_event import AuditEvent
from hub.db.models.deployment import Deployment, DeploymentStatus


_IMMUTABLE_OVERRIDE_COLUMNS = (
    "id",
    "app_row_id",
    "app_id",
    "version",
    "overrides_json",
    "overrides_sha256",
    "changed_fields_json",
    "reason",
    "created_by_user_id",
    "created_at",
)

_TERMINAL_DEPLOYMENT_STATUSES = frozenset(
    {
        DeploymentStatus.SUCCEEDED.value,
        DeploymentStatus.FAILED.value,
    }
)

_IMMUTABLE_DEPLOYMENT_ORIGIN_COLUMNS = (
    "id",
    "app_row_id",
    "app_id",
    "action",
    "trigger_actor_id",
    "source_type",
    "source_url",
    "source_ref",
    "manifest_version",
    "manifest_sha256",
    "compose_sha256",
    "rollback_of_deployment_id",
    "created_at",
)

_ALLOWED_DEPLOYMENT_TRANSITIONS: dict[str, frozenset[str]] = {
    DeploymentStatus.QUEUED.value: frozenset(
        {
            DeploymentStatus.QUEUED.value,
            DeploymentStatus.RUNNING.value,
            DeploymentStatus.FAILED.value,
        }
    ),
    DeploymentStatus.RUNNING.value: frozenset(
        {
            DeploymentStatus.RUNNING.value,
            DeploymentStatus.SUCCEEDED.value,
            DeploymentStatus.FAILED.value,
        }
    ),
}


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


def _prevent_deployment_mutation(
    session: OrmSession,
    flush_context: object,
    instances: object,
) -> None:
    """Enforce deployment deletion ban, terminal immutability, origin freeze, and transitions."""
    del flush_context, instances

    for obj in session.deleted:
        if isinstance(obj, Deployment):
            raise DeploymentImmutabilityError(
                "Deployment records are immutable and cannot be deleted."
            )

    for obj in session.dirty:
        if not isinstance(obj, Deployment) or not session.is_modified(
            obj,
            include_collections=False,
        ):
            continue

        state = sa_inspect(obj)
        status_history = state.attrs["status"].history
        if status_history.has_changes() and status_history.deleted:
            old_status = status_history.deleted[0]
        else:
            old_status = obj.status
        new_status = (
            status_history.added[0]
            if status_history.has_changes() and status_history.added
            else obj.status
        )

        if old_status in _TERMINAL_DEPLOYMENT_STATUSES:
            raise DeploymentImmutabilityError(
                f"Deployment records in terminal status {old_status!r} cannot be modified."
            )

        for col_name in _IMMUTABLE_DEPLOYMENT_ORIGIN_COLUMNS:
            if state.attrs[col_name].history.has_changes():
                raise DeploymentImmutabilityError(
                    f"Deployment origin column {col_name!r} is immutable."
                )

        allowed_targets = _ALLOWED_DEPLOYMENT_TRANSITIONS.get(str(old_status))
        if allowed_targets is None or str(new_status) not in allowed_targets:
            raise DeploymentImmutabilityError(
                f"Invalid deployment status transition: {old_status!r} -> {new_status!r}."
            )


def _register_before_flush_guard(
    target: type[OrmSession],
    guard_fn: Callable[[OrmSession, Any, Any], None],
) -> None:
    if event.contains(target, "before_flush", guard_fn):
        return

    # Guard against duplicate listeners even if this module is reloaded in-process.
    clslevel = getattr(target.dispatch.before_flush, "_clslevel", None)
    existing = list(clslevel.get(target, ())) if clslevel is not None else []
    for listener in existing:
        if (
            getattr(listener, "__module__", None) == __name__
            and getattr(listener, "__qualname__", None) == guard_fn.__qualname__
        ):
            event.remove(target, "before_flush", listener)

    event.listen(target, "before_flush", guard_fn)


def _prevent_override_mutation(
    session: OrmSession,
    flush_context: object,
    instances: object,
) -> None:
    """Enforce deletion ban and single NULL->non-NULL superseded_at transition."""
    del flush_context, instances

    for obj in session.deleted:
        if isinstance(obj, AppConfigOverride):
            raise OverrideImmutabilityError(
                "AppConfigOverride records are append-only and cannot be deleted."
            )

    for obj in session.dirty:
        if not isinstance(obj, AppConfigOverride) or not session.is_modified(
            obj,
            include_collections=False,
        ):
            continue

        state = sa_inspect(obj)
        for col_name in _IMMUTABLE_OVERRIDE_COLUMNS:
            if state.attrs[col_name].history.has_changes():
                raise OverrideImmutabilityError(
                    f"AppConfigOverride column {col_name!r} is immutable."
                )

        sup_history = state.attrs["superseded_at"].history
        if sup_history.has_changes():
            old_val = sup_history.deleted[0] if sup_history.deleted else None
            new_val = sup_history.added[0] if sup_history.added else obj.superseded_at
            if old_val is not None or new_val is None:
                raise OverrideImmutabilityError(
                    "AppConfigOverride superseded_at can only transition once from NULL to non-NULL."
                )


def _prevent_immutable_record_mutation(
    session: OrmSession,
    flush_context: object,
    instances: object,
) -> None:
    """Single ``before_flush`` dispatcher enforcing audit, deployment, and override immutability."""
    _prevent_audit_event_mutation(session, flush_context, instances)
    _prevent_deployment_mutation(session, flush_context, instances)
    _prevent_override_mutation(session, flush_context, instances)


def register_audit_immutability_guards(target: type[OrmSession] = OrmSession) -> None:
    """Idempotently attach the ``before_flush`` immutability guard."""
    _register_before_flush_guard(target, _prevent_immutable_record_mutation)


def register_deployment_immutability_guards(target: type[OrmSession] = OrmSession) -> None:
    """Idempotently attach the ``before_flush`` immutability guard."""
    _register_before_flush_guard(target, _prevent_immutable_record_mutation)


def register_override_immutability_guards(target: type[OrmSession] = OrmSession) -> None:
    """Idempotently attach the ``before_flush`` immutability guard."""
    _register_before_flush_guard(target, _prevent_immutable_record_mutation)


register_audit_immutability_guards()
register_deployment_immutability_guards()
register_override_immutability_guards()
