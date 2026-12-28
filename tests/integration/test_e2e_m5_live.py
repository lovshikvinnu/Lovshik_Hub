"""Opt-in full-stack live M5 E2E verification (Docker + native apt restic + SOPS/age + SPA).

Run with:
    HUB_RUN_DOCKER_TESTS=1 .venv/bin/pytest --basetemp=/tmp/pytest-m5-t4-live tests/integration/test_e2e_m5_live.py -v
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from hub.agent.backup import BackupManager, LocalResticRepository
from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider
from hub.agent.server import AgentServer, AgentServerConfig
from hub.agent.telemetry import TelemetryCollector
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.cli.backup import run_backup_restore_control_plane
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
from hub.db.models.backup import Backup, RestoreJob

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker/Restic/SOPS opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
RESTIC_PW_SECRET = "SuperE2EResticPass!99"
APP_SOPS_SECRET = "M5$Restic!Secret#99"
ADMIN_PASS = "CorrectHorseBatteryStaple!2026"

M5_COMPOSE = """
services:
  web:
    build: .
    environment:
      - APP_SECRET=${APP_SECRET}
    volumes:
      - m5e2e_data:/data
    healthcheck:
      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:8000/health || exit 1"]
      interval: 2s
      timeout: 1s
      retries: 10
      start_period: 1s
volumes:
  m5e2e_data:
"""

M5_MANIFEST_TMPL = """
schema_version: "1.0"
app:
  id: m5e2e
  name: M5 E2E App
  source:
    type: git
    repository_url: https://github.com/example/m5e2e.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 128
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 5
  timeout_seconds: 2
  retries: 10
  start_period_seconds: 1
env:
  required_secrets:
    - name: APP_SECRET
      description: E2E secret
storage:
  - volume: m5e2e_data
    mount_path: /data
    backup: true
backup:
  strategy: hook_plus_volume
  pre_backup_hook:
    service: web
    command:
      - sqlite3
      - /data/app.db
      - ".backup /data/app.db.bak"
