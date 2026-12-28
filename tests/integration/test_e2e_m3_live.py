"""Full-stack live WSL2 E2E test for Revised Milestone M3.

Exercises:
- Built frontend SPA served via HUB_SERVE_UI=true with security headers
- Hash-only deterministic CSRF recovery via GET /api/v1/auth/me
- Real AgentClient -> real AF_UNIX socket (SO_PEERCRED) -> real AgentServer
- Real SOPS + age (disposable tmp_path key) write-only secrets with $/# escaping
- Tier-2 Operator Overrides (IMP-ARC-03), optimistic locking (409), pending_redeploy
- Real Docker Engine + Compose v2 (busybox:1.36) secret & memory/env/log enforcement
- Unregister preserving encrypted secrets, re-register, stop, purge(remove_secrets=True)
- Strict non-leakage across audit logs, deployment responses, override YAML, and SQLite DB
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import threading
import time

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider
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
from hub.db.models import App, AuditEvent

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker/SOPS opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"
UI_DIST_DIR = REPO_ROOT / "frontend" / "dist"
APP_ID = "m3e2e"
SECRET_VAL = "m3$Live!Pass#99"

E2E_COMPOSE_YAML = """services:
  web:
    build: .
    environment:
      DB_PASSWORD: ${DB_PASSWORD}
      LOG_LEVEL: ${LOG_LEVEL}
    healthcheck:
      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:8000/health >/dev/null || exit 1"]
      interval: 2s
      timeout: 2s
      retries: 3
      start_period: 1s
    volumes:
      - m3_data:/data
volumes:
  m3_data: {}
"""

E2E_MANIFEST_YAML = f"""schema_version: "1.0"
app:
  id: {APP_ID}
  name: M3 E2E App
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
  defaults:
    LOG_LEVEL: "info"
  required_secrets:
    - name: DB_PASSWORD
      description: DB password
healthcheck:
  path: /health
  interval_seconds: 10
  timeout_seconds: 3
  retries: 3
  start_period_seconds: 2
