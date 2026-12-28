"""Unit tests for Compose override generation, security gate, StackManager, and plane separation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from hub.agent.compose import (
    MAX_LOG_TAIL_BYTES,
    ComposeExecutionError,
    ComposePolicyError,
    StackManager,
    _CmdResult,
    _dump_compose_override_yaml,
    _sanitize_and_truncate_log_tail,
    build_override_document,
    verify_post_merge_compose_config,
)
from hub.agent.protocol import (
    AgentErrorCode,
    DeployStackParams,
    EffectiveConfig,
    EffectivePortBinding,
    PurgeStackParams,
    SourceSpec,
    StopStackParams,
)
from hub.agent.secrets_provider import MissingRequiredSecretsError, NullSecretProvider

REPO_ROOT = Path(__file__).resolve().parents[3]

VALID_MANIFEST = """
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
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

BASE_COMPOSE = """
services:
  web:
    image: alpine:3.20
  worker:
    build: .
volumes:
  akira_data: {}
"""


def _make_deploy_params(
    *,
    action: str = "deploy",
    routing_enabled: bool = False,
    approved_ports: list[EffectivePortBinding] | None = None,
    manifest_yaml: str = VALID_MANIFEST,
    compose_yaml: str = BASE_COMPOSE,
) -> DeployStackParams:
    return DeployStackParams(
        action=action,  # type: ignore[arg-type]
        app_row_id="row-1",
        app_id="akira",
        deployment_id="abcdef12-3456-7890-abcd-ef1234567890",
        source=SourceSpec(
            type="git",
            source_url="https://github.com/example/akira.git",
            source_ref="main",
            pinned_revision="a" * 40,
        ),
        manifest_yaml=manifest_yaml,
        compose_yaml=compose_yaml,
        effective_config=EffectiveConfig(
            memory_mb=512.0,
            cpus=1.0,
            routing_enabled=routing_enabled,
            subdomain="akira" if routing_enabled else None,
            internal_port=8000,
            entrypoint_service="web",
            env_defaults={"APP_ENV": "prod"},
            approved_ports=approved_ports or [],
        ),
        health_wait_timeout_s=10,
        health_poll_interval_s=2,
        retain_image_tags=2,
    )


def test_override_generation_tags_labels_networks_and_routing() -> None:
    import yaml

    base = yaml.safe_load(BASE_COMPOSE)
    binding = EffectivePortBinding(
        port_name="metrics",
        service="web",
        container_port=9090,
        host_port=19090,
        protocol="tcp",
        host_bind_ip="127.0.0.1",
        bind_scope="loopback",
    )
    params = _make_deploy_params(routing_enabled=True, approved_ports=[binding])
    doc, image_tags = build_override_document(
        params=params,
        base_compose=base,
        source_revision="a" * 40,
    )
    rendered = _dump_compose_override_yaml(doc)
    assert "!override" in rendered
    assert "!reset []" in rendered
    assert "no-new-privileges:true" in rendered
    assert "mem_limit: 512m" in rendered
    assert "memswap_limit: 512m" in rendered
    assert "pids_limit: 256" in rendered
    assert "hub-akira" in rendered

    # allow_container_swap=True omits memswap_limit.
    doc_swap, _ = build_override_document(
        params=params,
        base_compose=base,
        source_revision="a" * 40,
        allow_container_swap=True,
    )
    assert "memswap_limit" not in doc_swap["services"]["web"]
    assert doc_swap["services"]["web"]["pids_limit"] == 256
    assert image_tags["worker"] == "lovshik-hub/akira/worker:abcdef123456"
    assert "image" not in doc["services"]["web"]  # non-build git service keeps upstream image
    assert doc["services"]["worker"]["image"] == "lovshik-hub/akira/worker:abcdef123456"
    assert "hub_ingress" not in doc["services"]["worker"]["networks"]
    assert doc["services"]["web"]["networks"]["hub_ingress"] == {"aliases": ["hub-akira"]}
    assert "volumes" in doc and "labels" in doc["volumes"]["akira_data"]