"""

M5_MANIFEST_DRIFTED = M5_MANIFEST_TMPL.replace("/data/app.db.bak", "/data/app.db.bak2")


class _LocalGitAdapter:
    """Minimal test-only Git checkout adapter reading a local git repo commit."""

    def __init__(self, src_repo: Path, sha: str) -> None:
        self._src_repo = src_repo
        self._sha = sha

    def checkout(self, *, app_id: str, source_url: str, source_ref: str, pinned_revision: str | None = None):
        del source_url, source_ref
        target = self._projects_root / app_id
        if target.exists():
            shutil.rmtree(target)
        subprocess.run(["git", "clone", str(self._src_repo), str(target)], check=True, capture_output=True)
        rev = pinned_revision or self._sha
        subprocess.run(["git", "-C", str(target), "checkout", "--detach", rev], check=True, capture_output=True)
        return target, rev


def _wait_backup(client: TestClient, backup_id: str, timeout_s: float = 120.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/{backup_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed", "pruned"):
            return body
        time.sleep(0.25)
    raise AssertionError(f"Backup {backup_id} timed out.")


def _wait_restore(client: TestClient, restore_id: str, timeout_s: float = 120.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/restores/{restore_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.25)
    raise AssertionError(f"Restore {restore_id} timed out.")


def _wait_status_advance(
    client: TestClient,
    *,
    running_key: str,
    ts_key: str,
    previous_ts: str | None,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get("/api/v1/backups/status")
        assert r.status_code == 200
        st = r.json()
        cur_ts = st.get(ts_key)
        if not st.get(running_key) and cur_ts is not None and cur_ts != previous_ts:
            return st
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {ts_key} to advance past {previous_ts!r}.")


def _assert_no_leaks(payload: Any) -> None:
    text = json.dumps(payload, default=str) if not isinstance(payload, str) else payload
    assert RESTIC_PW_SECRET not in text, "Restic password leaked!"
    assert APP_SOPS_SECRET not in text, "SOPS app secret leaked!"
    assert "AGE-SECRET-KEY-" not in text, "age private key leaked!"


def _cleanup_m5e2e_docker() -> None:
    for label in ("lovshik.hub.app_id=m5e2e", "lovshik.hub.ephemeral_backup=true"):
        ids = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label={label}"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, check=False)
    vols = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", "label=lovshik.hub.app_id=m5e2e"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if vols:
        subprocess.run(["docker", "volume", "rm", "-f", *vols], capture_output=True, check=False)
    nets = subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", "label=lovshik.hub.app_id=m5e2e"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if nets:
        subprocess.run(["docker", "network", "rm", *nets], capture_output=True, check=False)
    imgs = subprocess.run(
        ["docker", "images", "-q", "--filter", "reference=lovshik-hub/m5e2e/*"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if imgs:
        subprocess.run(["docker", "rmi", "-f", *set(imgs)], capture_output=True, check=False)


def test_e2e_m5_live_full_stack(tmp_path: Path) -> None:
    assert shutil.which("restic"), "Native apt restic is required for M5 live E2E (sudo apt install -y restic)."
    dist_dir = REPO_ROOT / "frontend" / "dist"
    assert (dist_dir / "index.html").is_file(), "Build frontend/dist first (cd frontend && npm run build)."

    # Isolated temp layout (never touches ~/.lovshik-hub/).
    db_file = tmp_path / "hub.db"
    db_url = f"sqlite:///{db_file}"
    projects_root = tmp_path / "projects"
    runtime_dir = tmp_path / "runtime"
    git_keys_dir = tmp_path / "git_keys"
    sock_dir = tmp_path / "sock"
    cfg_dir = tmp_path / "config"
    secrets_dir = cfg_dir / "secrets"
    caddy_dir = cfg_dir / "caddy"
    staging_dir = tmp_path / "staging"
    drill_dir = tmp_path / "drills"
    restic_repo = tmp_path / "restic-repo"
    age_dir = tmp_path / "age-custody"
    pw_dir = tmp_path / "restic-custody"
    for d, mode in (
        (projects_root, 0o700),
        (runtime_dir, 0o700),
        (git_keys_dir, 0o700),
        (sock_dir, 0o700),
        (secrets_dir, 0o750),
        (caddy_dir, 0o750),
        (age_dir, 0o700),
        (pw_dir, 0o700),
    ):
        d.mkdir(parents=True, mode=mode, exist_ok=True)
        os.chmod(d, mode)

    age_key = age_dir / "keys.txt"
    subprocess.run(["age-keygen", "-o", str(age_key)], check=True, capture_output=True)
    os.chmod(age_key, 0o600)
    recipient = subprocess.run(["age-keygen", "-y", str(age_key)], check=True, capture_output=True, text=True).stdout.strip()

    pw_file = pw_dir / "password"
    pw_file.write_text(RESTIC_PW_SECRET, encoding="utf-8")
    os.chmod(pw_file, 0o600)

    # Local git repo with tiny sqlite3 + busybox healthcheck app.
    src_repo = tmp_path / "m5e2e-git"
    src_repo.mkdir()
    (src_repo / "compose.yaml").write_text(M5_COMPOSE, encoding="utf-8")
    (src_repo / "init.sql").write_text(
        "CREATE TABLE IF NOT EXISTS items(k TEXT PRIMARY KEY, v TEXT);\n"
        "INSERT OR REPLACE INTO items VALUES ('seed', 'm5-ok');\n",
        encoding="utf-8",
    )
    (src_repo / "Dockerfile").write_text(
        "FROM alpine:3.20\n"
        "RUN apk add --no-cache sqlite busybox-extras\n"
        "COPY init.sql /init.sql\n"
        "RUN mkdir -p /www /data && printf 'ok' > /www/health\n"
        'CMD ["sh", "-c", "sqlite3 /data/app.db < /init.sql && exec httpd -f -p 8000 -h /www"]\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "init", str(src_repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src_repo), "config", "user.email", "e2e@example.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src_repo), "config", "user.name", "E2E"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src_repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src_repo), "commit", "-m", "v1"], check=True, capture_output=True)
    sha = subprocess.run(["git", "-C", str(src_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password=ADMIN_PASS)
        db.commit()

    sock_path = sock_dir / "agent.sock"
    settings = Settings(
        env="development",
        database_url=db_url,
        projects_root=projects_root,
        cookie_secure=False,
        agent_socket_path=sock_path,
        agent_runtime_dir=runtime_dir,
        caddy_base_config_path=caddy_dir / "Caddyfile",
        caddy_snippets_dir=caddy_dir,
        sops_age_key_file=age_key,
        sops_age_recipients=(recipient,),
        sops_secrets_dir=secrets_dir,
        serve_ui=True,
        ui_dist_dir=dist_dir,
        restic_repository=restic_repo,
        restic_password_file=pw_file,
        backup_staging_dir=staging_dir,
        backup_restore_drill_dir=drill_dir,
        deploy_health_timeout_max_s=60,
    )

    secret_lock = PerAppSecretLock()
    sops_provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=age_key,
        age_recipients=(recipient,),
        secret_lock=secret_lock,
    )
    redactor = LineLogRedactor()
    inspector = DockerInspector()
    backup_mgr = BackupManager(
        backend=LocalResticRepository(restic_repo),
        password_file=pw_file,
        staging_dir=staging_dir,
        restore_drill_dir=drill_dir,
        config_dir=cfg_dir,
        agent_runtime_dir=runtime_dir,
        forbidden_key_roots=(REPO_ROOT, cfg_dir, restic_repo, staging_dir, drill_dir, runtime_dir),
        env="development",
        secret_provider=sops_provider,
        log_redactor=redactor,
    )
    git_adapter = _LocalGitAdapter(src_repo, sha)
    git_adapter._projects_root = projects_root  # type: ignore[attr-defined]
    stack_mgr = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=git_keys_dir,
        git_source=git_adapter,  # type: ignore[arg-type]
        secret_provider=sops_provider,
        secret_lock=secret_lock,
        log_redactor=redactor,
        inspector=inspector,
        default_memory_mb=settings.default_memory_mb,
        max_memory_mb=settings.max_memory_mb,
        default_cpus=settings.default_cpus,
        max_cpus=settings.max_cpus,
        default_pids_limit=settings.default_pids_limit,
        max_pids_limit=settings.max_pids_limit,
        allow_container_swap=settings.allow_container_swap,
    )
    telemetry = TelemetryCollector(
        data_dir=tmp_path,
        projects_root=projects_root,
        inspector=inspector,
    )
    agent_server = AgentServer(
        AgentServerConfig(
            socket_path=sock_path,
            runtime_dir=runtime_dir,
            env="development",
            allowed_peer_uids=frozenset({os.getuid()}),
        ),
        inspector=inspector,
        stack_manager=stack_mgr,
        secret_provider=sops_provider,
        telemetry_collector=telemetry,
        backup_manager=backup_mgr,
    )
    server_thread = threading.Thread(target=agent_server.serve_forever, daemon=True)
    server_thread.start()

    try:
        for _ in range(100):
            if sock_path.exists():
                break
            time.sleep(0.05)

        app = create_app(settings, session_factory=sf)
        with TestClient(app, base_url="http://testserver") as client:
            # 1. SPA route served unauthenticated; API denied
            assert client.get("/backups").status_code == 200
            assert client.get("/api/v1/backups/status").status_code == 401

            # 2. Login + CSRF recovery
            login = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASS})
            assert login.status_code == 200
            me = client.get("/api/v1/auth/me")
            headers = {"X-CSRF-Token": me.json()["csrf_token"]}

            # 3. Uninitialized status -> init repo
            st0 = client.get("/api/v1/backups/status").json()
            assert st0["restic_available"] is True and st0["password_custody_ok"] is True
            assert st0["repo_initialized"] is False
            init_r = client.post("/api/v1/backups/repo/init", headers=headers, json={"confirm_init": True})
            assert init_r.status_code == 200 and init_r.json()["initialized"] is True

            # 4. Register, upsert SOPS secret, deploy m5e2e
            reg_r = client.post("/api/v1/apps", headers=headers, json={"manifest_yaml": M5_MANIFEST_TMPL, "compose_yaml": M5_COMPOSE})
            assert reg_r.status_code == 201, reg_r.text
            sec_r = client.put("/api/v1/apps/m5e2e/secrets", headers=headers, json={"secrets": {"APP_SECRET": APP_SOPS_SECRET}, "reason": "e2e"})
            assert sec_r.status_code == 200, sec_r.text
            dep = client.post("/api/v1/apps/m5e2e/deploy", headers=headers)
            assert dep.status_code == 202
            dep_id = dep.json()["deployment_id"]
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                d = client.get(f"/api/v1/deployments/{dep_id}").json()
                if d["status"] in ("succeeded", "failed"):
                    assert d["status"] == "succeeded", d
                    break
                time.sleep(0.5)
            else:
                raise AssertionError(f"Deployment {dep_id} timed out.")

            # 5. Layer 1 backup (staging cleaned up, keys excluded)
            l1_id = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1"}).json()["backups"][0]["id"]
            l1 = _wait_backup(client, l1_id)
            assert l1["status"] == "succeeded", l1
            assert not (staging_dir / l1_id).exists()
            ls_env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
                "RESTIC_REPOSITORY": str(restic_repo),
                "RESTIC_PASSWORD_FILE": str(pw_file),
            }
            ls_res = subprocess.run(
                ["restic", "ls", l1["restic_snapshot_id"]],
                env=ls_env,
                capture_output=True,
                text=True,
                check=True,
            )
            ls_out = ls_res.stdout
            assert "hub.db" in ls_out
            assert "manifest.json" in ls_out
            assert "m5e2e.enc.yaml" in ls_out
            assert "keys.txt" not in ls_out
            assert "/password" not in ls_out

            # 6. Layer 2 blocked before approval -> approve -> succeeds
            assert client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "m5e2e"}).status_code == 409
            sha_hook = client.get("/api/v1/apps/m5e2e/backup-hooks").json()["pre_backup_hook"]["hook_spec_sha256"]
            assert client.post("/api/v1/apps/m5e2e/backup-hooks/approve", headers=headers, json={"expected_sha256": sha_hook, "reason": "e2e approve"}).status_code == 201
            l2_id = client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "m5e2e"}).json()["backups"][0]["id"]
            l2 = _wait_backup(client, l2_id)
            assert l2["status"] == "succeeded" and l2["hook_executed"] is True and l2["hook_exit_code"] == 0, l2

            # 7. Drift detection & fail-closed
            with sf() as db:
                row = db.scalars(select(App).where(App.app_id == "m5e2e")).one()
                row.manifest_yaml = M5_MANIFEST_DRIFTED
                db.commit()
            assert client.get("/api/v1/apps/m5e2e/backup-hooks").json()["drift_detected"] is True
            assert client.post("/api/v1/backups", headers=headers, json={"layer": "layer2", "app_id": "m5e2e"}).status_code == 409
            with sf() as db:
                row = db.scalars(select(App).where(App.app_id == "m5e2e")).one()
                row.manifest_yaml = M5_MANIFEST_TMPL
                db.commit()

            # 8. Check repo & drills & stage + offline DR cutover into isolated dir
            prev_check_ts = client.get("/api/v1/backups/status").json().get("last_check_at")
            assert client.post("/api/v1/backups/check", headers=headers, json={"read_data_subset": "all"}).status_code == 202
            chk_st = _wait_status_advance(
                client,
                running_key="check_running",
                ts_key="last_check_at",
                previous_ts=prev_check_ts,
            )
            assert chk_st["last_check_ok"] is True, chk_st

            l1_drill = _wait_restore(client, client.post(f"/api/v1/backups/{l1_id}/restore", headers=headers, json={"mode": "drill", "reason": "e2e"}).json()["id"])
            assert l1_drill["status"] == "succeeded" and l1_drill["verification"]["integrity_check"] == "ok"
            assert not (drill_dir / l1_drill["id"]).exists()

            l2_drill = _wait_restore(client, client.post(f"/api/v1/backups/{l2_id}/restore", headers=headers, json={"mode": "drill", "reason": "e2e"}).json()["id"])
            assert l2_drill["status"] == "succeeded" and l2_drill["verification"]["tar_validated"] is True

            l1_stage = _wait_restore(client, client.post(f"/api/v1/backups/{l1_id}/restore", headers=headers, json={"mode": "stage", "reason": "e2e"}).json()["id"])
            assert l1_stage["status"] == "succeeded"
            dr_settings = settings.model_copy(update={"database_url": f"sqlite:///{tmp_path / 'dr_target' / 'hub.db'}"})
            assert run_backup_restore_control_plane(
                stage_id=f"stage-{l1_stage['id']}",
                confirm="hub-control-plane",
                stopped_hub_api=True,
                settings=dr_settings,
                config_dir=tmp_path / "dr_config",
            ) == 0
            assert pw_file.read_text(encoding="utf-8") == RESTIC_PW_SECRET
            assert "AGE-SECRET-KEY-" in age_key.read_text(encoding="utf-8")

            # 9. Mutate/corrupt volume data -> Layer 2 live restore -> verify original SQLite data + .bak recovered!
            running_cids = subprocess.run(
                ["docker", "ps", "-q", "--filter", "label=lovshik.hub.app_id=m5e2e"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()
            assert len(running_cids) == 1, f"Expected 1 running m5e2e container, got {running_cids}"
            subprocess.run(
                [
                    "docker",
                    "exec",
                    running_cids[0],
                    "sh",
                    "-c",
                    "rm -f /data/app.db.bak && sqlite3 /data/app.db \"DELETE FROM items; INSERT INTO items VALUES ('seed', 'corrupted');\"",
                ],
                check=True,
                capture_output=True,
            )

            l2_live = _wait_restore(
                client,
                client.post(
                    f"/api/v1/backups/{l2_id}/restore",
                    headers=headers,
                    json={
                        "mode": "live",
                        "confirm_backup_id": l2_id,
                        "confirm_app_id": "m5e2e",
                        "confirm_overwrite": True,
                        "stop_app_first": True,
                        "reason": "e2e live restore",
                    },
                ).json()["id"],
            )
            assert l2_live["status"] == "succeeded" and l2_live["safety_backup_id"] is not None, l2_live

            # Inspect restored volume using a read-only ephemeral --network none container.
            restored_vols = subprocess.run(
                ["docker", "volume", "ls", "-q", "--filter", "label=lovshik.hub.app_id=m5e2e"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()
            assert len(restored_vols) == 1, f"Expected 1 m5e2e volume, got {restored_vols}"
            img_tag = subprocess.run(
                ["docker", "images", "-q", "--filter", "reference=lovshik-hub/m5e2e/*"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()[0]
            verify_out = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "-v",
                    f"{restored_vols[0]}:/data:ro",
                    img_tag,
                    "sh",
                    "-c",
                    "test -f /data/app.db.bak && sqlite3 /data/app.db.bak \"SELECT v FROM items WHERE k='seed';\"",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            assert verify_out == "m5-ok", f"Unexpected restored DB value: {verify_out!r}"

            # 10. Prune dry-run + live destructive prune
            prev_prune_ts = client.get("/api/v1/backups/status").json().get("last_prune_at")
            assert client.post("/api/v1/backups/prune", headers=headers, json={"dry_run": True}).status_code == 202
            pr_dry_st = _wait_status_advance(
                client,
                running_key="prune_running",
                ts_key="last_prune_at",
                previous_ts=prev_prune_ts,
            )
            assert pr_dry_st["last_prune_dry_run"] is True and pr_dry_st["last_prune_ok"] is True, pr_dry_st

            assert (
                client.post(
                    "/api/v1/backups/prune",
                    headers=headers,
                    json={
                        "keep_last": 1,
                        "keep_daily": 0,
                        "keep_weekly": 0,
                        "keep_monthly": 0,
                        "dry_run": False,
                        "confirm_prune": True,
                        "tags": ["layer2", "app:m5e2e"],
                        "reason": "e2e prune",
                    },
                ).status_code
                == 202
            )
            pr_live_st = _wait_status_advance(
                client,
                running_key="prune_running",
                ts_key="last_prune_at",
                previous_ts=pr_dry_st["last_prune_at"],
            )
            assert pr_live_st["last_prune_dry_run"] is False and pr_live_st["last_prune_ok"] is True

            # 11. Zero-leakage audit
            with sf() as db:
                _assert_no_leaks([e.details_json for e in db.scalars(select(AuditEvent)).all()])
                _assert_no_leaks([(b.error_summary, b.tags_json, b.included_targets_json) for b in db.scalars(select(Backup)).all()])
                _assert_no_leaks([(r.error_summary, r.verification_json) for r in db.scalars(select(RestoreJob)).all()])
                assert db.scalars(select(AppOperationLock)).all() == []
            _assert_no_leaks(client.get("/api/v1/backups/status").json())
            _assert_no_leaks(client.get("/api/v1/backups").json())
    finally:
        agent_server.request_stop()
        server_thread.join(timeout=5.0)
        reset_session_factory()
        engine.dispose()
        _cleanup_m5e2e_docker()
