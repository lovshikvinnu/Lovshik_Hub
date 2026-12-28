"""Opt-in live SOPS + age + Docker Compose integration verification (disposable key)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from hub.agent.compose import ComposeExecutionError, StackManager, _default_compose_runner
from hub.agent.docker_inspect import DockerInspector
from hub.agent.protocol import DeployStackParams, EffectiveConfig, PurgeStackParams, SourceSpec
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker/SOPS opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

_APP_ID = "sops-e2e"
_SECRET_VALUE = "p@ss$WORD!#123"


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


def test_live_sops_age_compose_literal_escaping_scrubbing_and_purge(tmp_path: Path) -> None:
    # Generate a DISPOSABLE age key in tmp_path (NEVER touch ~/.lovshik-hub/age/keys.txt).
    age_dir = tmp_path / "age"
    age_dir.mkdir(mode=0o700)
    key_file = age_dir / "keys.txt"
    subprocess.run(["age-keygen", "-o", str(key_file)], check=True, capture_output=True)
    os.chmod(key_file, 0o600)
    recipient = subprocess.run(
        ["age-keygen", "-y", str(key_file)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    secrets_dir = tmp_path / "secrets"
    projects_root = tmp_path / "projects"
    runtime_dir = tmp_path / "runtime"
    git_keys_dir = tmp_path / "git_keys"
    git_keys_dir.mkdir(mode=0o700)

    secret_lock = PerAppSecretLock()
    provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        sops_binary="sops",
        age_key_file=key_file,
        age_recipients=(recipient,),
        forbidden_key_roots=(projects_root, runtime_dir, secrets_dir),
        secret_lock=secret_lock,
    )

    try:
        # 1. Real SOPS encrypt -> list_keys -> resolve_secrets -> delete_secret
        up = provider.upsert_secrets(_APP_ID, {"DB_PASSWORD": _SECRET_VALUE, "EXTRA_KEY": "extra-val"})
        assert up["configured_keys"] == ["DB_PASSWORD", "EXTRA_KEY"]
        enc_path = secrets_dir / f"{_APP_ID}.enc.yaml"
        assert (os.lstat(enc_path).st_mode & 0o777) == 0o600
        raw_enc = enc_path.read_text(encoding="utf-8")
        assert _SECRET_VALUE not in raw_enc
        assert "extra-val" not in raw_enc

        ls = provider.list_keys(_APP_ID)
        assert ls["configured_keys"] == ["DB_PASSWORD", "EXTRA_KEY"]
        assert ls["sops_available"] is True
        assert ls["age_key_ready"] is True

        assert provider.resolve_secrets(_APP_ID, ["DB_PASSWORD"]) == {
            "DB_PASSWORD": _SECRET_VALUE,
            "EXTRA_KEY": "extra-val",
        }

        d1 = provider.delete_secret(_APP_ID, "EXTRA_KEY")
        assert d1["deleted"] is True
        assert d1["configured_keys"] == ["DB_PASSWORD"]

        # 2. Real Docker Compose with busybox:1.36 verifying exact literal `$` + `#` delivery
        app_dir = projects_root / _APP_ID
        app_dir.mkdir(parents=True)
        compose_yaml = """services:
  web:
    image: busybox:1.36
    command: ["sh", "-c", "mkdir -p /www && echo ok > /www/health && httpd -f -p 8000 -h /www"]
    environment:
      DB_PASSWORD: ${DB_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "wget -qO- http://127.0.0.1:8000/health || exit 1"]
      interval: 1s
      timeout: 2s
      retries: 10
      start_period: 1s
"""
        (app_dir / "compose.yaml").write_text(compose_yaml, encoding="utf-8")
        manifest_yaml = f"""
schema_version: "1.0"
app:
  id: {_APP_ID}
  name: Sops E2E
  source:
    type: git
    repository_url: https://github.com/example/{_APP_ID}.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
env:
  required_secrets:
    - name: DB_PASSWORD
      description: test secret
healthcheck:
  path: /health
  interval_seconds: 5
  timeout_seconds: 2
  retries: 5
  start_period_seconds: 1
"""
        inspector = DockerInspector()
        mgr = StackManager(
            projects_root=projects_root,
            agent_runtime_dir=runtime_dir,
            git_keys_dir=git_keys_dir,
            inspector=inspector,
            secret_provider=provider,
            secret_lock=secret_lock,
        )
        dep_id = "dep-sops-live-1"
        params = DeployStackParams(
            action="restart",
            app_row_id="row-sops-e2e",
            app_id=_APP_ID,
            deployment_id=dep_id,
            source=SourceSpec(
                type="git",
                source_url=f"https://github.com/example/{_APP_ID}.git",
                source_ref="main",
                pinned_revision="a" * 40,
            ),
            manifest_yaml=manifest_yaml,
            compose_yaml=compose_yaml,
            effective_config=EffectiveConfig(
                memory_mb=128,
                cpus=0.5,
                internal_port=8000,
                entrypoint_service="web",
            ),
            pinned_image_tags={"web": "busybox:1.36"},
            health_wait_timeout_s=30,
            health_poll_interval_s=2,
        )
        res = mgr.deploy_stack(params)
        assert res["derived_actual_state"] == "running_healthy"
        assert not (runtime_dir / "ephemeral" / f"{dep_id}.env").exists()

        # Verify exact literal secret value arrived inside the running container env
        cid = subprocess.run(
            ["docker", "ps", "-q", "--filter", f"label=lovshik.hub.app_id={_APP_ID}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert cid
        env_out = subprocess.run(
            ["docker", "inspect", cid, "--format", "{{range .Config.Env}}{{println .}}{{end}}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert f"DB_PASSWORD={_SECRET_VALUE}" in env_out.splitlines()

        # 3. Verify failing compose stderr echoing the secret yields [REDACTED]
        def _leaking_runner(argv, **kwargs):
            r = _default_compose_runner(argv, **kwargs)
            if "up" in argv:
                from hub.agent.compose import _CmdResult
                return _CmdResult(1, "", f"simulated error echoing {_SECRET_VALUE}")
            return r

        mgr_fail = StackManager(
            projects_root=projects_root,
            agent_runtime_dir=runtime_dir,
            git_keys_dir=git_keys_dir,
            inspector=inspector,
            secret_provider=provider,
            secret_lock=secret_lock,
            compose_runner=_leaking_runner,
        )
        with pytest.raises(ComposeExecutionError) as exc_info:
            mgr_fail.deploy_stack(params.model_copy(update={"deployment_id": "dep-sops-live-2"}))
        assert _SECRET_VALUE not in exc_info.value.details["log_tail"]
        assert "[REDACTED]" in exc_info.value.details["log_tail"]

        # 4. purge_stack(remove_secrets=True) removes Docker resources + .enc.yaml
        purge_res = mgr.purge_stack(
            PurgeStackParams(app_row_id="row-sops-e2e", app_id=_APP_ID, remove_secrets=True)
        )
        assert purge_res["removed_secrets_file"] is True
        assert not enc_path.exists()
    finally:
        _cleanup_docker_app(_APP_ID)