"""

DOCKERFILE_V1 = """FROM busybox:1.36
RUN mkdir -p /www /data && printf 'ok' > /www/health && printf 'm3-ok' > /www/index.html
CMD sh -c "exec httpd -f -p 8000 -h /www"
"""


def _git_cmd(args: list[str], *, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "M3 E2E",
        "GIT_AUTHOR_EMAIL": "m3e2e@example.local",
        "GIT_COMMITTER_NAME": "M3 E2E",
        "GIT_COMMITTER_EMAIL": "m3e2e@example.local",
    }
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_local_git_origin(origin_dir: Path) -> str:
    origin_dir.mkdir(parents=True)
    _git_cmd(["init", "-b", "main"], cwd=origin_dir)
    (origin_dir / "compose.yaml").write_text(E2E_COMPOSE_YAML, encoding="utf-8")
    (origin_dir / "Dockerfile").write_text(DOCKERFILE_V1, encoding="utf-8")
    _git_cmd(["add", "."], cwd=origin_dir)
    _git_cmd(["commit", "-m", "v1 m3 e2e"], cwd=origin_dir)
    return _git_cmd(["rev-parse", "HEAD"], cwd=origin_dir)


class _LocalGitCheckoutAdapter:
    """Test-only adapter checking out real commits from a local temp git origin."""

    def __init__(self, origin_dir: Path, projects_root: Path) -> None:
        self._origin = origin_dir
        self._projects_root = projects_root

    def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
        del source_url
        target = Path(os.path.realpath(self._projects_root)) / app_id
        if not (target / ".git").is_dir():
            subprocess.run(
                ["git", "clone", "--no-recurse-submodules", str(self._origin), str(target)],
                capture_output=True,
                text=True,
                check=True,
            )
        else:
            _git_cmd(["fetch", "--all"], cwd=target)
        _git_cmd(["checkout", "--detach", "--force", source_ref], cwd=target)
        return target, _git_cmd(["rev-parse", "HEAD"], cwd=target)


def _cleanup_docker_app(app_id: str) -> None:
    flt = f"label=lovshik.hub.app_id={app_id}"
    for kind in ("ps -aq", "volume ls -q", "network ls -q"):
        parts = kind.split()
        res = subprocess.run(
            ["docker", *parts, "--filter", flt],
            capture_output=True,
            text=True,
            check=False,
        )
        ids = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        if not ids:
            continue
        rm_cmd = (
            ["docker", "rm", "-fv", *ids]
            if parts[0] == "ps"
            else ["docker", parts[0], "rm", *ids]
        )
        subprocess.run(rm_cmd, capture_output=True, check=False)

    imgs = subprocess.run(
        ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    prefix = f"lovshik-hub/{app_id}/"
    to_rm = [line.strip() for line in imgs.stdout.splitlines() if line.strip().startswith(prefix)]
    if to_rm:
        subprocess.run(["docker", "rmi", "-f", *to_rm], capture_output=True, check=False)


def _wait_for_deployment(client: TestClient, dep_id: str, *, timeout_s: float = 90.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/deployments/{dep_id}")
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.5)
    raise AssertionError(f"Deployment {dep_id} did not reach terminal state within {timeout_s}s.")


def _wait_for_app_state(client: TestClient, app_id: str, target_state: str, *, timeout_s: float = 60.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/apps/{app_id}")
        assert r.status_code == 200
        body = r.json()
        if body["actual_state"] == target_state:
            return body
        time.sleep(0.5)
    raise AssertionError(f"App {app_id} did not reach state {target_state!r} within {timeout_s}s.")


def _wait_for_purged(sf, app_id: str, *, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with sf() as db:
            row = db.scalars(select(App).where(App.app_id == app_id).order_by(App.created_at.desc())).first()
            if row is not None and row.purged_at is not None:
                return
        time.sleep(0.5)
    raise AssertionError(f"App {app_id} was not marked purged within {timeout_s}s.")


def test_e2e_m3_full_stack_live(tmp_path: Path) -> None:
    assert (UI_DIST_DIR / "index.html").is_file(), (
        "frontend/dist/index.html is missing; run 'cd frontend && npm run build' first."
    )

    db_file = tmp_path / "m3_e2e.db"
    projects_root = tmp_path / "projects"
    runtime_dir = tmp_path / "runtime"
    git_keys_dir = tmp_path / "git_keys"
    sock_dir = tmp_path / "sock"
    secrets_dir = tmp_path / "secrets"
    age_dir = tmp_path / "age"
    origin_dir = tmp_path / "origin"

    for d, mode in (
        (projects_root, 0o755),
        (runtime_dir, 0o700),
        (git_keys_dir, 0o700),
        (sock_dir, 0o700),
        (secrets_dir, 0o750),
        (age_dir, 0o700),
    ):
        d.mkdir(mode=mode, parents=True)
        os.chmod(d, mode)

    # Disposable age key ONLY inside tmp_path (never touch ~/.lovshik-hub/age/keys.txt).
    key_file = age_dir / "keys.txt"
    subprocess.run(["age-keygen", "-o", str(key_file)], check=True, capture_output=True)
    os.chmod(key_file, 0o600)
    recipient = subprocess.run(
        ["age-keygen", "-y", str(key_file)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    v1_sha = _create_local_git_origin(origin_dir)

    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="CorrectHorseBatteryStaple!2026")
        db.commit()

    sock_path = sock_dir / "agent.sock"
    secret_lock = PerAppSecretLock()
    secret_provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        sops_binary="sops",
        age_key_file=key_file,
        age_recipients=(recipient,),
        forbidden_key_roots=(REPO_ROOT, projects_root, runtime_dir, secrets_dir),
        secret_lock=secret_lock,
    )
    inspector = DockerInspector()
    stack_manager = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=git_keys_dir,
        inspector=inspector,
        git_source=_LocalGitCheckoutAdapter(origin_dir, projects_root),  # type: ignore[arg-type]
        secret_provider=secret_provider,
        secret_lock=secret_lock,
    )
    agent_cfg = AgentServerConfig(
        socket_path=sock_path,
        runtime_dir=runtime_dir,
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
    )
    agent_server = AgentServer(
        config=agent_cfg,
        inspector=inspector,
        stack_manager=stack_manager,
        secret_provider=secret_provider,
    )
    agent_thread = threading.Thread(target=agent_server.serve_forever, daemon=True)
    agent_thread.start()

    # Wait for socket to be ready
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not sock_path.exists():
        time.sleep(0.05)
    assert sock_path.exists(), "AgentServer Unix socket did not appear in time."

    settings = Settings(
        env="development",
        database_url=f"sqlite:///{db_file}",
        projects_root=projects_root,
        agent_socket_path=sock_path,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=git_keys_dir,
        cookie_secure=False,
        serve_ui=True,
        ui_dist_dir=UI_DIST_DIR,
        sops_binary="sops",
        sops_age_key_file=key_file,
        sops_age_recipients=(recipient,),
        sops_secrets_dir=secrets_dir,
        deploy_health_timeout_max_s=30,
    )

    try:
        reset_session_factory()
        app = create_app(settings, session_factory=sf)
        assert not getattr(app.state, "agent_client", None)

        with TestClient(app) as client:
            # 1. SPA static serving & auth gate
            for ui_path in ("/", f"/apps/{APP_ID}"):
                r_ui = client.get(ui_path)
                assert r_ui.status_code == 200
                assert "text/html" in r_ui.headers.get("content-type", "")
                assert r_ui.headers.get("Cache-Control") == "no-store"
                assert r_ui.headers.get("X-Content-Type-Options") == "nosniff"
                assert r_ui.headers.get("X-Frame-Options") == "DENY"
                assert "default-src 'self'" in r_ui.headers.get("Content-Security-Policy", "")
            r_unauth = client.get("/api/v1/apps")
            assert r_unauth.status_code == 401
            assert r_unauth.json()["code"] == "AUTH_REQUIRED"

            # 2. Login & hash-only CSRF recovery
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "CorrectHorseBatteryStaple!2026"},
            )
            assert login.status_code == 200
            login_csrf = login.json()["csrf_token"]

            me1 = client.get("/api/v1/auth/me")
            me2 = client.get("/api/v1/auth/me")
            assert me1.status_code == 200
            assert me2.status_code == 200
            assert me1.headers.get("Cache-Control") == "no-store"
            assert me2.headers.get("Cache-Control") == "no-store"
            assert me1.json()["csrf_token"] == login_csrf
            assert me2.json()["csrf_token"] == login_csrf
            headers = {"X-CSRF-Token": me2.json()["csrf_token"]}

            # 3. Register app (no auto-deploy)
            reg = client.post(
                "/api/v1/apps",
                headers=headers,
                json={"manifest_yaml": E2E_MANIFEST_YAML, "compose_yaml": E2E_COMPOSE_YAML},
            )
            assert reg.status_code == 201
            assert reg.json()["actual_state"] == "registered"

            # 4. Secret pre-flight rejection
            preflight = client.post(f"/api/v1/apps/{APP_ID}/deploy", headers=headers)
            assert preflight.status_code == 422
            assert preflight.json()["code"] == "MANIFEST_VALIDATION_FAILED"
            assert "DB_PASSWORD" in preflight.json()["detail"]

            # 5. Write-only SOPS + age secret upsert
            put_sec = client.put(
                f"/api/v1/apps/{APP_ID}/secrets",
                headers=headers,
                json={"secrets": {"DB_PASSWORD": SECRET_VAL}, "reason": "Seed live E2E secret"},
            )
            assert put_sec.status_code == 200
            assert put_sec.headers.get("Cache-Control") == "no-store"
            assert put_sec.json()["configured_keys"] == ["DB_PASSWORD"]
            assert put_sec.json()["missing_required"] == []
            assert SECRET_VAL not in json.dumps(put_sec.json())

            enc_file = secrets_dir / f"{APP_ID}.enc.yaml"
            assert enc_file.is_file()
            assert (os.lstat(enc_file).st_mode & 0o777) == 0o600
            assert SECRET_VAL not in enc_file.read_text(encoding="utf-8")

            get_sec = client.get(f"/api/v1/apps/{APP_ID}/secrets")
            assert get_sec.status_code == 200
            assert get_sec.headers.get("Cache-Control") == "no-store"
            assert SECRET_VAL not in json.dumps(get_sec.json())

            # 6. Operator overrides (IMP-ARC-03) + 409 optimistic lock
            put_ovr = client.put(
                f"/api/v1/apps/{APP_ID}/overrides",
                headers=headers,
                json={
                    "overrides": {
                        "resources": {"memory_mb": 192},
                        "env": {"LOG_LEVEL": "debug"},
                        "logging": {"max_file": 2},
                        "healthcheck": {"wait_timeout_s": 30},
                    },
                    "reason": "Live M3 override test",
                    "expected_version": 0,
                },
            )
            assert put_ovr.status_code == 200
            ovr_body = put_ovr.json()
            assert ovr_body["active_version"] == 1
            diff_by_field = {row["field"]: row for row in ovr_body["diff"]}
            assert diff_by_field["resources.memory_mb"]["source"] == "override"
            assert diff_by_field["env.LOG_LEVEL"]["source"] == "override"

            stale_ovr = client.put(
                f"/api/v1/apps/{APP_ID}/overrides",
                headers=headers,
                json={
                    "overrides": {"resources": {"memory_mb": 256}},
                    "reason": "Stale write",
                    "expected_version": 0,
                },
            )
            assert stale_ovr.status_code == 409
            assert stale_ovr.json()["code"] == "STATE_OR_LOCK_CONFLICT"

            # 7. Live deploy with secret injection & override enforcement
            dep_req = client.post(f"/api/v1/apps/{APP_ID}/deploy", headers=headers)
            assert dep_req.status_code == 202
            dep1_id = dep_req.json()["deployment_id"]
            dep1 = _wait_for_deployment(client, dep1_id)
            assert dep1["status"] == "succeeded", dep1
            assert dep1["source_revision"] == v1_sha

            eff = dep1["effective_config"]
            assert eff["config_override_version"] == 1
            assert eff["config_override_sha256"]
            assert eff["memory_mb"] == 192
            assert eff["env_defaults"]["LOG_LEVEL"] == "debug"
            assert eff["log_max_file"] == "2"

            assert SECRET_VAL not in json.dumps(dep1)
            assert not (runtime_dir / "ephemeral" / f"{dep1_id}.env").exists()

            cid = subprocess.run(
                ["docker", "ps", "-q", "--filter", f"label=lovshik.hub.app_id={APP_ID}"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            assert cid
            inspect_raw = subprocess.run(
                ["docker", "inspect", cid],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            inspect_obj = json.loads(inspect_raw)[0]
            env_lines = inspect_obj["Config"]["Env"]
            assert f"DB_PASSWORD={SECRET_VAL}" in env_lines
            assert "LOG_LEVEL=debug" in env_lines
            assert inspect_obj["HostConfig"]["Memory"] == 192 * 1024 * 1024

            assert client.get(f"/api/v1/apps/{APP_ID}/overrides").json()["pending_redeploy"] is False
            assert client.get(f"/api/v1/apps/{APP_ID}/secrets").json()["pending_redeploy"] is False

            # 8. Override update -> pending_redeploy=True -> reset
            put_ovr2 = client.put(
                f"/api/v1/apps/{APP_ID}/overrides",
                headers=headers,
                json={
                    "overrides": {"env": {"LOG_LEVEL": "warn"}},
                    "reason": "Change log level post-deploy",
                    "expected_version": 1,
                },
            )
            assert put_ovr2.status_code == 200
            assert put_ovr2.json()["pending_redeploy"] is True

            reset_ovr = client.delete(f"/api/v1/apps/{APP_ID}/overrides?reason=reset", headers=headers)
            assert reset_ovr.status_code == 204
            assert client.get(f"/api/v1/apps/{APP_ID}/overrides").json()["active_version"] is None

            # 9. Stop app, then non-destructive unregister preserves encrypted SOPS secret
            stop0 = client.post(f"/api/v1/apps/{APP_ID}/stop", headers=headers)
            assert stop0.status_code == 202
            _wait_for_app_state(client, APP_ID, "stopped")

            unreg = client.delete(f"/api/v1/apps/{APP_ID}", headers=headers)
            assert unreg.status_code == 204
            assert enc_file.is_file()

            # 10. Re-register -> verify secret intact -> deploy -> stop -> purge(remove_secrets=True)
            reg2 = client.post(
                "/api/v1/apps",
                headers=headers,
                json={"manifest_yaml": E2E_MANIFEST_YAML, "compose_yaml": E2E_COMPOSE_YAML},
            )
            assert reg2.status_code == 201
            assert client.get(f"/api/v1/apps/{APP_ID}/secrets").json()["configured_keys"] == ["DB_PASSWORD"]

            dep2_req = client.post(f"/api/v1/apps/{APP_ID}/deploy", headers=headers)
            assert dep2_req.status_code == 202
            dep2 = _wait_for_deployment(client, dep2_req.json()["deployment_id"])
            assert dep2["status"] == "succeeded", dep2

            stop_req = client.post(f"/api/v1/apps/{APP_ID}/stop", headers=headers)
            assert stop_req.status_code == 202
            _wait_for_app_state(client, APP_ID, "stopped")

            purge_req = client.post(
                f"/api/v1/apps/{APP_ID}/purge",
                headers=headers,
                json={
                    "confirm_app_id": APP_ID,
                    "confirm_destroy_volumes": True,
                    "remove_images": True,
                    "remove_project_dir": True,
                    "remove_secrets": True,
                    "reason": "E2E full teardown",
                },
            )
            assert purge_req.status_code == 202
            _wait_for_purged(sf, APP_ID)
            assert not enc_file.exists()

            for kind in ("ps -aq", "volume ls -q", "network ls -q"):
                left = subprocess.run(
                    ["docker", *kind.split(), "--filter", f"label=lovshik.hub.app_id={APP_ID}"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                assert left == "", f"Leftover docker {kind}: {left}"

            # 11. Non-leakage & audit trail verification
            all_events: list[dict[str, object]] = []
            cursor: str | None = None
            for _ in range(10):
                url = "/api/v1/audit-logs?limit=200" + (f"&cursor={cursor}" if cursor else "")
                page = client.get(url)
                assert page.status_code == 200
                body = page.json()
                all_events.extend(body["items"])
                if not body["pagination"]["has_more"]:
                    break
                cursor = body["pagination"]["next_cursor"]

            actions = {str(e["action"]) for e in all_events}
            for expected_action in (
                "app.secret.upserted",
                "app.override.updated",
                "app.override.reset",
                "app.deploy.succeeded",
                "app.unregister",
                "app.purge.completed",
            ):
                assert expected_action in actions, f"Missing audit action {expected_action} in {actions}"

            purge_events = [e for e in all_events if e["action"] == "app.purge.completed"]
            assert purge_events[-1]["details"]["removed_secrets_file"] is True  # type: ignore[index]

            # Strict non-leakage check across audit logs, deployments, and raw SQLite DB bytes
            secret_bytes = SECRET_VAL.encode("utf-8")
            assert SECRET_VAL not in json.dumps(all_events)
            assert secret_bytes not in db_file.read_bytes()
            wal_file = Path(f"{db_file}-wal")
            if wal_file.exists():
                assert secret_bytes not in wal_file.read_bytes()
    finally:
        agent_server.request_stop()
        agent_thread.join(timeout=5.0)
        agent_server.close()
        _cleanup_docker_app(APP_ID)
        reset_session_factory()
        engine.dispose()