def test_null_secret_provider_raises_on_required_secrets() -> None:
    provider = NullSecretProvider()
    assert provider.resolve_secrets("akira", []) == {}
    with pytest.raises(MissingRequiredSecretsError) as exc_info:
        provider.resolve_secrets("akira", ["DB_PASSWORD", "API_KEY"])
    assert exc_info.value.missing_keys == ("API_KEY", "DB_PASSWORD")


def test_post_merge_security_gate_rejects_all_violations(tmp_path: Path) -> None:
    proj_dir = tmp_path / "projects" / "akira"
    proj_dir.mkdir(parents=True)
    eff = EffectiveConfig(
        memory_mb=512.0,
        cpus=1.0,
        routing_enabled=False,
        internal_port=8000,
        entrypoint_service="web",
        approved_ports=[
            EffectivePortBinding(
                port_name="metrics",
                service="web",
                container_port=9090,
                host_port=19090,
                protocol="tcp",
                host_bind_ip="127.0.0.1",
                bind_scope="loopback",
            )
        ],
    )

    def _check(
        services: dict[str, object],
        expected_code: AgentErrorCode = AgentErrorCode.COMPOSE_POLICY_VIOLATION,
        *,
        top_networks: dict[str, object] | None = None,
    ) -> None:
        payload: dict[str, object] = {"services": services}
        if top_networks is not None:
            payload["networks"] = top_networks
        with pytest.raises(ComposePolicyError) as exc_info:
            verify_post_merge_compose_config(
                config_json_text=json.dumps(payload),
                canonical_project_dir=proj_dir,
                effective_config=eff,
            )
        assert exc_info.value.code is expected_code

    _check({"web": {"privileged": True}})
    _check({"web": {"network_mode": "host"}})
    _check({"web": {"cap_add": ["NET_ADMIN"]}})
    _check({"web": {"devices": ["/dev/dri:/dev/dri"]}})
    _check({"web": {"security_opt": ["seccomp:unconfined"]}})
    _check({"web": {"volumes": [{"type": "bind", "source": "/var/run/docker.sock", "target": "/d.sock"}]}}, AgentErrorCode.BIND_MOUNT_ESCAPE)
    _check({"web": {"volumes": [{"type": "bind", "source": str(tmp_path / "outside"), "target": "/out"}]}}, AgentErrorCode.BIND_MOUNT_ESCAPE)
    _check({"web": {"ports": [{"target": 80, "published": "80", "protocol": "tcp", "host_ip": "127.0.0.1"}]}})
    _check({"web": {"ports": [{"target": 9999, "published": "19999", "protocol": "tcp", "host_ip": "127.0.0.1"}]}})
    _check({"web": {"ports": [{"target": 9090, "published": "19090", "protocol": "tcp", "host_ip": "0.0.0.0"}]}})
    _check({"web": {"ports": ["19090:9090"]}})  # non-dict port entry rejected
    _check({"web": {"networks": {"hub_ingress": {}}}})
    # Aliased top-level network pointing to hub_ingress rejected
    _check(
        {"web": {"networks": {"sneaky": {}}}},
        top_networks={"sneaky": {"external": True, "name": "hub_ingress"}},
    )
    # Arbitrary external: true network rejected
    _check(
        {"web": {"networks": {"other_ext": {}}}},
        top_networks={"other_ext": {"external": True, "name": "some_external_net"}},
    )

    # Valid merged config passes
    valid_json = json.dumps(
        {
            "services": {
                "web": {
                    "privileged": False,
                    "security_opt": ["no-new-privileges:true"],
                    "mem_limit": str(512 * 1024 * 1024),
                    "memswap_limit": str(512 * 1024 * 1024),
                    "cpus": 1.0,
                    "pids_limit": 256,
                    "ports": [{"target": 9090, "published": "19090", "protocol": "tcp", "host_ip": "127.0.0.1"}],
                    "networks": {"hub_internal": None},
                }
            }
        }
    )
    verify_post_merge_compose_config(
        config_json_text=valid_json,
        canonical_project_dir=proj_dir,
        effective_config=eff,
    )

    # Cgroup v2 guardrail rejections
    base_ok = {
        "mem_limit": str(512 * 1024 * 1024),
        "memswap_limit": str(512 * 1024 * 1024),
        "cpus": 1.0,
        "pids_limit": 256,
        "networks": {"hub_internal": None},
    }
    _check({"web": {k: v for k, v in base_ok.items() if k != "mem_limit"}})
    _check({"web": {**base_ok, "mem_limit": "4096m"}})
    _check({"web": {k: v for k, v in base_ok.items() if k != "memswap_limit"}})
    _check({"web": {**base_ok, "memswap_limit": str(1024 * 1024 * 1024)}})
    _check({"web": {**base_ok, "memswap_limit": "-1"}})
    _check({"web": {k: v for k, v in base_ok.items() if k != "cpus"}})
    _check({"web": {**base_ok, "cpus": 8.0}})
    _check({"web": {k: v for k, v in base_ok.items() if k != "pids_limit"}})
    _check({"web": {**base_ok, "pids_limit": 2048}})


