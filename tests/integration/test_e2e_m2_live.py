"""Full-stack live WSL2 E2E test for M2 Execution Engine & Caddy *.localhost ingress.

Exercises the real FastAPI app -> real AgentClient -> real AF_UNIX socket ->
real AgentServer -> real Docker Engine / Compose v2 / containerized hub-caddy
with local internal CA TLS verification.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import threading
import time

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from hub.agent.caddy import CaddyManager
from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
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
from hub.db.models import App, Route, RouteSyncStatus

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"
CADDY_SRC_DIR = REPO_ROOT / "config" / "caddy"
APP_ID = "e2eapp"
CADDY_CONTAINER = "hub-caddy-e2e"
CADDY_PROJECT = "hub-caddy-e2e"
CADDY_HTTP_PORT = 18089
CADDY_HTTPS_PORT = 18449

E2E_COMPOSE_YAML = """services:
  web:
    build: .
    healthcheck:
      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:8000/health >/dev/null || exit 1"]
      interval: 2s
      timeout: 2s
      retries: 2
      start_period: 1s
    volumes:
      - e2e_data:/data
volumes:
  e2e_data: {}
"""

E2E_MANIFEST_YAML = f"""schema_version: "1.0"
app:
  id: {APP_ID}
  name: E2E App
  source:
    type: git
    repository_url: https://github.com/example/{APP_ID}.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 10
  timeout_seconds: 3
  retries: 3
  start_period_seconds: 2
