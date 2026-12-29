"""Comprehensive unit tests for M5-T3 backups API, SQLite staging, hooks, check/prune/restore."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time
from typing import Any
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from hub.agent.client import AgentUnavailableError
from hub.agent.protocol import AgentErrorCode
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.backups.service import (
    _stage_layer1_snapshot,
    cleanup_stale_staging_dirs,
    reconcile_interrupted_jobs,
)
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models.app import App
from hub.db.models.app_operation_lock import AppOperationLock
from hub.db.models.audit_event import AuditEvent
from hub.db.models.backup import (
    AppBackupHookApproval,
    Backup,
    BackupLayer,
    BackupStatus,
    BackupTriggerType,
    RestoreJob,
    RestoreStatus,
)
from hub.db.models.user import User

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"

HOOK_MANIFEST = """
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    type: git
    repository_url: https://github.com/example/akira.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 256
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
storage:
  - volume: akira_data
    mount_path: /data
    backup: true
backup:
  strategy: hook_plus_volume
  pre_backup_hook:
    service: web
    command:
      - redis-cli
      - SAVE
"""

HOOK_MANIFEST_DRIFTED = HOOK_MANIFEST.replace("- SAVE", "- BGSAVE")

NO_HOOK_MANIFEST = """
schema_version: "1.0"
app:
  id: novak
  name: Novak
  source:
    type: git
    repository_url: https://github.com/example/novak.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 256
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
storage:
  - volume: novak_data
    mount_path: /data
    backup: true
"""

APP_COMPOSE = """
services:
  web:
    image: busybox:1.36
volumes:
  akira_data:
"""

NOVAK_COMPOSE = """
services:
  web:
    image: busybox:1.36
volumes:
  novak_data:
