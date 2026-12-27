"""Tests for M2 Alembic migration 0002, new models, constraints, and provenance guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from hub.db import (
    DeploymentImmutabilityError,
    OrmSession,
    register_deployment_immutability_guards,
)
import hub.db.guards as db_guards
from hub.db.models import (
    App,
    AppLockOperation,
    AppOperationLock,
    AppPortApproval,
    AppSourceType,
    Deployment,
    DeploymentAction,
    DeploymentFailurePhase,
    DeploymentStatus,
    PortBindScope,
    PortProtocol,
    Route,
    RouteSyncStatus,
    RouteTlsMode,
    User,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"
HEX64_A = "a" * 64
HEX64_B = "b" * 64
HEX64_C = "c" * 64
GIT_SHA40 = "0123456789abcdef" * 2 + "01234567"
OCI_DIGEST = "sha256:" + ("0123456789abcdef" * 4)


def _alembic_cfg(db_file: Path) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    return cfg


def _seed_user_and_app(
    session: OrmSession,
    *,
    app_id: str = "akira",
    subdomain: str | None = "akira",
) -> tuple[User, App]:
    user = User(username=f"admin-{app_id}", password_hash="argon2id$stub")
    # Reuse existing admin when already present (single-admin M1 constraint).
    existing_user = session.query(User).first()
    if existing_user is not None:
        user = existing_user
    else:
        session.add(user)
    app = App(
        app_id=app_id,
        name=f"App {app_id}",
        source_type=AppSourceType.GIT.value,
        source_url=f"https://example.com/{app_id}.git",
        source_ref="main",
        manifest_version="1.0",
        manifest_yaml='schema_version: "1.0"',
        compose_yaml="services: {}",
        subdomain=subdomain,
    )
    session.add(app)
    session.flush()
    return user, app


def _make_deployment(
    user: User,
    app: App,
    *,
    action: str = DeploymentAction.DEPLOY.value,
    status: str = DeploymentStatus.QUEUED.value,
    rollback_of_deployment_id: str | None = None,
    source_revision: str | None = None,
    failure_phase: str | None = None,
    manifest_sha256: str = HEX64_A,
    compose_sha256: str = HEX64_B,
    override_sha256: str | None = None,
    log_tail: str | None = None,
) -> Deployment:
    return Deployment(
        app_row_id=app.id,
        app_id=app.app_id,
        action=action,
        status=status,
        trigger_actor_id=user.id,
        source_type=app.source_type,
        source_url=app.source_url,
        source_ref=app.source_ref,
        source_revision=source_revision,
        manifest_version=app.manifest_version,
        manifest_sha256=manifest_sha256,
        compose_sha256=compose_sha256,
        override_sha256=override_sha256,
        rollback_of_deployment_id=rollback_of_deployment_id,
        failure_phase=failure_phase,
        log_tail=log_tail,
    )


def test_migration_0002_roundtrip_and_partial_indexes_in_sqlite_master(tmp_path: Path) -> None:
    db_file = tmp_path / "m2_roundtrip.db"
    cfg = _alembic_cfg(db_file)

    # Upgrade to M1 (0001), verify head upgrade -> downgrade -1 -> re-upgrade head -> alembic check.
    command.upgrade(cfg, "0001_initial_schema")
    command.upgrade(cfg, "head")
    command.check(cfg)

    def _inspect_partial_indexes() -> dict[str, str]:
        raw = sqlite3.connect(db_file)
        try:
            rows = raw.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
            ).fetchall()
            return {name: sql for name, sql in rows}
        finally:
            raw.close()

    indexes = _inspect_partial_indexes()
    assert "WHERE unregistered_at IS NULL" in indexes["uq_apps_active_app_id"]
    assert "WHERE unregistered_at IS NULL AND subdomain IS NOT NULL" in indexes[
        "uq_apps_active_subdomain"
    ]
    assert "ix_apps_active_deployment_id" in indexes
    assert "WHERE status IN ('queued', 'running')" in indexes["uq_deployments_active_per_app"]
    assert "WHERE enabled = 1" in indexes["uq_routes_active_hostname"]
    assert "WHERE revoked_at IS NULL" in indexes["uq_port_approvals_active_target"]
    assert "WHERE revoked_at IS NULL" in indexes["uq_port_approvals_active_host_bind"]

    # Downgrade to 0001 and verify M1 schema & partial indexes are cleanly restored.
    command.downgrade(cfg, "0001_initial_schema")
    raw = sqlite3.connect(db_file)
    try:
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "deployments" not in tables
        assert "routes" not in tables
        assert "app_port_approvals" not in tables
        assert "app_operation_locks" not in tables
        app_sql = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='apps'"
        ).fetchone()[0]
        assert "ck_apps_routing_disabled_m1" in app_sql
        assert "active_deployment_id" not in app_sql
    finally:
        raw.close()

    m1_indexes = _inspect_partial_indexes()
    assert "WHERE unregistered_at IS NULL" in m1_indexes["uq_apps_active_app_id"]
    assert "WHERE unregistered_at IS NULL AND subdomain IS NOT NULL" in m1_indexes[
        "uq_apps_active_subdomain"
    ]
    assert "ix_apps_active_deployment_id" not in m1_indexes

    # Re-upgrade to head and verify zero schema drift.
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_apps_routing_requires_subdomain_constraint(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    now = datetime.now(timezone.utc)

    # Active app with subdomain CAN enable routing in M2.
    with db_session_factory() as db:
        _, active = _seed_user_and_app(db, app_id="active-routed", subdomain="active-routed")
        active.routing_enabled = True
        db.commit()

    # Subdomain NULL + routing_enabled=True fails.
    with db_session_factory() as db:
        _, no_sub = _seed_user_and_app(db, app_id="no-sub", subdomain=None)
        no_sub.routing_enabled = True
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Unregistered app + routing_enabled=True fails.
    with db_session_factory() as db:
        _, unreg = _seed_user_and_app(db, app_id="unreg", subdomain="unreg")
        unreg.unregistered_at = now
        unreg.routing_enabled = True
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Purged app + routing_enabled=True fails.
    with db_session_factory() as db:
        _, purged = _seed_user_and_app(db, app_id="purged", subdomain="purged")
        purged.purged_at = now
        purged.routing_enabled = True
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_deployments_constraints_and_single_active_index(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    with db_session_factory() as db:
        user, app = _seed_user_and_app(db)
        # Valid git revision + failure_phase + override sha256 + exact 65536-byte log_tail.
        base_dep = _make_deployment(
            user,
            app,
            status=DeploymentStatus.SUCCEEDED.value,
            source_revision=GIT_SHA40,
            override_sha256=HEX64_C,
            failure_phase=DeploymentFailurePhase.HEALTHCHECK.value,
            log_tail="x" * 65536,
        )
        db.add(base_dep)
        # Valid OCI digest on second terminal deployment.
        oci_dep = _make_deployment(
            user,
            app,
            status=DeploymentStatus.FAILED.value,
            source_revision=OCI_DIGEST,
        )
        db.add(oci_dep)
        db.commit()
        base_dep_id = base_dep.id
        user_id = user.id
        app_row_id = app.id

    # Valid rollback referencing base_dep succeeds; active uniqueness allows ONE queued/running.
    with db_session_factory() as db:
        user = db.get(User, user_id)
        app = db.get(App, app_row_id)
        assert user is not None and app is not None
        rb = _make_deployment(
            user,
            app,
            action=DeploymentAction.ROLLBACK.value,
            status=DeploymentStatus.QUEUED.value,
            rollback_of_deployment_id=base_dep_id,
        )
        db.add(rb)
        db.commit()

        # Second active (running) deployment on same app fails uq_deployments_active_per_app.
        dup_active = _make_deployment(
            user,
            app,
            status=DeploymentStatus.RUNNING.value,
        )
        db.add(dup_active)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    invalid_kwargs_cases: list[dict[str, object]] = [
        {"action": "purge"},
        {"status": "cancelled"},
        {"failure_phase": "unknown_phase"},
        {"action": DeploymentAction.ROLLBACK.value, "rollback_of_deployment_id": None},
        {"action": DeploymentAction.DEPLOY.value, "rollback_of_deployment_id": base_dep_id},
        {"manifest_sha256": "A" * 64},  # uppercase forbidden
        {"manifest_sha256": "a" * 63},  # short forbidden
        {"compose_sha256": "z" * 64},
        {"override_sha256": "abc"},
        {"source_revision": "1" * 39},
        {"source_revision": "sha256:" + ("A" * 64)},
        {"log_tail": "x" * 65537},  # 64 KiB + 1 byte
        {"log_tail": "é" * 32769},  # UTF-8 multi-byte > 65536 bytes
    ]

    for bad_kwargs in invalid_kwargs_cases:
        with db_session_factory() as db:
            user = db.get(User, user_id)
            app = db.get(App, app_row_id)
            assert user is not None and app is not None
            bad_kwargs_copy = dict(bad_kwargs)
            bad_kwargs_copy.setdefault("status", DeploymentStatus.FAILED.value)
            db.add(_make_deployment(user, app, **bad_kwargs_copy))  # type: ignore[arg-type]
            with pytest.raises(IntegrityError, match="."):
                db.commit()
            db.rollback()


def test_deployments_dual_layer_immutability_and_restrict_fks(
    migrated_engine: Engine,
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    # Ensure guard registration is idempotent even after module reload.
    importlib.reload(db_guards)
    register_deployment_immutability_guards()

    with db_session_factory() as db:
        user, app = _seed_user_and_app(db, app_id="guard-app", subdomain="guard-app")
        dep = _make_deployment(user, app, status=DeploymentStatus.QUEUED.value)
        db.add(dep)
        db.commit()
        dep_id = dep.id
        user_id = user.id
        app_row_id = app.id

    # Valid monotonic ORM transition: queued -> running -> succeeded.
    now = datetime.now(timezone.utc)
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.status = DeploymentStatus.RUNNING.value
        dep.started_at = now
        dep.source_revision = GIT_SHA40
        db.commit()

    # Invalid ORM regression: running -> queued.
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.status = DeploymentStatus.QUEUED.value
        with pytest.raises(DeploymentImmutabilityError, match="transition"):
            db.flush()
        db.rollback()

    # Immutable origin column mutation via ORM rejected while running.
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.manifest_sha256 = HEX64_C
        with pytest.raises(DeploymentImmutabilityError, match="origin column"):
            db.flush()
        db.rollback()

    # Even if status transitions running -> succeeded in same flush, origin change is rejected.
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.status = DeploymentStatus.SUCCEEDED.value
        dep.source_ref = "evil-branch"
        with pytest.raises(DeploymentImmutabilityError, match="origin column"):
            db.flush()
        db.rollback()

    # Raw SQL regression running -> queued and origin mutation blocked by SQLite triggers.
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE deployments SET status = 'queued' WHERE id = :id"),
                {"id": dep_id},
            )
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE deployments SET source_url = 'https://evil.example/repo.git' WHERE id = :id"),
                {"id": dep_id},
            )

    # Complete transition running -> succeeded.
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.status = DeploymentStatus.SUCCEEDED.value
        dep.finished_at = datetime.now(timezone.utc)
        db.commit()

    # Terminal row mutation and delete blocked at BOTH ORM and raw SQL layers.
    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        dep.error_summary = "tamper"
        with pytest.raises(DeploymentImmutabilityError, match="terminal"):
            db.flush()
        db.rollback()

    with db_session_factory() as db:
        dep = db.get(Deployment, dep_id)
        assert dep is not None
        db.delete(dep)
        with pytest.raises(DeploymentImmutabilityError, match="deleted"):
            db.flush()
        db.rollback()

    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE deployments SET error_summary = 'tamper' WHERE id = :id"),
                {"id": dep_id},
            )
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(text("DELETE FROM deployments WHERE id = :id"), {"id": dep_id})

    # RESTRICT FKs prevent deleting referenced app or user.
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(text("DELETE FROM apps WHERE id = :id"), {"id": app_row_id})
    with pytest.raises(IntegrityError):
        with migrated_engine.begin() as conn:
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

    # Verify queued -> failed direct transition is also allowed.
    with db_session_factory() as db:
        user = db.get(User, user_id)
        app = db.get(App, app_row_id)
        assert user is not None and app is not None
        dep2 = _make_deployment(user, app, status=DeploymentStatus.QUEUED.value)
        db.add(dep2)
        db.commit()
        dep2.status = DeploymentStatus.FAILED.value
        dep2.failure_phase = DeploymentFailurePhase.PREFLIGHT.value
        db.commit()


def test_routes_port_approvals_and_operation_locks_constraints(
    db_session_factory: sessionmaker[OrmSession],
) -> None:
    now = datetime.now(timezone.utc)
    later = now + timedelta(minutes=5)

    with db_session_factory() as db:
        user, app1 = _seed_user_and_app(db, app_id="route-app-1", subdomain="r1")
        _, app2 = _seed_user_and_app(db, app_id="route-app-2", subdomain="r2")

        # Two disabled routes can share hostname.
        r1 = Route(
            app_row_id=app1.id,
            app_id=app1.app_id,
            subdomain="shared",
            hostname="shared.localhost",
            upstream_service="web",
            upstream_host="app1",
            internal_port=8000,
            enabled=False,
            tls_mode=RouteTlsMode.INTERNAL.value,
            sync_status=RouteSyncStatus.PENDING.value,
        )
        r2 = Route(
            app_row_id=app2.id,
            app_id=app2.app_id,
            subdomain="shared",
            hostname="shared.localhost",
            upstream_service="web",
            upstream_host="app2",
            internal_port=8080,
            enabled=False,
        )
        db.add_all([r1, r2])
        db.commit()

        # Enabling both fails uq_routes_active_hostname.
        r1.enabled = True
        db.commit()
        r2.enabled = True
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Port approvals: 80 and 443 forbidden.
        for reserved_port in (80, 443):
            db.add(
                AppPortApproval(
                    app_row_id=app1.id,
                    port_name="bad",
                    service="web",
                    container_port=8080,
                    protocol=PortProtocol.TCP.value,
                    host_port=reserved_port,
                    bind_scope=PortBindScope.LOOPBACK.value,
                    reason="reserved",
                    approved_by_user_id=user.id,
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # Valid approval + duplicate active target & host bind rejected; re-approval after revoke allowed.
        p1 = AppPortApproval(
            app_row_id=app1.id,
            port_name="metrics",
            service="web",
            container_port=9090,
            protocol=PortProtocol.TCP.value,
            host_port=9090,
            host_bind_ip="127.0.0.1",
            bind_scope=PortBindScope.LOOPBACK.value,
            reason="local metrics",
            approved_by_user_id=user.id,
        )
        db.add(p1)
        db.commit()

        # Duplicate active target
        db.add(
            AppPortApproval(
                app_row_id=app1.id,
                port_name="metrics-2",
                service="web",
                container_port=9090,
                protocol=PortProtocol.TCP.value,
                host_port=9091,
                host_bind_ip="127.0.0.1",
                reason="dup target",
                approved_by_user_id=user.id,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Duplicate active host bind
        db.add(
            AppPortApproval(
                app_row_id=app2.id,
                port_name="other",
                service="api",
                container_port=9099,
                protocol=PortProtocol.TCP.value,
                host_port=9090,
                host_bind_ip="127.0.0.1",
                reason="dup host bind",
                approved_by_user_id=user.id,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Revoke p1 -> re-approval of same target and host bind succeeds.
        p1_loaded = db.get(AppPortApproval, p1.id)
        assert p1_loaded is not None
        p1_loaded.revoked_at = now
        db.commit()

        db.add(
            AppPortApproval(
                app_row_id=app1.id,
                port_name="metrics-reapproved",
                service="web",
                container_port=9090,
                protocol=PortProtocol.TCP.value,
                host_port=9090,
                host_bind_ip="127.0.0.1",
                reason="re-approved",
                approved_by_user_id=user.id,
            )
        )
        db.commit()

        # AppOperationLock PK uniqueness and expires_at > acquired_at check.
        lock1 = AppOperationLock(
            app_row_id=app1.id,
            operation=AppLockOperation.DEPLOY.value,
            owner_request_id="req-lock-1",
            acquired_at=now,
            expires_at=later,
        )
        db.add(lock1)
        db.commit()

        # Duplicate PK for same app fails at the database layer (use a fresh session).
        with db_session_factory() as db2:
            db2.add(
                AppOperationLock(
                    app_row_id=app1.id,
                    operation=AppLockOperation.STOP.value,
                    owner_request_id="req-lock-2",
                    acquired_at=now,
                    expires_at=later,
                )
            )
            with pytest.raises(IntegrityError):
                db2.commit()
            db2.rollback()

        # expires_at <= acquired_at fails.
        db.add(
            AppOperationLock(
                app_row_id=app2.id,
                operation=AppLockOperation.DEPLOY.value,
                owner_request_id="req-lock-bad",
                acquired_at=later,
                expires_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