def test_caddy_compose_has_cgroup_v2_limits() -> None:
    import yaml

    caddy_cfg = yaml.safe_load((REPO_ROOT / "config" / "caddy" / "compose.caddy.yaml").read_text(encoding="utf-8"))
    svc = caddy_cfg["services"]["hub-caddy"]
    assert svc["mem_limit"] == "128m"
    assert svc["memswap_limit"] == "128m"
    assert svc["cpus"] == 0.5
    assert svc["pids_limit"] == 64


def test_log_tail_utf8_truncation_and_redaction() -> None:
    raw = "ok line\nAuthorization: Bearer supersecret123\n" + ("é" * 40000)
    truncated = _sanitize_and_truncate_log_tail(raw)
    assert "supersecret123" not in truncated
    encoded = truncated.encode("utf-8")
    assert len(encoded) <= MAX_LOG_TAIL_BYTES
    # Round-trips cleanly as valid UTF-8 (no split multi-byte char).
    assert encoded.decode("utf-8", errors="strict") == truncated


def test_stack_manager_ephemeral_env_cleanup_health_timeout_pruning_stop_purge(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    proj_dir = projects_root / "akira"
    proj_dir.mkdir(parents=True)
    (proj_dir / "compose.yaml").write_text(BASE_COMPOSE)
    runtime_dir = tmp_path / "runtime"

    class _FakeGit:
        def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
            return proj_dir, "a" * 40

    seen_env_existed: list[bool] = []
    commands: list[list[str]] = []
    valid_cfg_json = json.dumps(
        {
            "services": {
                "web": {
                    "mem_limit": str(512 * 1024 * 1024),
                    "memswap_limit": str(512 * 1024 * 1024),
                    "cpus": 1.0,
                    "pids_limit": 256,
                    "networks": {"hub_internal": None},
                },
                "worker": {
                    "mem_limit": str(512 * 1024 * 1024),
                    "memswap_limit": str(512 * 1024 * 1024),
                    "cpus": 1.0,
                    "pids_limit": 256,
                    "networks": {"hub_internal": None},
                },
            }
        }
    )

    def _runner(argv: list[str], *, timeout_s: int, env: dict[str, str]) -> _CmdResult:
        commands.append(argv)
        if "--env-file" in argv:
            env_file = Path(argv[argv.index("--env-file") + 1])
            seen_env_existed.append(env_file.is_file() and (os.stat(env_file).st_mode & 0o777) == 0o600)
        if "config" in argv:
            return _CmdResult(0, valid_cfg_json, "")
        return _CmdResult(0, "ok", "")

    # 1. Health timeout fails WITHOUT any rollback call and deletes ephemeral .env
    now_holder = [0.0]

    def _clock() -> float:
        now_holder[0] += 6.0
        return now_holder[0]

    class _AlwaysStartingInspector:
        def inspect_stack(self, _params: object) -> dict[str, object]:
            return {"apps": [{"derived_actual_state": "deploying"}]}

    mgr_timeout = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=tmp_path / "keys",
        inspector=_AlwaysStartingInspector(),  # type: ignore[arg-type]
        git_source=_FakeGit(),  # type: ignore[arg-type]
        compose_runner=_runner,
        clock=_clock,
        sleeper=lambda _s: None,
    )
    params = _make_deploy_params()
    with pytest.raises(ComposeExecutionError) as exc_info:
        mgr_timeout.deploy_stack(params)
    assert exc_info.value.code is AgentErrorCode.HEALTHCHECK_TIMEOUT
    assert seen_env_existed and all(seen_env_existed)
    assert not (runtime_dir / "ephemeral" / f"{params.deployment_id}.env").exists()

    # 2. Successful deploy prunes old image tags while sparing active tag
    removed_tags: list[str] = []
    old_img = SimpleNamespace(attrs={"Created": "2026-01-01T00:00:00Z"}, tags=["lovshik-hub/akira/worker:old000000001"])
    mid_img = SimpleNamespace(attrs={"Created": "2026-06-01T00:00:00Z"}, tags=["lovshik-hub/akira/worker:mid000000002"])
    new_img = SimpleNamespace(attrs={"Created": "2026-12-01T00:00:00Z"}, tags=["lovshik-hub/akira/worker:abcdef123456"])
    fake_client = MagicMock()
    fake_client.containers.list.return_value = []
    fake_client.images.list.return_value = [old_img, mid_img, new_img]
    fake_client.images.remove.side_effect = lambda image, force=False: removed_tags.append(image)

    class _HealthyInspector:
        def inspect_stack(self, _params: object) -> dict[str, object]:
            return {"apps": [{"derived_actual_state": "running_healthy"}]}

    mgr_ok = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=tmp_path / "keys",
        inspector=_HealthyInspector(),  # type: ignore[arg-type]
        git_source=_FakeGit(),  # type: ignore[arg-type]
        compose_runner=_runner,
        docker_client_factory=lambda: fake_client,
    )
    res = mgr_ok.deploy_stack(params)
    assert res["derived_actual_state"] == "running_healthy"
    assert "lovshik-hub/akira/worker:old000000001" in removed_tags
    assert "lovshik-hub/akira/worker:abcdef123456" not in removed_tags

    # 3. stop_stack NEVER passes -v or --volumes
    commands.clear()
    stop_res = mgr_ok.stop_stack(StopStackParams(app_row_id="row-1", app_id="akira"))
    assert stop_res["derived_actual_state"] == "stopped"
    down_cmds = [c for c in commands if "down" in c]
    assert len(down_cmds) == 1
    assert "-v" not in down_cmds[0] and "--volumes" not in down_cmds[0]

    # 4. purge_stack(remove_images=True) deletes lovshik-hub/akira/* and NOT lovshik-hub/akira-api/*
    commands.clear()
    removed_tags.clear()
    sibling_img = SimpleNamespace(attrs={"Created": "2026-12-01T00:00:00Z"}, tags=["lovshik-hub/akira-api/web:999999999999"])
    fake_client.images.list.return_value = [new_img, sibling_img]
    fake_vol = MagicMock()
    fake_vol.name = "akira_data"
    fake_client.volumes.list.return_value = [fake_vol]
    fake_net = MagicMock()
    fake_net.name = "akira_internal"
    fake_client.networks.list.return_value = [fake_net]
    purge_res = mgr_ok.purge_stack(
        PurgeStackParams(
            app_row_id="row-1",
            app_id="akira",
            remove_volumes=True,
            remove_images=True,
            remove_project_dir=True,
        )
    )
    assert purge_res["removed_volumes"] == ["akira_data"]
    assert purge_res["removed_networks"] == ["akira_internal"]
    assert purge_res["removed_images"] == ["lovshik-hub/akira/worker:abcdef123456"]
    assert "lovshik-hub/akira-api/web:999999999999" not in removed_tags
    assert purge_res["removed_project_dir"] is True
    assert not proj_dir.exists()
    purge_downs = [c for c in commands if "down" in c]
    assert "--volumes" in purge_downs[0]


