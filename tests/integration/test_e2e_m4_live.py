"""Full-stack live WSL2 E2E test for Milestone M4 (Observability, SSE, Guardrails & Fail-Closed SOPS)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import threading
import time

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
import pytest

from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.logs import LogCollector
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider
from hub.agent.server import AgentServer, AgentServerConfig
from hub.agent.telemetry import TelemetryCollector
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
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker/SOPS opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"
UI_DIST_DIR = REPO_ROOT / "frontend" / "dist"
APP_ID = "m4e2e"
SECRET_VAL = "M4$Live!Secret#42"

E2E_COMPOSE_YAML = """services:
  web:
    build: .
    environment:
      DB_PASSWORD: ${DB_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:8000/health >/dev/null || exit 1"]
      interval: 2s
      timeout: 2s
      retries: 3
      start_period: 1s
"""

E2E_MANIFEST_YAML = f"""schema_version: "1.0"
app:
  id: {APP_ID}
  name: M4 E2E App
  source:
    type: git
    repository_url: https://github.com/example/{APP_ID}.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  resources:
    memory_mb: 128
    cpus: 0.5
env:
  required_secrets:
    - name: DB_PASSWORD
      description: Database password
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

E2E_DOCKERFILE = """FROM busybox:1.36
RUN mkdir -p /www && echo ok > /www/health
CMD ["sh", "-c", "httpd -p 8000 -h /www && i=0; while true; do i=$((i+1)); echo \\"tick=$i db=$DB_PASSWORD\\"; sleep 0.4; done"]
"""


class _LocalGitAdapter:
    def __init__(self, project_dir: Path, sha: str) -> None:
        self._project_dir = project_dir
        self._sha = sha

    def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
        del app_id, source_url, source_ref
        return self._project_dir, self._sha


def _cleanup_docker_app(app_id: str) -> None:
    cids = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=lovshik.hub.app_id={app_id}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if cids:
        subprocess.run(["docker", "rm", "-f", *cids], capture_output=True, check=False)
    vols = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"label=lovshik.hub.app_id={app_id}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if vols:
        subprocess.run(["docker", "volume", "rm", "-f", *vols], capture_output=True, check=False)
    nets = subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", f"label=lovshik.hub.app_id={app_id}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if nets:
        subprocess.run(["docker", "network", "rm", *nets], capture_output=True, check=False)
    imgs = subprocess.run(
        ["docker", "images", "-q", "--filter", f"reference=lovshik-hub/{app_id}/*"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    if imgs:
        subprocess.run(["docker", "rmi", "-f", *set(imgs)], capture_output=True, check=False)


def test_e2e_m4_live_observability_sse_fail_closed_sops_and_agent_down(tmp_path: Path) -> None:
    assert (UI_DIST_DIR / "index.html").is_file(), (
        "frontend/dist/index.html missing; run 'cd frontend && npm run build' first."
    )

    db_file = tmp_path / "m4e2e.db"
    projects_root = tmp_path / "projects"
    app_dir = projects_root / APP_ID
    app_dir.mkdir(parents=True)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    git_keys_dir = tmp_path / "git_keys"
    git_keys_dir.mkdir(mode=0o700)
    sock_dir = tmp_path / "sock"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o750)
    age_dir = tmp_path / "age"
    age_dir.mkdir(mode=0o700)
    key_file = age_dir / "keys.txt"

    subprocess.run(["age-keygen", "-o", str(key_file)], check=True, capture_output=True, text=True)
    os.chmod(key_file, 0o600)
    recipient = subprocess.run(
        ["age-keygen", "-y", str(key_file)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    (app_dir / "compose.yaml").write_text(E2E_COMPOSE_YAML, encoding="utf-8")
    (app_dir / "Dockerfile").write_text(E2E_DOCKERFILE, encoding="utf-8")
    sha = "a" * 40

    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        projects_root=projects_root,
        cookie_secure=False,
        agent_socket_path=sock_path,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=git_keys_dir,
        sops_age_key_file=key_file,
        sops_age_recipients=(recipient,),
        sops_secrets_dir=secrets_dir,
        serve_ui=True,
        ui_dist_dir=UI_DIST_DIR,
        deploy_health_timeout_max_s=30,
    )

    secret_lock = PerAppSecretLock()
    secret_provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=key_file,
        age_recipients=(recipient,),
        forbidden_key_roots=(REPO_ROOT, projects_root, runtime_dir, secrets_dir),
        secret_lock=secret_lock,
    )
    inspector = DockerInspector()
    redactor = LineLogRedactor.from_settings(settings, repo_root=REPO_ROOT)
    log_collector = LogCollector(
        secret_provider=secret_provider,
        log_redactor=redactor,
        max_duration_s=60,
        idle_timeout_s=30,
        heartbeat_s=5.0,
    )
    telemetry_collector = TelemetryCollector(
        data_dir=runtime_dir.parent,
        projects_root=projects_root,
        inspector=inspector,
        cache_ttl_s=1.0,
    )
    stack_manager = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=git_keys_dir,
        inspector=inspector,
        git_source=_LocalGitAdapter(app_dir, sha),  # type: ignore[arg-type]
        secret_provider=secret_provider,
        secret_lock=secret_lock,
        log_redactor=redactor,
        default_memory_mb=settings.default_memory_mb,
        max_memory_mb=settings.max_memory_mb,
        default_cpus=settings.default_cpus,
        max_cpus=settings.max_cpus,
        default_pids_limit=settings.default_pids_limit,
        max_pids_limit=settings.max_pids_limit,
        allow_container_swap=settings.allow_container_swap,
    )
    server = AgentServer(
        AgentServerConfig(
            socket_path=sock_path,
            runtime_dir=runtime_dir,
            env="development",
            allowed_peer_uids=frozenset({os.getuid()}),
        ),
        inspector=inspector,
        stack_manager=stack_manager,
        secret_provider=secret_provider,
        log_collector=log_collector,
        telemetry_collector=telemetry_collector,
    )
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        for _ in range(100):
            if sock_path.exists():
                break
            time.sleep(0.05)
        assert sock_path.exists()

        app = create_app(settings, session_factory=sf)
        with TestClient(app) as client:
            # 1. Unauthenticated SPA routes return 200; API routes strictly 401.
            assert client.get("/system").status_code == 200
            assert client.get(f"/apps/{APP_ID}?tab=logs").status_code == 200
            assert client.get("/api/v1/system/status").status_code == 401
            assert client.get(f"/api/v1/apps/{APP_ID}/logs").status_code == 401
            assert client.get(f"/api/v1/apps/{APP_ID}/logs/stream").status_code == 401
            assert client.get(f"/api/v1/apps/{APP_ID}/metrics").status_code == 401

            # 2. Login + /me CSRF recovery, register, upsert SOPS secret, deploy.
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            assert login.status_code == 200
            me = client.get("/api/v1/auth/me")
            assert me.status_code == 200
            csrf = me.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf}

            assert (
                client.post(
                    "/api/v1/apps",
                    headers=headers,
                    json={"manifest_yaml": E2E_MANIFEST_YAML, "compose_yaml": E2E_COMPOSE_YAML},
                ).status_code
                == 201
            )
            assert (
                client.put(
                    f"/api/v1/apps/{APP_ID}/secrets",
                    headers=headers,
                    json={"secrets": {"DB_PASSWORD": SECRET_VAL}, "reason": "m4 e2e"},
                ).status_code
                == 200
            )
            dep = client.post(f"/api/v1/apps/{APP_ID}/deploy", headers=headers)
            assert dep.status_code == 202
            dep_id = dep.json()["deployment_id"]
            for _ in range(120):
                d = client.get(f"/api/v1/deployments/{dep_id}").json()
                if d["status"] in ("succeeded", "failed"):
                    break
                time.sleep(0.5)
            assert d["status"] == "succeeded", d
            time.sleep(1.0)

            # 3. Real /system/status telemetry.
            sys_st = client.get("/api/v1/system/status")
            assert sys_st.status_code == 200
            st_body = sys_st.json()
            assert st_body["agent_reachable"] is True
            assert st_body["docker"]["cgroup_version"] == "2"
            assert st_body["docker"]["mem_limit_supported"] is True
            assert st_body["docker"]["swap_limit_supported"] is True
            assert st_body["docker"]["pids_limit_supported"] is True
            assert any(d["same_fs_as_root"] for d in st_body["host"]["disks"])

            # 4. Real /metrics.
            met = client.get(f"/api/v1/apps/{APP_ID}/metrics")
            assert met.status_code == 200
            cont = met.json()["containers"][0]
            assert cont["mem_limit_bytes"] == 128 * 1024 * 1024
            assert cont["pids_limit"] == 256
            assert cont["uptime_seconds"] is not None

            # 5. Real /logs redacted & no-store.
            logs = client.get(f"/api/v1/apps/{APP_ID}/logs?tail=50")
            assert logs.status_code == 200
            assert logs.headers["cache-control"] == "no-store"
            logs_raw = json.dumps(logs.json())
            assert SECRET_VAL not in logs_raw
            assert "[REDACTED]" in logs_raw

            # 6. Real /logs/stream over raw ASGI: headers, retry, redacted live event, disconnect cleanup.
            cookie_val = client.cookies["hub_session"]

            async def _check_live_sse() -> None:
                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.3"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": f"/api/v1/apps/{APP_ID}/logs/stream",
                    "raw_path": f"/api/v1/apps/{APP_ID}/logs/stream".encode("latin-1"),
                    "query_string": b"tail=2",
                    "headers": [(b"cookie", f"hub_session={cookie_val}".encode("latin-1"))],
                    "client": ("127.0.0.1", 50000),
                    "server": ("testserver", 80),
                }
                disconnect_ev = asyncio.Event()
                got_log = asyncio.Event()
                start_headers: dict[str, str] = {}
                chunks: list[bytes] = []

                async def receive():
                    await disconnect_ev.wait()
                    return {"type": "http.disconnect"}

                async def send(msg):
                    if msg["type"] == "http.response.start":
                        for k, v in msg.get("headers", []):
                            start_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
                    elif msg["type"] == "http.response.body" and msg.get("body"):
                        chunks.append(msg["body"])
                        if b"event: log" in b"".join(chunks):
                            got_log.set()

                task = asyncio.create_task(app(scope, receive, send))
                try:
                    await asyncio.wait_for(got_log.wait(), timeout=5.0)
                    full = b"".join(chunks).decode("utf-8")
                    assert start_headers.get("x-accel-buffering") == "no"
                    assert full.startswith("retry: 3000\n\n")
                    assert SECRET_VAL not in full
                    assert "[REDACTED]" in full
                    disconnect_ev.set()
                    await asyncio.wait_for(task, timeout=3.0)
                finally:
                    if not task.done():
                        task.cancel()

            asyncio.run(_check_live_sse())
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if not any(t.name.startswith("log-reader-") for t in threading.enumerate()):
                    break
                time.sleep(0.05)
            assert not any(t.name.startswith("log-reader-") for t in threading.enumerate())

            # 7. Fail-closed SOPS check: corrupt .enc.yaml -> 503 on /logs and /logs/stream!
            enc_path = secrets_dir / f"{APP_ID}.enc.yaml"
            enc_path.write_text("corrupt: not-sops-data\n", encoding="utf-8")
            os.chmod(enc_path, 0o600)
            st = os.lstat(enc_path)
            os.utime(enc_path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

            assert client.get(f"/api/v1/apps/{APP_ID}/logs").status_code == 503
            assert client.get(f"/api/v1/apps/{APP_ID}/logs/stream").status_code == 503

            # 8. Agent-stopped check: degraded 200 on /system/status, strict 503 elsewhere.
            server.request_stop()
            srv_thread.join(timeout=5.0)

            down_st = client.get("/api/v1/system/status")
            assert down_st.status_code == 200
            assert down_st.json()["status"] == "degraded"
            assert down_st.json()["agent_reachable"] is False
            assert down_st.json()["warnings"][0]["code"] == "AGENT_UNAVAILABLE"

            assert client.get(f"/api/v1/apps/{APP_ID}/metrics").status_code == 503
            assert client.get(f"/api/v1/apps/{APP_ID}/logs").status_code == 503
            assert client.get(f"/api/v1/apps/{APP_ID}/logs/stream").status_code == 503
    finally:
        server.request_stop()
        srv_thread.join(timeout=5.0)
        reset_session_factory()
        engine.dispose()
        _cleanup_docker_app(APP_ID)