"""


class _FakeBackupAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.status_exc: Exception | None = None
        self.run_backup_exc: Exception | None = None
        self.hook_result: dict[str, Any] = {
            "executed": True,
            "exit_code": 0,
            "timed_out": False,
            "duration_ms": 12,
            "output_excerpt": "OK",
            "output_truncated": False,
        }
        self.inspect_state = "stopped"
        self.stop_calls = 0
        self.init_calls = 0
        self.run_backup_calls: list[Any] = []
        self.staged_checks: list[dict[str, Any]] = []
        self.check_ok = True
        self.prune_removed_ids: list[str] = []
        self.telemetry_called = False
        self.backup_probe_called = False
        self._snap_seq = 0

    def get_backup_repo_status(self, **_kwargs: Any) -> dict[str, Any]:
        self.backup_probe_called = True
        if self.status_exc is not None:
            raise self.status_exc
        return {
            "backend": "local",
            "restic_available": True,
            "restic_version": "0.16.4",
            "password_custody_ok": True,
            "password_custody_error": None,
            "repo_initialized": True,
            "repo_busy": False,
            "free_bytes_ok": True,
            "free_bytes": 50_000_000_000,
        }

    def init_backup_repo(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        self.init_calls += 1
        return {
            "backend": "local",
            "initialized": True,
            "already_initialized": False,
            "restic_version": "0.16.4",
        }

    def run_pre_backup_hook(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        return dict(self.hook_result)

    def run_backup(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
        self.run_backup_calls.append(params)
        if params.layer == "layer1":
            staged_dir = self.settings.backup_staging_dir / params.staging_subdir
            hub_db = staged_dir / "hub.db"
            manifest = staged_dir / "manifest.json"
            qc: list[Any] = []
            if hub_db.exists():
                conn = sqlite3.connect(str(hub_db))
                qc = conn.execute("PRAGMA quick_check;").fetchall()
                conn.close()
            self.staged_checks.append(
                {
                    "exists": staged_dir.exists(),
                    "dir_mode": stat.S_IMODE(os.stat(staged_dir).st_mode) if staged_dir.exists() else None,
                    "db_mode": stat.S_IMODE(os.stat(hub_db).st_mode) if hub_db.exists() else None,
                    "manifest_exists": manifest.exists(),
                    "quick_check": qc,
                }
            )
        if self.run_backup_exc is not None:
            raise self.run_backup_exc
        self._snap_seq += 1
        snap_id = f"{self._snap_seq:08x}abcdef12"
        targets = (
            ["staged/hub.db", "staged/manifest.json"]
            if params.layer == "layer1"
            else [f"volume:{v}" for v in params.volumes]
        )
        return {
            "snapshot_id": snap_id,
            "repo_backend": "local",
            "size_bytes": 2048,
            "files_count": 3,
            "duration_ms": 20,
            "included_targets": targets,
        }

    def check_backup_repo(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "ok": self.check_ok,
            "read_data_subset": "none",
            "errors_found": not self.check_ok,
            "summary_excerpt": "no errors were found" if self.check_ok else "error",
        }

    def prune_backups(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "dry_run": _params.dry_run,
            "pruned_snapshot_ids": list(self.prune_removed_ids),
            "kept_count": 1,
            "removed_count": len(self.prune_removed_ids),
            "output_excerpt": "ok",
        }

    def inspect_stack(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"actual_state": self.inspect_state}

    def stop_stack(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        self.stop_calls += 1
        self.inspect_state = "stopped"
        return {"stopped": True}

    def restore_backup(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
        if params.target_layer == "layer1":
            rel = params.restore_job_id if params.mode == "drill" else f"stage-{params.restore_job_id}"
            dest = self.settings.backup_restore_drill_dir / rel
            dest.mkdir(parents=True, exist_ok=True)
            # Create valid SQLite DB copied from live DB.
            src_db = Path(self.settings.database_url.removeprefix("sqlite:///"))
            s_conn = sqlite3.connect(str(src_db))
            d_conn = sqlite3.connect(str(dest / "hub.db"))
            s_conn.backup(d_conn)
            d_conn.close()
            s_conn.close()
            (dest / "manifest.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
            (dest / "akira.enc.yaml").write_text("sops: {}", encoding="utf-8")
            return {
                "mode": params.mode,
                "target_layer": "layer1",
                "restored_rel_dir": rel,
                "checksums": {"hub.db": "abc"},
            }
        return {
            "mode": params.mode,
            "target_layer": "layer2",
            "tar_validated": True,
            "restored_volumes": list(params.target_volumes),
            "files_count": 2,
            "total_bytes": 128,
        }

    def get_telemetry(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
        self.telemetry_called = True
        return {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "docker": {"reachable": True, "compose_available": True},
            "caddy": {"reachable": True},
            "containers_summary": {"total": 0, "running": 0, "stopped": 0, "unhealthy": 0, "restarting": 0},
            "memory_budget": {
                "mode": "warn",
                "reserve_mb": 1024,
                "total_mb": 8192,
                "allocatable_mb": 7168,
                "allocated_limits_mb": 0,
                "available_mb": 7168,
            },
            "apps": [],
            "warnings": [],
        }


def _make_app(tmp_path: Path, *, env: str = "development"):
    db_file = tmp_path / "hub.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    projects_root = tmp_path / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        env=env,  # type: ignore[arg-type]
        database_url=db_url,
        projects_root=projects_root,
        cookie_secure=(env == "production"),
        backup_staging_dir=tmp_path / "staging",
        backup_restore_drill_dir=tmp_path / "drills",
        restic_repository=tmp_path / "repo",
        restic_password_file=tmp_path / "pw",
        backup_scheduler_enabled=False,
    )
    app = create_app(settings, session_factory=sf)
    agent = _FakeBackupAgent(settings)
    app.state.agent_client = agent
    return app, engine, sf, settings, agent


def _login(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
    )
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def _register_app(client: TestClient, headers: dict[str, str], manifest: str, compose: str) -> None:
    r = client.post(
        "/api/v1/apps",
        headers=headers,
        json={"manifest_yaml": manifest, "compose_yaml": compose},
    )
    assert r.status_code == 201, r.text


def _wait_backup(client: TestClient, backup_id: str, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/{backup_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed", "pruned"):
            return body
        time.sleep(0.02)
    raise AssertionError(f"Backup {backup_id} did not reach terminal state.")


def _wait_restore(client: TestClient, restore_id: str, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/restores/{restore_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError(f"Restore {restore_id} did not reach terminal state.")


def test_backups_auth_csrf_status_degraded_and_repo_init(tmp_path: Path) -> None:
    app, engine, sf, _settings, agent = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/backups/status").status_code == 401
            headers = _login(client)
            # Missing CSRF on mutations -> 403
            assert client.post("/api/v1/backups/repo/init", json={"confirm_init": True}).status_code == 403
            assert client.post("/api/v1/backups", json={"layer": "layer1"}).status_code == 403

            st_ok = client.get("/api/v1/backups/status")
            assert st_ok.status_code == 200
            assert st_ok.headers["cache-control"] == "no-store"
            assert st_ok.json()["agent_reachable"] is True

            agent.status_exc = AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR, detail="offline", retryable=True
            )
            st_down = client.get("/api/v1/backups/status")
            assert st_down.status_code == 200
            assert st_down.json()["agent_reachable"] is False

            assert client.post("/api/v1/backups/repo/init", headers=headers, json={"confirm_init": False}).status_code == 400
            init_r = client.post("/api/v1/backups/repo/init", headers=headers, json={"confirm_init": True})
            assert init_r.status_code == 200
            assert init_r.json()["initialized"] is True

            with sf() as db:
                actions = list(db.scalars(select(AuditEvent.action)).all())
                assert "backup.repo.initialized" in actions
    finally:
        reset_session_factory()
        engine.dispose()


def test_layer1_staging_quick_check_modes_and_cleanup_on_failure(tmp_path: Path) -> None:
    app, engine, _sf, settings, agent = _make_app(tmp_path, env="development")
    try:
        with TestClient(app) as client:
            headers = _login(client)
            r = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1"})
            assert r.status_code == 202
            bkp_id = r.json()["backups"][0]["id"]
            done = _wait_backup(client, bkp_id)
            assert done["status"] == "succeeded"
            assert agent.staged_checks[0]["quick_check"] == [("ok",)]
            assert agent.staged_checks[0]["manifest_exists"] is True
            assert agent.staged_checks[0]["dir_mode"] == 0o700
            assert agent.staged_checks[0]["db_mode"] == 0o600
            assert not (settings.backup_staging_dir / bkp_id).exists()

            # Staging dir cleaned up even when agent run_backup fails!
            agent.run_backup_exc = AgentUnavailableError(
                code=AgentErrorCode.INTERNAL_ERROR, detail="restic boom", retryable=True
            )
            r2 = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1"})
            bkp2_id = r2.json()["backups"][0]["id"]
            done2 = _wait_backup(client, bkp2_id)
            assert done2["status"] == "failed"
            assert not (settings.backup_staging_dir / bkp2_id).exists()

        # Prod modes 0750/0640 verified directly via _stage_layer1_snapshot.
        prod_settings = settings.model_copy(
            update={"env": "production", "cookie_secure": True, "backup_staging_dir": tmp_path / "prod_staging"}
        )
        staged = _stage_layer1_snapshot(prod_settings, backup_id="prod-b1", app_ids=["akira"])
        try:
            assert stat.S_IMODE(os.stat(staged).st_mode) == 0o750
            assert stat.S_IMODE(os.stat(staged / "hub.db").st_mode) == 0o640
            assert stat.S_IMODE(os.stat(staged / "manifest.json").st_mode) == 0o640
        finally:
            assert cleanup_stale_staging_dirs(prod_settings.backup_staging_dir) == 1
            assert not staged.exists()
    finally:
        reset_session_factory()
        engine.dispose()


def test_hook_approval_drift_fail_closed_revoke_and_full_backup_group(tmp_path: Path) -> None:
    app, engine, sf, _settings, agent = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            headers = _login(client)
            _register_app(client, headers, HOOK_MANIFEST, APP_COMPOSE)
            _register_app(client, headers, NO_HOOK_MANIFEST, NOVAK_COMPOSE)

            hooks = client.get("/api/v1/apps/akira/backup-hooks")
            assert hooks.status_code == 200
            sha = hooks.json()["pre_backup_hook"]["hook_spec_sha256"]
            assert hooks.json()["active_approval"] is None

            # Layer 2 without approval fails closed + emits backup.hook.denied!
            assert client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "akira"}).status_code == 409
            with sf() as db:
                assert db.scalars(select(AuditEvent).where(AuditEvent.action == "backup.hook.denied")).first() is not None

            # Wrong expected_sha256 -> 409
            assert (
                client.post(
                    "/api/v1/apps/akira/backup-hooks/approve",
                    headers=headers,
                    json={"expected_sha256": "0" * 64, "reason": "blind"},
                ).status_code
                == 409
            )

            # Matching SHA approves -> Layer 2 succeeds with hook_approval_id attached on insert!
            appr = client.post(
                "/api/v1/apps/akira/backup-hooks/approve",
                headers=headers,
                json={"expected_sha256": sha, "reason": "verified redis SAVE"},
            )
            assert appr.status_code == 201
            appr_id = appr.json()["id"]

            l2 = client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "akira"})
            assert l2.status_code == 202
            l2_id = l2.json()["backups"][0]["id"]
            l2_done = _wait_backup(client, l2_id)
            assert l2_done["status"] == "succeeded"
            assert l2_done["hook_approval_id"] == appr_id
            assert l2_done["hook_executed"] is True

            # Manifest edit causes drift -> Layer 2 fails closed, while 'full' still succeeds for Layer 1 & novak!
            with sf() as db:
                row = db.scalars(select(App).where(App.app_id == "akira")).one()
                row.manifest_yaml = HOOK_MANIFEST_DRIFTED
                db.commit()

            drift_view = client.get("/api/v1/apps/akira/backup-hooks").json()
            assert drift_view["drift_detected"] is True
            assert client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "akira"}).status_code == 409

            full_r = client.post("/api/v1/backups", headers=headers, json={"layer": "full"})
            assert full_r.status_code == 202
            gid = full_r.json()["group_id"]
            assert gid is not None
            items = full_r.json()["backups"]
            assert len(items) == 3  # layer1 + novak(queued) + akira(failed hook drift)
            for item in items:
                final = _wait_backup(client, item["id"])
                if final["app_id"] == "akira":
                    assert final["status"] == "failed"
                else:
                    assert final["status"] == "succeeded"

            # Revoke marks revoked_at without deleting row.
            del_r = client.delete(f"/api/v1/apps/akira/backup-hooks/{appr_id}", headers=headers)
            assert del_r.status_code == 204
            with sf() as db:
                a_row = db.get(AppBackupHookApproval, appr_id)
                assert a_row is not None and a_row.revoked_at is not None
    finally:
        reset_session_factory()
        engine.dispose()


def test_check_prune_restore_modes_safety_backup_and_system_status(tmp_path: Path) -> None:
    app, engine, sf, settings, agent = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            headers = _login(client)
            _register_app(client, headers, NO_HOOK_MANIFEST, NOVAK_COMPOSE)

            # Create succeeded Layer 1 and Layer 2 backups.
            l1_id = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1"}).json()["backups"][0]["id"]
            l1_done = _wait_backup(client, l1_id)
            l2_id = client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "novak"}).json()["backups"][0]["id"]
            l2_done = _wait_backup(client, l2_id)
            assert l1_done["status"] == "succeeded" and l2_done["status"] == "succeeded"

            # Route ordering: static paths never swallowed by /{backup_id}.
            for p in ("/api/v1/backups/status", "/api/v1/backups/restores", "/api/v1/backups/schedules"):
                assert client.get(p).status_code == 200

            # Check repo stamps last_verified_at.
            chk = client.post("/api/v1/backups/check", headers=headers, json={"read_data_subset": "none"})
            assert chk.status_code == 202
            time.sleep(0.15)
            st = client.get("/api/v1/backups/status").json()
            assert st["last_check_ok"] is True
            assert client.get(f"/api/v1/backups/{l1_id}").json()["last_verified_at"] is not None

            # Reject (layer1, live) and (layer2, stage).
            assert client.post(f"/api/v1/backups/{l1_id}/restore", headers=headers, json={"mode": "live", "reason": "bad"}).status_code == 400
            assert client.post(f"/api/v1/backups/{l2_id}/restore", headers=headers, json={"mode": "stage", "reason": "bad"}).status_code == 400

            # Layer 1 drill verifies PRAGMA integrity_check, deletes drill dir, stamps restore_verified_at.
            d_r = client.post(f"/api/v1/backups/{l1_id}/restore", headers=headers, json={"mode": "drill", "reason": "weekly drill"})
            assert d_r.status_code == 202
            d_done = _wait_restore(client, d_r.json()["id"])
            assert d_done["status"] == "succeeded"
            assert d_done["verification"]["integrity_check"] == "ok"
            assert not (settings.backup_restore_drill_dir / d_done["id"]).exists()
            assert client.get(f"/api/v1/backups/{l1_id}").json()["restore_verified_at"] is not None

            # Layer 1 stage keeps stage-<id> dir on disk.
            s_r = client.post(f"/api/v1/backups/{l1_id}/restore", headers=headers, json={"mode": "stage", "reason": "cutover"})
            s_done = _wait_restore(client, s_r.json()["id"])
            assert s_done["status"] == "succeeded"
            assert (settings.backup_restore_drill_dir / f"stage-{s_done['id']}").is_dir()

            # Layer 2 live requires typed confirmation + reserves pre_restore_safety + releases lock.
            assert client.post(f"/api/v1/backups/{l2_id}/restore", headers=headers, json={"mode": "live", "reason": "oops"}).status_code == 400
            agent.inspect_state = "running_healthy"
            live_r = client.post(
                f"/api/v1/backups/{l2_id}/restore",
                headers=headers,
                json={
                    "mode": "live",
                    "confirm_backup_id": l2_id,
                    "confirm_app_id": "novak",
                    "confirm_overwrite": True,
                    "stop_app_first": True,
                    "reason": "restore novak",
                },
            )
            assert live_r.status_code == 202
            assert live_r.json()["safety_backup_id"] is not None
            live_done = _wait_restore(client, live_r.json()["id"])
            assert live_done["status"] == "succeeded"
            assert agent.stop_calls == 1
            with sf() as db:
                assert db.scalars(select(AppOperationLock)).all() == []
                safety = db.get(Backup, live_done["safety_backup_id"])
                assert safety is not None and safety.trigger_type == BackupTriggerType.PRE_RESTORE_SAFETY.value

            # Prune rejects dry_run=False without confirm_prune.
            assert client.post("/api/v1/backups/prune", headers=headers, json={"dry_run": False, "confirm_prune": False}).status_code == 400

            # Prune rejects while a RestoreJob is queued/running.
            with sf() as db:
                admin_user = db.scalars(select(User)).one()
                fake_rst = RestoreJob(
                    id=str(uuid.uuid4()),
                    backup_id=l1_id,
                    mode="drill",
                    target_layer="layer1",
                    status=RestoreStatus.RUNNING.value,
                    reason="active",
                    requested_by_user_id=admin_user.id,
                )
                db.add(fake_rst)
                db.commit()
                fake_rst_id = fake_rst.id

            assert client.post("/api/v1/backups/prune", headers=headers, json={"dry_run": False, "confirm_prune": True}).status_code == 409
            assert reconcile_interrupted_jobs(sf) == (0, 1)
            with sf() as db:
                assert db.get(RestoreJob, fake_rst_id).status == RestoreStatus.FAILED.value  # type: ignore[union-attr]

            # Destructive prune sets status='pruned' AND pruned_at together and caches prune status.
            dry_pr = client.post("/api/v1/backups/prune", headers=headers, json={"dry_run": True})
            assert dry_pr.status_code == 202
            time.sleep(0.15)
            st_dry = client.get("/api/v1/backups/status").json()
            assert st_dry["last_prune_at"] is not None
            assert st_dry["last_prune_dry_run"] is True
            assert st_dry["last_prune_ok"] is True
            assert st_dry["last_prune_kept_count"] == 1
            assert st_dry["last_prune_removed_count"] == 0
            assert st_dry["last_prune_summary"] == "ok"

            agent.prune_removed_ids = [l1_done["restic_snapshot_id"]]
            pr = client.post("/api/v1/backups/prune", headers=headers, json={"dry_run": False, "confirm_prune": True})
            assert pr.status_code == 202
            time.sleep(0.15)
            pruned_row = client.get(f"/api/v1/backups/{l1_id}").json()
            assert pruned_row["status"] == "pruned" and pruned_row["pruned_at"] is not None
            st_real = client.get("/api/v1/backups/status").json()
            assert st_real["last_prune_dry_run"] is False
            assert st_real["last_prune_ok"] is True
            assert st_real["last_prune_removed_count"] == 1

            # Layer 2 live restore rejects when actual_state='failed' yet a container is still 'running'.
            # Uses real DockerInspector.inspect_stack() {"apps": [...]} payload shape!
            def _inspect_running_failed(_params: Any, **_kwargs: Any) -> dict[str, Any]:
                return {
                    "apps": [
                        {
                            "app_id": "novak",
                            "derived_actual_state": "failed",
                            "containers": [{"name": "web", "state": "running"}],
                        }
                    ]
                }

            agent.inspect_stack = _inspect_running_failed  # type: ignore[method-assign]
            blocked_live = client.post(
                f"/api/v1/backups/{l2_id}/restore",
                headers=headers,
                json={
                    "mode": "live",
                    "confirm_backup_id": l2_id,
                    "confirm_app_id": "novak",
                    "confirm_overwrite": True,
                    "stop_app_first": False,
                    "skip_safety_backup": True,
                    "reason": "should fail running container check",
                },
            )
            assert blocked_live.status_code == 202
            blocked_done = _wait_restore(client, blocked_live.json()["id"])
            assert blocked_done["status"] == "failed"
            assert "running" in (blocked_done["error_summary"] or "").lower()

            # Invalid manifest hook (sh -c whoami) fails Layer 2 backup with 409 AND emits backup.hook.denied.
            with sf() as db:
                bad_app = App(
                    app_id="badhk",
                    name="Bad Hook",
                    source_type="git",
                    source_url="https://github.com/example/bad.git",
                    source_ref="main",
                    manifest_version="1.0",
                    manifest_yaml=HOOK_MANIFEST.replace("id: akira", "id: badhk").replace(
                        "- redis-cli\n      - SAVE", "- sh\n      - -c\n      - whoami"
                    ),
                    compose_yaml=APP_COMPOSE,
                    desired_state="stopped",
                    actual_state="registered",
                )
                db.add(bad_app)
                db.commit()
            assert client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "badhk"}).status_code == 409
            with sf() as db:
                denied_ev = list(
                    db.scalars(
                        select(AuditEvent).where(
                            AuditEvent.action == "backup.hook.denied",
                            AuditEvent.target_id == "badhk",
                        )
                    ).all()
                )
                assert len(denied_ev) == 1
                assert json.loads(denied_ev[0].details_json)["reason"] == "hook_validation_failed"

            # GET /system/status includes cached SQLite backups summary without calling backup RPC!
            agent.backup_probe_called = False
            sys_st = client.get("/api/v1/system/status")
            assert sys_st.status_code == 200
            assert agent.backup_probe_called is False
            bkp_sum = sys_st.json()["backups"]
            assert bkp_sum["total_succeeded"] >= 1
            assert bkp_sum["scheduler_enabled"] is False
    finally:
        reset_session_factory()
        engine.dispose()


def test_backups_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.backups.service, hub.api.routes.backups, hub.cli.backup; "
        "assert 'docker' not in sys.modules, 'docker SDK leaked into control plane'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_offsite_s3_routes_idempotent_sync_auto_copy_and_restore_routing(tmp_path: Path) -> None:
    reset_session_factory()
    db_file = tmp_path / "offsite.db"
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    custody = tmp_path / "custody"
    custody.mkdir(mode=0o700)
    creds = custody / "s3.env"
    creds.write_text("AWS_ACCESS_KEY_ID=AKIAAPISECRET01\nAWS_SECRET_ACCESS_KEY=SuperSecretAPIKey!99\n", encoding="utf-8")
    os.chmod(creds, 0o600)

    settings = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
            "HUB_RESTIC_REPOSITORY": str(tmp_path / "repo"),
            "HUB_RESTIC_PASSWORD_FILE": str(custody / "restic_pw"),
            "HUB_BACKUP_STAGING_DIR": str(tmp_path / "staging"),
            "HUB_BACKUP_RESTORE_DRILL_DIR": str(tmp_path / "drill"),
            "HUB_S3_OFFSITE_ENABLED": "true",
            "HUB_S3_ENDPOINT_URL": "https://s3.example.invalid",
            "HUB_S3_BUCKET": "lovshik-hub-offsite",
            "HUB_S3_CREDENTIALS_FILE": str(creds),
            "HUB_S3_AUTO_COPY": "true",
        }
    )

    class _OffsiteFakeAgent(_FakeBackupAgent):
        def __init__(self, s: Settings) -> None:
            super().__init__(s)
            self.sync_calls: list[Any] = []
            self.restore_backends: list[str] = []
            self.sync_exc: Exception | None = None
            self.copied_pairs: list[dict[str, str]] = []
            self.sync_skipped = 0

        def get_backup_repo_status(self, **_kwargs: Any) -> dict[str, Any]:
            base = super().get_backup_repo_status(**_kwargs)
            base["offsite"] = {
                "enabled": True,
                "credentials_custody_ok": True,
                "credentials_custody_error": None,
                "repo_initialized": True,
                "endpoint_host": "s3.example.invalid",
            }
            return base

        def init_backup_repo(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
            self.init_calls += 1
            return {
                "backend": params.repo_backend,
                "initialized": True,
                "already_initialized": False,
                "restic_version": "0.16.4",
            }

        def sync_backup_offsite(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
            self.sync_calls.append(params)
            if self.sync_exc is not None:
                raise self.sync_exc
            return {
                "copied": list(self.copied_pairs),
                "copied_count": len(self.copied_pairs),
                "skipped_count": self.sync_skipped,
                "duration_ms": 25,
                "output_excerpt": "sync complete",
            }

        def restore_backup(self, params: Any, **_kwargs: Any) -> dict[str, Any]:
            self.restore_backends.append(params.repo_backend)
            if params.target_layer == "layer1":
                d = self.settings.backup_restore_drill_dir / params.restore_job_id
                d.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(d / "hub.db"))
                conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY);")
                conn.commit()
                conn.close()
                (d / "manifest.json").write_text("{}", encoding="utf-8")
                return {"mode": params.mode, "target_layer": "layer1", "restored_rel_dir": params.restore_job_id}
            return {"mode": params.mode, "target_layer": "layer2", "tar_validated": True}

        def check_backup_repo(self, _params: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"ok": True, "errors_found": False, "summary_excerpt": "ok"}

    agent = _OffsiteFakeAgent(settings)
    app = create_app(settings, session_factory=sf)
    app.state.agent_client = agent

    def _wait_idle() -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = client.get("/api/v1/backups/status").json()
            if not st["offsite_sync_running"]:
                return
            time.sleep(0.02)

    try:
        with TestClient(app, base_url="https://testserver") as client:
            # Unauthenticated rejected with 401 (static /offsite/* NOT swallowed by /{backup_id}).
            anon = TestClient(app, base_url="https://testserver")
            for path in ("/api/v1/backups/offsite/init", "/api/v1/backups/offsite/sync", "/api/v1/backups/offsite/check", "/api/v1/backups/offsite/prune"):
                assert anon.post(path, json={}).status_code == 401

            login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPassword!2026"})
            assert login.status_code == 200
            headers = {"X-CSRF-Token": login.json()["csrf_token"]}

            # Missing CSRF -> 403.
            assert client.post("/api/v1/backups/offsite/init", json={"confirm_init": True}).status_code == 403
            assert client.post("/api/v1/backups/offsite/sync", json={}).status_code == 403

            # Confirm false -> 400.
            assert client.post("/api/v1/backups/offsite/init", headers=headers, json={"confirm_init": False}).status_code == 400
            r_init = client.post("/api/v1/backups/offsite/init", headers=headers, json={"confirm_init": True})
            assert r_init.status_code == 200 and r_init.json()["backend"] == "s3"

            # Seed succeeded + failed local backups.
            with sf() as db:
                ok_row = Backup(
                    id=str(uuid.uuid4()),
                    layer=BackupLayer.LAYER1.value,
                    trigger_type=BackupTriggerType.MANUAL.value,
                    repo_backend="local",
                    restic_snapshot_id="aaaabbbb11112222",
                    status=BackupStatus.SUCCEEDED.value,
                    size_bytes=1024,
                    files_count=3,
                    included_targets_json=json.dumps(["staged/hub.db"]),
                    tags_json=json.dumps(["layer1"]),
                )
                fail_row = Backup(
                    id=str(uuid.uuid4()),
                    layer=BackupLayer.LAYER1.value,
                    trigger_type=BackupTriggerType.MANUAL.value,
                    repo_backend="local",
                    restic_snapshot_id="ccccdddd33334444",
                    status=BackupStatus.FAILED.value,
                )
                db.add_all([ok_row, fail_row])
                db.commit()

            # Reject copying failed snapshot explicitly.
            assert client.post("/api/v1/backups/offsite/sync", headers=headers, json={"snapshot_ids": ["ccccdddd33334444"]}).status_code == 409

            # Sync copies succeeded local snapshot -> inserts single S3 row.
            agent.copied_pairs = [{"source_snapshot_id": "aaaabbbb11112222", "target_snapshot_id": "eeeeffff55556666"}]
            agent.sync_skipped = 0
            r_sync1 = client.post("/api/v1/backups/offsite/sync", headers=headers, json={})
            assert r_sync1.status_code == 202
            _wait_idle()
            st1 = client.get("/api/v1/backups/status").json()
            assert st1["offsite"]["repo_initialized"] is True
            assert st1["last_offsite_sync_ok"] is True
            assert st1["last_offsite_copied_count"] == 1
            assert st1["last_offsite_skipped_count"] == 0
            assert agent.sync_calls[-1].snapshot_ids == ["aaaabbbb11112222"]

            # Repeat sync returns skipped_count with zero IntegrityError and no duplicate S3 row!
            agent.sync_skipped = 1
            r_sync2 = client.post("/api/v1/backups/offsite/sync", headers=headers, json={"snapshot_ids": ["aaaabbbb11112222"]})
            assert r_sync2.status_code == 202
            _wait_idle()
            st2 = client.get("/api/v1/backups/status").json()
            assert st2["last_offsite_copied_count"] == 0
            assert st2["last_offsite_skipped_count"] == 2  # 1 agent skipped + 1 DB dedup skipped

            s3_list = client.get("/api/v1/backups", params={"repo_backend": "s3"})
            assert s3_list.status_code == 200
            assert len(s3_list.json()["items"]) == 1
            s3_item = s3_list.json()["items"][0]
            assert s3_item["repo_backend"] == "s3"
            assert "offsite-copy" in s3_item["tags"]

            # Restore from S3 backup passes repo_backend="s3" to agent.
            r_rst = client.post(
                f"/api/v1/backups/{s3_item['id']}/restore",
                headers=headers,
                json={"mode": "drill", "reason": "s3 drill test"},
            )
            assert r_rst.status_code == 202
            rst_id = r_rst.json()["id"]
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                rj = client.get(f"/api/v1/backups/restores/{rst_id}").json()
                if rj["status"] in ("succeeded", "failed"):
                    break
                time.sleep(0.02)
            assert agent.restore_backends == ["s3"]

            # auto_copy failure after local backup leaves local backup status == succeeded!
            agent.sync_exc = AgentUnavailableError(code=AgentErrorCode.INTERNAL_ERROR, detail="s3 down")
            r_bkp = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1", "reason": "auto-copy fail test"})
            assert r_bkp.status_code == 202
            local_bkp_id = r_bkp.json()["backups"][0]["id"]
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = client.get(f"/api/v1/backups/{local_bkp_id}").json()
                if cur["status"] in ("succeeded", "failed") and not client.get("/api/v1/backups/status").json()["offsite_sync_running"]:
                    break
                time.sleep(0.02)
            assert client.get(f"/api/v1/backups/{local_bkp_id}").json()["status"] == "succeeded"

            # Zero AWS credentials leaked into DB, audit, or status API response.
            raw_status = json.dumps(client.get("/api/v1/backups/status").json())
            assert "AKIAAPISECRET01" not in raw_status
            assert "SuperSecretAPIKey!99" not in raw_status
            with sf() as db:
                all_audit = " ".join(ev.details_json for ev in db.scalars(select(AuditEvent)).all())
                assert "AKIAAPISECRET01" not in all_audit
                assert "SuperSecretAPIKey!99" not in all_audit
    finally:
        reset_session_factory()
        engine.dispose()
