"""Opt-in live S3-compatible offsite backup integration test (Docker + real restic 0.16.4).

Uses ``chrislusf/seaweedfs:latest`` as a disposable local S3-compatible server
(``quay.io/minio/minio:latest`` returned 401 Unauthorized and ``minio/minio:latest``
returned pull access denied on unauthenticated Docker hosts).

Run with:
    HUB_RUN_S3_TESTS=1 .venv/bin/pytest --basetemp=/tmp/pytest-m7-t4-s3 tests/integration/test_s3_offsite_live.py -v
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from hub.agent.backup import BackupManager, LocalResticRepository, S3ResticRepository
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.server import AgentServer, AgentServerConfig
from hub.app import create_app
from hub.auth.service import bootstrap_admin
from hub.config.settings import Settings
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_S3_TESTS") != "1",
    reason="Live S3 opt-in (set HUB_RUN_S3_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
S3_IMAGE = os.environ.get("HUB_S3_TEST_IMAGE", "chrislusf/seaweedfs:latest")
TEST_LABEL = "lovshik.hub.test"
TEST_LABEL_VAL = "m7s3"
TEST_BUCKET = "lovshik-m7-test"
ADMIN_PASS = "CorrectHorseBatteryStaple!2026"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_s3_ready(endpoint_url: str, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{endpoint_url}/", timeout=1.5) as resp:
                if resp.status in (200, 403):
                    return
        except HTTPError as exc:
            if exc.code in (200, 403):
                return
        except (URLError, OSError):
            pass
        time.sleep(0.25)
    raise AssertionError(f"S3 endpoint {endpoint_url} did not become ready within {timeout_s}s.")


def _wait_offsite_idle(client: TestClient, *, flag: str, timeout_s: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get("/api/v1/backups/status")
        assert r.status_code == 200
        body = r.json()
        if not body["offsite"][flag] and not body["repo_busy"]:
            return body
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for offsite.{flag} to become False.")


def _wait_backup_terminal(client: TestClient, backup_id: str, timeout_s: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/{backup_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed", "pruned"):
            return body
        time.sleep(0.25)
    raise AssertionError(f"Backup {backup_id} did not reach terminal state.")


def _wait_restore_terminal(client: TestClient, restore_id: str, timeout_s: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/backups/restores/{restore_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.25)
    raise AssertionError(f"Restore {restore_id} did not reach terminal state.")


def test_s3_offsite_live_roundtrip_and_direct_dr_drill(tmp_path: Path) -> None:
    import docker

    assert shutil.which("restic") is not None, "Native restic binary must be installed."

    access_key = f"M7AK{secrets.token_hex(8).upper()}"
    secret_key = f"M7SK{secrets.token_hex(16)}"
    restic_pw = f"M7ResticPW!{secrets.token_hex(12)}"

    s3_config = {
        "identities": [
            {
                "name": "lovshik-m7-admin",
                "credentials": [{"accessKey": access_key, "secretKey": secret_key}],
                "actions": ["Admin", "Read", "List", "Tagging", "Write"],
            }
        ]
    }
    port = _find_free_port()
    endpoint_url = f"http://127.0.0.1:{port}"

    docker_client = docker.from_env(timeout=30)
    container: Any = None
    server: AgentServer | None = None
    server_thread: threading.Thread | None = None
    engine: Any = None

    try:
        container = docker_client.containers.run(
            S3_IMAGE,
            entrypoint=["sh", "-c"],
            command=[
                "printf '%s' \"$S3_CFG\" > /tmp/s3.json && exec weed server -dir=/data -ip.bind=0.0.0.0 -s3 -s3.ip.bind=0.0.0.0 -s3.port=8333 -s3.config=/tmp/s3.json",
            ],
            environment={"S3_CFG": json.dumps(s3_config)},
            ports={"8333/tcp": ("127.0.0.1", port)},
            labels={TEST_LABEL: TEST_LABEL_VAL},
            detach=True,
        )
        try:
            _wait_s3_ready(endpoint_url, timeout_s=30.0)
        except AssertionError as exc:
            logs = container.logs(tail=50).decode("utf-8", errors="replace")
            raise AssertionError(f"{exc}\nContainer logs:\n{logs}") from exc

        # Wait for master+filer+S3 readiness and create bucket via weed shell.
        mk_deadline = time.monotonic() + 20.0
        last_mk_out = ""
        while time.monotonic() < mk_deadline:
            mk_res = container.exec_run(
                ["sh", "-c", f"echo 's3.bucket.create -name {TEST_BUCKET}' | weed shell"],
                stdout=True,
                stderr=True,
            )
            last_mk_out = mk_res.output.decode("utf-8", errors="replace")
            if mk_res.exit_code == 0 and "error" not in last_mk_out.lower():
                break
            time.sleep(0.5)
        else:
            raise AssertionError(f"Failed to create bucket {TEST_BUCKET}: {last_mk_out}")

        # Isolated host paths (keys strictly outside forbidden roots).
        custody_dir = tmp_path / "custody"
        custody_dir.mkdir(mode=0o700)
        pw_file = custody_dir / "restic_password"
        pw_file.write_text(restic_pw, encoding="utf-8")
        os.chmod(pw_file, 0o600)
        creds_file = custody_dir / "s3.env"
        creds_file.write_text(
            f"AWS_ACCESS_KEY_ID={access_key}\nAWS_SECRET_ACCESS_KEY={secret_key}\nAWS_DEFAULT_REGION=us-east-1\n",
            encoding="utf-8",
        )
        os.chmod(creds_file, 0o600)

        state_dir = tmp_path / "state"
        local_repo = state_dir / "restic-repo"
        staging_dir = state_dir / "staging"
        drill_dir = state_dir / "restore-drills"
        runtime_dir = state_dir / "agent"
        projects_root = state_dir / "projects"
        cfg_dir = tmp_path / "config"
        for d in (staging_dir, drill_dir, projects_root, cfg_dir / "caddy", cfg_dir / "secrets"):
            d.mkdir(parents=True, mode=0o700)
        (cfg_dir / "caddy" / "Caddyfile").write_text("{}\n", encoding="utf-8")
        (cfg_dir / "secrets" / "sample.enc.yaml").write_text("sops: {}\n", encoding="utf-8")

        sock_dir = tmp_path / "run"
        sock_dir.mkdir(mode=0o700)
        sock_path = sock_dir / "agent.sock"

        db_file = state_dir / "hub.db"
        db_url = f"sqlite:///{db_file}"
        alembic_cfg = Config(str(ALEMBIC_INI))
        alembic_cfg.set_main_option("sqlalchemy.url", db_url)
        command.upgrade(alembic_cfg, "head")
        engine = create_db_engine(db_url)
        ensure_wal_mode(engine)
        sf = create_session_factory(engine)
        with sf() as db:
            bootstrap_admin(db, username="admin", password=ADMIN_PASS)
            db.commit()

        settings = Settings.from_env(
            {
                "HUB_ENV": "development",
                "HUB_DATABASE_URL": db_url,
                "HUB_PROJECTS_ROOT": str(projects_root),
                "HUB_COOKIE_SECURE": "false",
                "HUB_AGENT_SOCKET_PATH": str(sock_path),
                "HUB_AGENT_RUNTIME_DIR": str(runtime_dir),
                "HUB_RESTIC_REPOSITORY": str(local_repo),
                "HUB_RESTIC_PASSWORD_FILE": str(pw_file),
                "HUB_BACKUP_STAGING_DIR": str(staging_dir),
                "HUB_BACKUP_RESTORE_DRILL_DIR": str(drill_dir),
                "HUB_S3_OFFSITE_ENABLED": "true",
                "HUB_S3_ALLOW_INSECURE_HTTP": "true",
                "HUB_S3_ENDPOINT_URL": endpoint_url,
                "HUB_S3_BUCKET": TEST_BUCKET,
                "HUB_S3_PREFIX": "m7-live",
                "HUB_S3_REGION": "us-east-1",
                "HUB_S3_CREDENTIALS_FILE": str(creds_file),
                "HUB_S3_AUTO_COPY": "false",
            }
        )

        forbidden_roots = (
            REPO_ROOT,
            cfg_dir,
            projects_root,
            runtime_dir,
            local_repo,
            staging_dir,
            drill_dir,
        )
        s3_backend = S3ResticRepository(
            endpoint_url=endpoint_url,
            bucket=TEST_BUCKET,
            prefix="m7-live",
            region="us-east-1",
            credentials_file=creds_file,
            forbidden_key_roots=forbidden_roots,
        )
        backup_mgr = BackupManager(
            backend=LocalResticRepository(local_repo),
            password_file=pw_file,
            staging_dir=staging_dir,
            restore_drill_dir=drill_dir,
            config_dir=cfg_dir,
            agent_runtime_dir=runtime_dir,
            forbidden_key_roots=forbidden_roots,
            env="development",
            log_redactor=LineLogRedactor(),
            s3_backend=s3_backend,
        )
        agent_cfg = AgentServerConfig(
            socket_path=sock_path,
            runtime_dir=runtime_dir,
            env="development",
            allowed_peer_uids=frozenset({os.getuid()}),
        )
        server = AgentServer(agent_cfg, backup_manager=backup_mgr)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.05)
        assert sock_path.exists()

        app = create_app(settings, session_factory=sf)
        with TestClient(app) as client:
            login = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASS})
            assert login.status_code == 200
            headers = {"X-CSRF-Token": login.json()["csrf_token"]}

            # 1. Init local repo.
            r_init_local = client.post("/api/v1/backups/repo/init", headers=headers, json={"confirm_init": True})
            assert r_init_local.status_code == 200, r_init_local.text

            # 2. Run Layer 1 local backup.
            r_bkp = client.post("/api/v1/backups", headers=headers, json={"layer": "layer1", "reason": "m7-live"})
            assert r_bkp.status_code == 202, r_bkp.text
            local_bkp_id = r_bkp.json()["backups"][0]["id"]
            local_bkp = _wait_backup_terminal(client, local_bkp_id)
            assert local_bkp["status"] == "succeeded", local_bkp
            assert local_bkp["restic_snapshot_id"]

            # 3. Init S3 offsite repo (--copy-chunker-params).
            r_init_s3 = client.post("/api/v1/backups/offsite/init", headers=headers, json={"confirm_init": True})
            assert r_init_s3.status_code == 200, r_init_s3.text
            assert r_init_s3.json()["backend"] == "s3"

            # 4. First offsite sync copies exactly 1 snapshot.
            r_sync1 = client.post("/api/v1/backups/offsite/sync", headers=headers, json={})
            assert r_sync1.status_code == 202, r_sync1.text
            st1 = _wait_offsite_idle(client, flag="sync_running")
            assert st1["last_offsite_sync_ok"] is True, st1
            assert st1["last_offsite_copied_count"] == 1, st1
            assert st1["last_offsite_skipped_count"] == 0, st1
            s3_rows_1 = client.get("/api/v1/backups", params={"repo_backend": "s3"}).json()["items"]
            assert len(s3_rows_1) == 1
            s3_bkp_id = s3_rows_1[0]["id"]
            assert "offsite-copy" in s3_rows_1[0]["tags"]

            # 5. Repeat sync is idempotent (copied=0, skipped>=1, still 1 S3 row).
            r_sync2 = client.post("/api/v1/backups/offsite/sync", headers=headers, json={})
            assert r_sync2.status_code == 202
            st2 = _wait_offsite_idle(client, flag="sync_running")
            if st2["last_offsite_sync_ok"] is not True:
                audit_events = client.get("/api/v1/audit-logs?limit=50").json()["items"]
                raise AssertionError(f"Repeat sync failed: st2={st2} audit={audit_events[-5:]}")
            assert st2["last_offsite_copied_count"] == 0, st2
            assert st2["last_offsite_skipped_count"] >= 1, st2
            s3_rows_2 = client.get("/api/v1/backups", params={"repo_backend": "s3"}).json()["items"]
            assert len(s3_rows_2) == 1

            # 6. Full S3 integrity check (read_data_subset="all").
            r_chk = client.post("/api/v1/backups/offsite/check", headers=headers, json={"read_data_subset": "all"})
            assert r_chk.status_code == 202
            st_chk = _wait_offsite_idle(client, flag="check_running")
            assert st_chk["last_offsite_check_ok"] is True, st_chk
            s3_after_chk = client.get(f"/api/v1/backups/{s3_bkp_id}").json()
            assert s3_after_chk["last_verified_at"] is not None

            # 7. Direct S3 DR drill with local repo moved aside!
            moved_repo = state_dir / "restic-repo.moved"
            local_repo.rename(moved_repo)
            assert not local_repo.exists()
            r_rst = client.post(
                f"/api/v1/backups/{s3_bkp_id}/restore",
                headers=headers,
                json={"mode": "drill", "reason": "m7-live direct S3 DR drill"},
            )
            assert r_rst.status_code == 202, r_rst.text
            rst_done = _wait_restore_terminal(client, r_rst.json()["id"])
            assert rst_done["status"] == "succeeded", rst_done
            assert rst_done["verification"]["integrity_check"] == "ok"
            s3_after_drill = client.get(f"/api/v1/backups/{s3_bkp_id}").json()
            assert s3_after_drill["restore_verified_at"] is not None

            # 8. Zero secret leakage across SQLite bytes, audit logs, and backup API responses.
            raw_db_bytes = db_file.read_bytes()
            api_dumps = [
                json.dumps(client.get("/api/v1/audit-logs?limit=200").json()),
                json.dumps(client.get("/api/v1/backups/status").json()),
                json.dumps(client.get("/api/v1/backups").json()),
                json.dumps(client.get("/api/v1/backups/restores").json()),
            ]
            for sec in (access_key, secret_key, restic_pw):
                assert sec.encode("utf-8") not in raw_db_bytes
                for blob in api_dumps:
                    assert sec not in blob
    finally:
        if server is not None:
            server.request_stop()
        if server_thread is not None:
            server_thread.join(timeout=5.0)
        if engine is not None:
            engine.dispose()
        reset_session_factory()
        if container is not None:
            try:
                container.remove(force=True, v=True)
            except Exception:
                pass
        docker_client.close()