"""

DOCKERFILE_V1 = """FROM busybox:1.36
RUN mkdir -p /www /data && printf 'ok' > /www/health && printf 'hello-from-v1' > /www/index.html
CMD sh -c "echo persist-v1 > /data/marker.txt && exec httpd -f -p 8000 -h /www"
"""

DOCKERFILE_V2_BROKEN = """FROM busybox:1.36
RUN mkdir -p /www /data && printf 'hello-from-v2' > /www/index.html
CMD sh -c "exec httpd -f -p 8000 -h /www"
"""


def _git_cmd(args: list[str], *, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "E2E Test",
        "GIT_AUTHOR_EMAIL": "e2e@example.local",
        "GIT_COMMITTER_NAME": "E2E Test",
        "GIT_COMMITTER_EMAIL": "e2e@example.local",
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


def _create_local_git_origin(origin_dir: Path) -> tuple[str, str]:
    origin_dir.mkdir(parents=True)
    _git_cmd(["init", "-b", "main"], cwd=origin_dir)
    (origin_dir / "compose.yaml").write_text(E2E_COMPOSE_YAML, encoding="utf-8")
    (origin_dir / "Dockerfile").write_text(DOCKERFILE_V1, encoding="utf-8")
    _git_cmd(["add", "."], cwd=origin_dir)
    _git_cmd(["commit", "-m", "v1 healthy"], cwd=origin_dir)
    v1_sha = _git_cmd(["rev-parse", "HEAD"], cwd=origin_dir)

    (origin_dir / "Dockerfile").write_text(DOCKERFILE_V2_BROKEN, encoding="utf-8")
    _git_cmd(["add", "Dockerfile"], cwd=origin_dir)
    _git_cmd(["commit", "-m", "v2 missing health"], cwd=origin_dir)
    v2_sha = _git_cmd(["rev-parse", "HEAD"], cwd=origin_dir)
    return v1_sha, v2_sha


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
        sha = _git_cmd(["rev-parse", "HEAD"], cwd=target)
        return target, sha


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


def _wait_for_app_state(
    client: TestClient,
    app_id: str,
    target_state: str,
    *,
    timeout_s: float = 60.0,
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/apps/{app_id}")
        assert r.status_code == 200
        body = r.json()
        if body["actual_state"] == target_state:
            return body
        time.sleep(0.5)
    raise AssertionError(f"App {app_id} did not reach {target_state!r} within {timeout_s}s.")


def _wait_for_purged_or_unregistered(sf: object, app_row_id: str, *, timeout_s: float = 60.0) -> App:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with sf() as db:  # type: ignore[operator]
            row = db.get(App, app_row_id)
            if row is not None and row.purged_at is not None:
                return row
        time.sleep(0.5)
    raise AssertionError("App was not marked purged before timeout.")


def _export_caddy_root_crt(container_name: str, dest: Path, *, timeout_s: float = 20.0) -> Path:
    import docker

    client = docker.from_env(timeout=15)
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            cont = client.containers.get(container_name)
            chk = cont.exec_run(["test", "-f", "/data/caddy/pki/authorities/local/root.crt"])
            if chk.exit_code == 0:
                break
            time.sleep(0.5)
        else:
            raise AssertionError("Caddy local root.crt was not created before timeout.")
    finally:
        client.close()

    subprocess.run(
        [
            "docker",
            "cp",
            f"{container_name}:/data/caddy/pki/authorities/local/root.crt",
            str(dest),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert dest.is_file()
    return dest


def _https_get_through_caddy(root_crt: Path, hostname: str, port: int, path: str) -> str:
    ctx = ssl.create_default_context(cafile=str(root_crt))
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw_sock:
        with ctx.wrap_socket(raw_sock, server_hostname=hostname) as tls_sock:
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {hostname}:{port}\r\n"
                "Connection: close\r\n\r\n"
            )
            tls_sock.sendall(req.encode("ascii"))
            chunks: list[bytes] = []
            while True:
                data = tls_sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
    return b"".join(chunks).decode("utf-8", errors="replace")


def _cleanup_e2e_docker_resources() -> None:
    import docker

    client = docker.from_env(timeout=15)
    try:
        flt = {"label": [f"lovshik.hub.app_id={APP_ID}"]}
        for cont in client.containers.list(all=True, filters=flt):
            try:
                cont.remove(v=True, force=True)
            except Exception:
                pass
        for vol in client.volumes.list(filters=flt):
            try:
                vol.remove(force=True)
            except Exception:
                pass
        for net in client.networks.list(filters=flt):
            if net.name == "hub_ingress":
                continue
            try:
                net.remove()
            except Exception:
                pass
        for img in client.images.list():
            for tag in img.tags or []:
                if tag.startswith(f"lovshik-hub/{APP_ID}/"):
                    try:
                        client.images.remove(image=tag, force=True)
                    except Exception:
                        pass
    finally:
        client.close()


def test_m2_full_stack_live_e2e(tmp_path: Path) -> None:
    import docker

    reset_session_factory()

    db_file = tmp_path / "e2e.db"
    projects_root = tmp_path / "projects"
    agent_runtime_dir = tmp_path / "agent_runtime"
    keys_dir = tmp_path / "keys"
    sock_dir = tmp_path / "sock"
    caddy_dir = tmp_path / "caddy"
    origin_dir = tmp_path / "origin_repo"

    for d in (projects_root, agent_runtime_dir, keys_dir, sock_dir):
        d.mkdir(mode=0o700)
    shutil.copytree(CADDY_SRC_DIR, caddy_dir)

    compose_caddy_path = caddy_dir / "compose.caddy.yaml"
    compose_caddy_text = compose_caddy_path.read_text(encoding="utf-8")
    compose_caddy_text = compose_caddy_text.replace(
        "container_name: hub-caddy",
        f"container_name: {CADDY_CONTAINER}",
    )
    compose_caddy_path.write_text(compose_caddy_text, encoding="utf-8")

    # Track whether hub_ingress already existed so teardown only removes it if we created it.
    docker_client = docker.from_env(timeout=15)
    created_ingress_net = not bool(docker_client.networks.list(names=["hub_ingress"]))
    docker_client.close()

    caddy_env = {
        **os.environ,
        "HUB_CADDY_HTTP_PORT": str(CADDY_HTTP_PORT),
        "HUB_CADDY_HTTPS_PORT": str(CADDY_HTTPS_PORT),
    }

    v1_sha, v2_sha = _create_local_git_origin(origin_dir)

    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")
    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        db.commit()

    sock_path = sock_dir / "agent.sock"
    settings = Settings.from_env(
        {
            "HUB_ENV": "development",
            "HUB_DATABASE_URL": f"sqlite:///{db_file}",
            "HUB_PROJECTS_ROOT": str(projects_root),
            "HUB_COOKIE_SECURE": "true",
            "HUB_AGENT_SOCKET_PATH": str(sock_path),
            "HUB_AGENT_RUNTIME_DIR": str(agent_runtime_dir),
            "HUB_GIT_KEYS_DIR": str(keys_dir),
            "HUB_CADDY_SNIPPETS_DIR": str(caddy_dir),
            "HUB_CADDY_BASE_CONFIG_PATH": str(caddy_dir / "Caddyfile"),
            "HUB_CADDY_HTTP_PORT": str(CADDY_HTTP_PORT),
            "HUB_CADDY_HTTPS_PORT": str(CADDY_HTTPS_PORT),
            "HUB_DEPLOY_HEALTH_TIMEOUT_MAX_S": "15",
            "HUB_INGRESS_DOMAIN_SUFFIX": "localhost",
        }
    )

    server: AgentServer | None = None
    server_thread: threading.Thread | None = None
    try:
        # Start containerized hub-caddy-e2e.
        subprocess.run(
            ["docker", "compose", "-p", CADDY_PROJECT, "-f", str(compose_caddy_path), "up", "-d"],
            env=caddy_env,
            capture_output=True,
            text=True,
            check=True,
        )
        dc = docker.from_env(timeout=15)
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                cont = dc.containers.get(CADDY_CONTAINER)
                if cont.status == "running" and cont.exec_run(["test", "-S", "/tmp/caddy-admin.sock"]).exit_code == 0:
                    break
                time.sleep(0.5)
            else:
                raise AssertionError("hub-caddy-e2e did not become ready.")
        finally:
            dc.close()

        # Start real AgentServer over real AF_UNIX socket.
        inspector = DockerInspector(caddy_container_name=CADDY_CONTAINER)
        caddy_mgr = CaddyManager(
            caddy_snippets_dir=caddy_dir,
            caddy_base_config_path=caddy_dir / "Caddyfile",
            caddy_container_name=CADDY_CONTAINER,
        )
        stack_mgr = StackManager(
            projects_root=projects_root,
            agent_runtime_dir=agent_runtime_dir,
            git_keys_dir=keys_dir,
            inspector=inspector,
            git_source=_LocalGitCheckoutAdapter(origin_dir, projects_root),  # type: ignore[arg-type]
            caddy_manager=caddy_mgr,
        )
        server = AgentServer(
            AgentServerConfig(
                socket_path=sock_path,
                runtime_dir=agent_runtime_dir,
                env="development",
                allowed_peer_uids=frozenset({os.getuid()}),
            ),
            inspector=inspector,
            stack_manager=stack_mgr,
            caddy_manager=caddy_mgr,
        )
        server.bind()
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        # Real FastAPI app with NO app.state.agent_client override (real Unix socket IPC).
        app = create_app(settings, session_factory=sf)
        with TestClient(app, base_url="https://testserver") as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": "admin", "password": "AdminPassword!2026"},
            )
            assert login.status_code == 200
            hdrs = {"X-CSRF-Token": login.json()["csrf_token"]}

            # 1. Register (no routes row, routing disabled, zero containers).
            r_reg = client.post(
                "/api/v1/apps",
                headers=hdrs,
                json={"manifest_yaml": E2E_MANIFEST_YAML, "compose_yaml": E2E_COMPOSE_YAML},
            )
            assert r_reg.status_code == 201
            assert r_reg.json()["routing_enabled"] is False
            with sf() as db:
                assert db.scalars(select(Route)).all() == []
                first_row_id = db.scalars(select(App).where(App.app_id == APP_ID)).one().id

            # 2. Deploy v1 -> succeeded, internal net only (no hub_ingress yet).
            r_dep1 = client.post(
                f"/api/v1/apps/{APP_ID}/deploy",
                headers=hdrs,
                json={"source_ref": v1_sha},
            )
            assert r_dep1.status_code == 202
            dep1_id = r_dep1.json()["deployment_id"]
            dep1 = _wait_for_deployment(client, dep1_id)
            assert dep1["status"] == "succeeded"
            assert dep1["source_revision"] == v1_sha
            assert dep1["override_sha256"]

            app_after_dep1 = client.get(f"/api/v1/apps/{APP_ID}").json()
            assert app_after_dep1["actual_state"] == "running_healthy"
            with sf() as db:
                assert db.get(App, first_row_id).active_deployment_id == dep1_id  # type: ignore[union-attr]

            rt1 = client.get(f"/api/v1/apps/{APP_ID}/runtime")
            assert rt1.status_code == 200
            for c in rt1.json()["containers"]:
                assert f"{APP_ID}_internal" in c["networks"]
                assert "hub_ingress" not in c["networks"]

            # 3. Enable route -> synced + apps.routing_enabled=True.
            r_rt_on = client.put(
                f"/api/v1/apps/{APP_ID}/route",
                headers=hdrs,
                json={"enabled": True},
            )
            assert r_rt_on.status_code == 200
            assert r_rt_on.json()["hostname"] == f"{APP_ID}.localhost"
            assert r_rt_on.json()["sync_status"] == "synced"
            assert client.get(f"/api/v1/apps/{APP_ID}").json()["routing_enabled"] is True

            # 4. Real TLS request through hub-caddy-e2e trusting ONLY exported public root.crt.
            root_crt = _export_caddy_root_crt(CADDY_CONTAINER, tmp_path / "root.crt")
            http_resp_v1 = _https_get_through_caddy(
                root_crt,
                f"{APP_ID}.localhost",
                CADDY_HTTPS_PORT,
                "/index.html",
            )
            assert "200 OK" in http_resp_v1.splitlines()[0]
            assert "hello-from-v1" in http_resp_v1
            assert "x-content-type-options: nosniff" in http_resp_v1.lower()

            # 5. Induced healthcheck failure (v2) -> FAILED, NO auto-rollback.
            r_dep2 = client.post(
                f"/api/v1/apps/{APP_ID}/deploy",
                headers=hdrs,
                json={"source_ref": v2_sha},
            )
            assert r_dep2.status_code == 202
            dep2_id = r_dep2.json()["deployment_id"]
            dep2 = _wait_for_deployment(client, dep2_id, timeout_s=60.0)
            assert dep2["status"] == "failed"
            assert dep2["failure_phase"] == "healthcheck"
            assert dep2["error_code"] == "HEALTHCHECK_TIMEOUT"
            assert dep2["source_revision"] == v2_sha
            with sf() as db:
                row_check = db.get(App, first_row_id)
                assert row_check is not None
                assert row_check.actual_state == "failed"
                assert row_check.active_deployment_id == dep1_id

            # 6. Explicit operator rollback -> succeeded, TLS returns hello-from-v1.
            r_rb = client.post(
                f"/api/v1/apps/{APP_ID}/rollback",
                headers=hdrs,
                json={"target_deployment_id": dep1_id},
            )
            assert r_rb.status_code == 202
            rb_id = r_rb.json()["deployment_id"]
            rb_dep = _wait_for_deployment(client, rb_id)
            assert rb_dep["status"] == "succeeded"
            assert rb_dep["rollback_of_deployment_id"] == dep1_id
            with sf() as db:
                row_rb = db.get(App, first_row_id)
                assert row_rb is not None
                assert row_rb.actual_state == "running_healthy"
                assert row_rb.active_deployment_id == rb_id

            http_resp_rb = _https_get_through_caddy(
                root_crt,
                f"{APP_ID}.localhost",
                CADDY_HTTPS_PORT,
                "/index.html",
            )
            assert "200 OK" in http_resp_rb.splitlines()[0]
            assert "hello-from-v1" in http_resp_rb

            # 7. Stop -> named volume survives and marker.txt persists.
            assert client.post(f"/api/v1/apps/{APP_ID}/stop", headers=hdrs).status_code == 202
            _wait_for_app_state(client, APP_ID, "stopped")

            dc = docker.from_env(timeout=15)
            try:
                vols = dc.volumes.list(filters={"label": [f"lovshik.hub.app_id={APP_ID}"]})
                assert len(vols) == 1
                vol_name = vols[0].name
            finally:
                dc.close()

            marker_proc = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-v",
                    f"{vol_name}:/data:ro",
                    "busybox:1.36",
                    "cat",
                    "/data/marker.txt",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            assert "persist-v1" in marker_proc.stdout

            # 8. Non-destructive unregister -> route disabled/removed, snippet deleted, volume survives.
            assert client.delete(f"/api/v1/apps/{APP_ID}", headers=hdrs).status_code == 204
            assert not (caddy_dir / "sites-enabled" / f"{APP_ID}.caddy").exists()
            with sf() as db:
                old_app = db.get(App, first_row_id)
                assert old_app is not None
                assert old_app.unregistered_at is not None
                assert old_app.routing_enabled is False
                old_route = db.scalars(select(Route).where(Route.app_row_id == first_row_id)).one()
                assert old_route.enabled is False
                assert old_route.sync_status == RouteSyncStatus.REMOVED.value
            dc = docker.from_env(timeout=15)
            try:
                assert len(dc.volumes.list(filters={"label": [f"lovshik.hub.app_id={APP_ID}"]})) == 1
            finally:
                dc.close()

            # 9. Re-register -> deploy v1 -> stop -> bad purge (422) -> confirmed purge.
            assert (
                client.post(
                    "/api/v1/apps",
                    headers=hdrs,
                    json={"manifest_yaml": E2E_MANIFEST_YAML, "compose_yaml": E2E_COMPOSE_YAML},
                ).status_code
                == 201
            )
            with sf() as db:
                second_row_id = db.scalars(
                    select(App).where(App.app_id == APP_ID, App.unregistered_at.is_(None))
                ).one().id
            assert second_row_id != first_row_id

            r_redep = client.post(
                f"/api/v1/apps/{APP_ID}/deploy",
                headers=hdrs,
                json={"source_ref": v1_sha},
            )
            assert r_redep.status_code == 202
            assert _wait_for_deployment(client, r_redep.json()["deployment_id"])["status"] == "succeeded"

            assert client.post(f"/api/v1/apps/{APP_ID}/stop", headers=hdrs).status_code == 202
            _wait_for_app_state(client, APP_ID, "stopped")

            r_bad_purge = client.post(
                f"/api/v1/apps/{APP_ID}/purge",
                headers=hdrs,
                json={
                    "confirm_app_id": "wrong-id",
                    "confirm_destroy_volumes": True,
                    "reason": "test",
                },
            )
            assert r_bad_purge.status_code == 422
            assert r_bad_purge.json()["code"] == "PURGE_CONFIRMATION_REQUIRED"

            r_purge = client.post(
                f"/api/v1/apps/{APP_ID}/purge",
                headers=hdrs,
                json={
                    "confirm_app_id": APP_ID,
                    "confirm_destroy_volumes": True,
                    "remove_images": True,
                    "remove_project_dir": True,
                    "reason": "e2e cleanup",
                },
            )
            assert r_purge.status_code == 202
            purged_row = _wait_for_purged_or_unregistered(sf, second_row_id)
            assert purged_row.purged_at is not None
            assert purged_row.unregistered_at is not None
            assert not (projects_root / APP_ID).exists()

            dc = docker.from_env(timeout=15)
            try:
                flt = {"label": [f"lovshik.hub.app_id={APP_ID}"]}
                assert dc.containers.list(all=True, filters=flt) == []
                assert dc.volumes.list(filters=flt) == []
                assert dc.networks.list(filters=flt) == []
            finally:
                dc.close()

            # 10. Audit trail check (paginate limit=200, no leaked secrets/passwords/cookies).
            audit_actions: set[str] = set()
            cursor: str | None = None
            all_text_parts: list[str] = []
            while True:
                params: dict[str, object] = {"limit": 200}
                if cursor is not None:
                    params["cursor"] = cursor
                r_aud = client.get("/api/v1/audit-logs", params=params)
                assert r_aud.status_code == 200
                all_text_parts.append(r_aud.text)
                body = r_aud.json()
                for item in body["items"]:
                    audit_actions.add(item["action"])
                cursor = body["pagination"]["next_cursor"]
                if not body["pagination"]["has_more"]:
                    break

            expected_actions = {
                "app.register",
                "app.deploy",
                "app.deploy.succeeded",
                "route.updated",
                "app.deploy.failed",
                "app.rollback",
                "app.stop",
                "app.unregister",
                "app.purge",
                "app.purge.completed",
            }
            assert expected_actions <= audit_actions
            joined_audit = "\n".join(all_text_parts)
            assert "AdminPassword!2026" not in joined_audit
            assert "hub_session=" not in joined_audit
    finally:
        if server is not None:
            server.request_stop()
        if server_thread is not None:
            server_thread.join(timeout=5.0)
        try:
            _cleanup_e2e_docker_resources()
        except Exception:
            pass
        subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                CADDY_PROJECT,
                "-f",
                str(compose_caddy_path),
                "down",
                "--volumes",
                "--remove-orphans",
            ],
            env=caddy_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if created_ingress_net:
            dc_clean = docker.from_env(timeout=15)
            try:
                for net in dc_clean.networks.list(names=["hub_ingress"]):
                    try:
                        net.remove()
                    except Exception:
                        pass
            finally:
                dc_clean.close()
        engine.dispose()
        reset_session_factory()