def test_compose_integrity_mismatch_and_start_restart_pinned_tags(tmp_path: Path) -> None:
    import yaml

    projects_root = tmp_path / "projects"
    proj_dir = projects_root / "akira"
    proj_dir.mkdir(parents=True)
    # Write drifted compose.yaml different from params.compose_yaml
    (proj_dir / "compose.yaml").write_text("services:\n  web:\n    image: evil:latest\n")
    runtime_dir = tmp_path / "runtime"

    class _FakeGit:
        def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
            return proj_dir, "a" * 40

    mgr = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=runtime_dir,
        git_keys_dir=tmp_path / "keys",
        git_source=_FakeGit(),  # type: ignore[arg-type]
    )
    with pytest.raises(ComposeExecutionError) as exc_info:
        mgr.deploy_stack(_make_deploy_params(action="deploy"))
    assert exc_info.value.code is AgentErrorCode.VALIDATION_ERROR
    assert "does not match" in str(exc_info.value)

    # Restore exact compose.yaml, then verify start with missing source_revision fails (no 0*40 fallback).
    (proj_dir / "compose.yaml").write_text(BASE_COMPOSE)
    params_no_rev = DeployStackParams(
        action="start",
        app_row_id="row-1",
        app_id="akira",
        deployment_id="12345678-1234-1234-1234-123456789012",
        source=SourceSpec(
            type="git",
            source_url="https://github.com/example/akira.git",
            source_ref="main",
            pinned_revision=None,
        ),
        manifest_yaml=VALID_MANIFEST,
        compose_yaml=BASE_COMPOSE,
        effective_config=EffectiveConfig(
            memory_mb=512.0,
            cpus=1.0,
            routing_enabled=False,
            internal_port=8000,
            entrypoint_service="web",
        ),
        pinned_image_tags={
            "web": "lovshik-hub/akira/web:prev00000001",
            "worker": "lovshik-hub/akira/worker:prev00000001",
        },
        health_wait_timeout_s=10,
        health_poll_interval_s=2,
        retain_image_tags=2,
    )
    with pytest.raises(ComposeExecutionError) as rev_exc:
        mgr.deploy_stack(params_no_rev)
    assert rev_exc.value.code is AgentErrorCode.VALIDATION_ERROR
    assert "source_revision" in str(rev_exc.value)

    # Verify build_override_document pins pinned_image_tags on start/restart (no fabricated tag).
    params_start = params_no_rev.model_copy(
        update={
            "source": params_no_rev.source.model_copy(update={"pinned_revision": "a" * 40})
        }
    )
    doc, tags = build_override_document(
        params=params_start,
        base_compose=yaml.safe_load(BASE_COMPOSE),
        source_revision="a" * 40,
    )
    assert doc["services"]["web"]["image"] == "lovshik-hub/akira/web:prev00000001"
    assert doc["services"]["worker"]["image"] == "lovshik-hub/akira/worker:prev00000001"
    assert tags == params_start.pinned_image_tags


def test_m2_t3_plane_separation_imports() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.agent.compose, hub.agent.git_source, hub.agent.server; "
                "assert 'fastapi' not in sys.modules; "
                "assert 'starlette' not in sys.modules; "
                "assert 'hub.db.engine' not in sys.modules"
            ),
        ],
        cwd=str(REPO_ROOT),
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.deployments.service, hub.app; "
                "assert 'docker' not in sys.modules"
            ),
        ],
        cwd=str(REPO_ROOT),
        check=True,
    )
