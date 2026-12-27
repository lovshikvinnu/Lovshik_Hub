"""Opt-in live containerized hub-caddy validation, atomic swap, reload, and remove test."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from hub.agent.caddy import CaddyManager
from hub.agent.protocol import SyncCaddyRouteParams

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CADDY_SRC_DIR = REPO_ROOT / "config" / "caddy"


def test_hub_caddy_live_boot_validate_reload_and_remove(tmp_path: Path) -> None:
    caddy_dir = tmp_path / "caddy"
    shutil.copytree(CADDY_SRC_DIR, caddy_dir)

    # Use isolated container name, network, and high loopback ports so host 80/443 stay untouched.
    compose_path = caddy_dir / "compose.caddy.yaml"
    compose_text = compose_path.read_text()
    compose_text = compose_text.replace("container_name: hub-caddy", "container_name: hub-caddy-livetest")
    compose_text = compose_text.replace("name: hub_ingress", "name: hub_ingress_livetest")
    compose_path.write_text(compose_text)

    env = {
        **os.environ,
        "HUB_CADDY_HTTP_PORT": "18088",
        "HUB_CADDY_HTTPS_PORT": "18448",
    }
    project = "hub-caddy-livetest"
    try:
        subprocess.run(
            ["docker", "compose", "-p", project, "-f", str(compose_path), "up", "-d"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

        # Wait briefly for hub-caddy-livetest to be running and admin socket ready.
        import time
        import docker

        client = docker.from_env(timeout=15)
        try:
            deadline = time.monotonic() + 20.0
            ready = False
            while time.monotonic() < deadline:
                cont = client.containers.get("hub-caddy-livetest")
                if cont.status == "running":
                    chk = cont.exec_run(["test", "-S", "/tmp/caddy-admin.sock"])
                    if chk.exit_code == 0:
                        ready = True
                        break
                time.sleep(0.5)
            assert ready, "hub-caddy-livetest did not start admin socket cleanly with empty sites-enabled/."

            # Confirm /etc/caddy/staging is mounted read-only.
            ro_chk = cont.exec_run(["sh", "-c", "touch /etc/caddy/staging/should_fail 2>&1"])
            assert ro_chk.exit_code != 0

            mgr = CaddyManager(
                caddy_snippets_dir=caddy_dir,
                caddy_base_config_path=caddy_dir / "Caddyfile",
                caddy_container_name="hub-caddy-livetest",
            )

            upsert_res = mgr.sync_route(
                SyncCaddyRouteParams(
                    app_row_id="row-live-caddy",
                    app_id="livetestapp",
                    action="upsert",
                    subdomain="livetestapp",
                    domain_suffix="localhost",
                    internal_port=8000,
                    tls_mode="internal",
                    health_path="/health",
                    deployment_id="dep-live-1",
                )
            )
            assert upsert_res["synced"] is True
            assert (caddy_dir / "sites-enabled" / "livetestapp.caddy").is_file()

            rm_res = mgr.remove_route("livetestapp")
            assert rm_res["removed"] is True and rm_res["synced"] is True
            assert not (caddy_dir / "sites-enabled" / "livetestapp.caddy").exists()
        finally:
            client.close()
    finally:
        subprocess.run(
            ["docker", "compose", "-p", project, "-f", str(compose_path), "down", "--volumes", "--remove-orphans"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
