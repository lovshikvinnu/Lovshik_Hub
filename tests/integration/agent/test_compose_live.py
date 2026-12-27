"""Opt-in live Docker Compose v2 integration test for !reset/!override, stop, and purge."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from hub.agent.compose import (
    StackManager,
    _dump_compose_override_yaml,
    build_override_document,
    verify_post_merge_compose_config,
)
from hub.agent.docker_inspect import DockerInspector
from hub.agent.protocol import (
    DeployStackParams,
    EffectiveConfig,
    EffectivePortBinding,
    InspectStackParams,
    PurgeStackParams,
    SourceSpec,
    StopStackParams,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

LIVE_APP_ID = "hublivetest"
LIVE_MANIFEST = f"""
schema_version: "1.0"
app:
  id: {LIVE_APP_ID}
  name: Hub Live Test
  source:
    type: git
    repository_url: https://github.com/example/{LIVE_APP_ID}.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
  ports:
    - name: http
      service: web
      container_port: 8000
      protocol: tcp
      host_expose_requested: true
healthcheck:
  path: /
  interval_seconds: 5
  timeout_seconds: 2
  retries: 3
  start_period_seconds: 1
"""

BASE_COMPOSE_WITH_PORT = """
services:
  web:
    image: busybox:1.36
    command: ["httpd", "-f", "-p", "8000", "-h", "/data"]
    ports:
      - "19999:8000"
    volumes:
      - live_data:/data
  noport:
    image: busybox:1.36
    command: ["sleep", "300"]
volumes:
  live_data: {}
"""


def test_compose_reset_override_deploy_stop_and_purge_live(tmp_path: Path) -> None:
    import docker
    import yaml

    projects_root = tmp_path / "projects"
    proj_dir = projects_root / LIVE_APP_ID
    proj_dir.mkdir(parents=True)
    (proj_dir / "compose.yaml").write_text(BASE_COMPOSE_WITH_PORT)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True)

    # 1. Verify !reset [] works on base service WITH ports AND WITHOUT ports, and !override works.
    approved = EffectivePortBinding(
        port_name="http",
        service="web",
        container_port=8000,
        host_port=18080,
        protocol="tcp",
        host_bind_ip="127.0.0.1",
        bind_scope="loopback",
    )
    params_reset = DeployStackParams(
        action="start",
        app_row_id="row-live-1",
        app_id=LIVE_APP_ID,
        deployment_id="11111111-2222-3333-4444-555555555555",
        source=SourceSpec(
            type="git",
            source_url=f"https://github.com/example/{LIVE_APP_ID}.git",
            source_ref="main",
            pinned_revision="a" * 40,
        ),
        manifest_yaml=LIVE_MANIFEST,
        compose_yaml=BASE_COMPOSE_WITH_PORT,
        effective_config=EffectiveConfig(
            memory_mb=128.0,
            cpus=0.5,
            routing_enabled=False,
            internal_port=8000,
            entrypoint_service="web",
            approved_ports=[],
        ),
        pinned_image_tags={"web": "busybox:1.36", "noport": "busybox:1.36"},
        health_wait_timeout_s=30,
        health_poll_interval_s=2,
        retain_image_tags=2,
    )
    override_doc, _ = build_override_document(
        params=params_reset,
        base_compose=yaml.safe_load(BASE_COMPOSE_WITH_PORT),
        source_revision="a" * 40,
    )
    override_path = runtime_dir / "test_reset.yaml"
    override_path.write_text(_dump_compose_override_yaml(override_doc))
    proc = subprocess.run(
        [
            "docker", "compose",
            "--project-name", f"hub-{LIVE_APP_ID}-cfg",
            "--project-directory", str(proj_dir),
            "-f", str(proj_dir / "compose.yaml"),
            "-f", str(override_path),
            "config", "--format", "json",
        ],
        capture_output=True, text=True, check=True,
    )
    merged_reset = json.loads(proc.stdout)
    assert not merged_reset["services"]["web"].get("ports")
    assert not merged_reset["services"]["noport"].get("ports")
    verify_post_merge_compose_config(
        config_json_text=proc.stdout,
        canonical_project_dir=proj_dir,
        effective_config=params_reset.effective_config,
    )

    # 2. Full deploy (with approved loopback port), inspect, stop (volume survives), purge.
    params_deploy = DeployStackParams(
        action="deploy",
        app_row_id="row-live-1",
        app_id=LIVE_APP_ID,
        deployment_id="22222222-3333-4444-5555-666666666666",
        source=SourceSpec(
            type="git",
            source_url=f"https://github.com/example/{LIVE_APP_ID}.git",
            source_ref="main",
            pinned_revision="a" * 40,
        ),
        manifest_yaml=LIVE_MANIFEST,
        compose_yaml=BASE_COMPOSE_WITH_PORT,
        effective_config=EffectiveConfig(
            memory_mb=128.0,
            cpus=0.5,
            routing_enabled=False,
            internal_port=8000,
            entrypoint_service="web",
            approved_ports=[approved],
        ),
        health_wait_timeout_s=30,
        health_poll_interval_s=2,
        retain_image_tags=2,
    )

    class _LocalGit:
        def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
            return proj_dir, "a" * 40

    inspector = DockerInspector()
    mgr = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=tmp_path / "keys",
        inspector=inspector,
        git_source=_LocalGit(),  # type: ignore[arg-type]
    )
    docker_client = docker.from_env(timeout=15)
    try:
        dep_res = mgr.deploy_stack(params_deploy)
        assert dep_res["derived_actual_state"] == "running_healthy"

        # Verify <app_id>_internal exists and hub_ingress is NOT attached
        inspected = inspector.inspect_stack(InspectStackParams(app_id=LIVE_APP_ID))
        assert inspected["apps"][0]["derived_actual_state"] == "running_healthy"
        for c in inspected["apps"][0]["containers"]:
            assert f"{LIVE_APP_ID}_internal" in c["networks"]
            assert "hub_ingress" not in c["networks"]

        # stop_stack preserves named volume
        mgr.stop_stack(StopStackParams(app_row_id="row-live-1", app_id=LIVE_APP_ID))
        vols_after_stop = [
            v.name for v in docker_client.volumes.list(
                filters={"label": [f"lovshik.hub.app_id={LIVE_APP_ID}"]}
            )
        ]
        assert vols_after_stop, "Named volume must survive stop_stack!"

        # purge_stack removes containers, network, volume, and project dir
        purge_res = mgr.purge_stack(
            PurgeStackParams(
                app_row_id="row-live-1",
                app_id=LIVE_APP_ID,
                remove_volumes=True,
                remove_images=True,
                remove_project_dir=True,
            )
        )
        assert purge_res["removed_project_dir"] is True
        assert not proj_dir.exists()
        vols_after_purge = docker_client.volumes.list(
            filters={"label": [f"lovshik.hub.app_id={LIVE_APP_ID}"]}
        )
        assert vols_after_purge == []
    finally:
        # Ensure clean teardown even if an assertion failed mid-test.
        try:
            mgr.purge_stack(
                PurgeStackParams(
                    app_row_id="row-live-1",
                    app_id=LIVE_APP_ID,
                    remove_volumes=True,
                    remove_images=True,
                    remove_project_dir=True,
                )
            )
        except Exception:
            pass
        docker_client.close()
