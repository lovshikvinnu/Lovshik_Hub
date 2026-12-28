"""Opt-in live Docker 29.1.3 / Compose v2.40.3 / streaming leak verification gates (M4-T3)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import pytest
import yaml

from hub.agent.client import AgentClient, open_log_stream
from hub.agent.compose import (
    _dump_compose_override_yaml,
    build_override_document,
    verify_post_merge_compose_config,
)
from hub.agent.docker_inspect import DockerInspector
from hub.agent.log_redactor import LineLogRedactor, compile_exact_secrets_pattern
from hub.agent.logs import LogCollector
from hub.agent.protocol import (
    DeployStackParams,
    EffectiveConfig,
    GetTelemetryParams,
    ReadLogsParams,
    SourceSpec,
    StreamLogsParams,
)
from hub.agent.server import AgentServer, AgentServerConfig
from hub.agent.telemetry import TelemetryCollector

pytestmark = pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)

_LIVE_SECRET = "LiveLogSecret$99"
_BASE_COMPOSE = """
services:
  web:
    image: busybox:1.36
    command:
      - sh
      - -c
      - |
        i=0
        while true; do
          i=$((i + 1))
          echo "tick=$i secret=LiveLogSecret$99"
          sleep 0.3
        done
"""


class _LiveSecretProvider:
    def get_secret_redaction_pattern(self, _app_id: str):
        return compile_exact_secrets_pattern([_LIVE_SECRET])

    def clear_redaction_cache(self) -> None:
        pass


def test_live_compose_v2_json_keys_cgroup_v2_stream_leaks_and_telemetry(tmp_path: Path) -> None:
    app_id = "m4liveapp"
    project_name = f"hub-{app_id}"
    proj_dir = tmp_path / "projects" / app_id
    proj_dir.mkdir(parents=True)
    compose_path = proj_dir / "compose.yaml"
    compose_path.write_text(_BASE_COMPOSE, encoding="utf-8")
    override_path = tmp_path / "hub.override.yaml"

    params = DeployStackParams(
        action="deploy",
        app_row_id="row-m4live",
        app_id=app_id,
        deployment_id="abcdef12-3456-7890-abcd-ef1234567890",
        source=SourceSpec(
            type="git",
            source_url="https://github.com/example/m4live.git",
            source_ref="main",
            pinned_revision="a" * 40,
        ),
        manifest_yaml="schema_version: '1.0'\n",
        compose_yaml=_BASE_COMPOSE,
        effective_config=EffectiveConfig(
            memory_mb=128.0,
            cpus=0.5,
            routing_enabled=False,
            internal_port=8000,
            entrypoint_service="web",
        ),
    )
    override_doc, _tags = build_override_document(
        params=params,
        base_compose=yaml.safe_load(_BASE_COMPOSE),
        source_revision="a" * 40,
        default_pids_limit=256,
        max_pids_limit=1024,
        allow_container_swap=False,
    )
    override_path.write_text(_dump_compose_override_yaml(override_doc), encoding="utf-8")

    sock_dir = tmp_path / "sock"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "agent.sock"
    runtime_dir = tmp_path / "runtime"
    server: AgentServer | None = None
    srv_thread: threading.Thread | None = None

    try:
        # 1. Empirical Compose v2.40.3 `config --format json` probe (HQ Condition 4).
        cfg_proc = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                project_name,
                "--project-directory",
                str(proj_dir),
                "-f",
                str(compose_path),
                "-f",
                str(override_path),
                "config",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        parsed_cfg = json.loads(cfg_proc.stdout)
        web_cfg = parsed_cfg["services"]["web"]
        empirical_keys = {
            k: {"type": type(web_cfg.get(k)).__name__, "value": web_cfg.get(k)}
            for k in ("mem_limit", "memswap_limit", "cpus", "pids_limit")
        }
        print("EMPIRICAL_COMPOSE_JSON_KEYS:", json.dumps(empirical_keys, sort_keys=True))

        verify_post_merge_compose_config(
            config_json_text=cfg_proc.stdout,
            canonical_project_dir=proj_dir,
            effective_config=params.effective_config,
            max_memory_mb=2048,
            max_cpus=4.0,
            max_pids_limit=1024,
            allow_container_swap=False,
        )

        # 2. Bring up busybox:1.36 container and verify cgroup v2 enforcement via docker inspect.
        subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                project_name,
                "--project-directory",
                str(proj_dir),
                "-f",
                str(compose_path),
                "-f",
                str(override_path),
                "up",
                "-d",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        time.sleep(1.0)
        cid_proc = subprocess.run(
            ["docker", "ps", "-q", "--filter", f"label=lovshik.hub.app_id={app_id}"],
            capture_output=True,
            text=True,
            check=True,
        )
        cid = cid_proc.stdout.strip().splitlines()[0]
        insp_proc = subprocess.run(
            ["docker", "inspect", cid],
            capture_output=True,
            text=True,
            check=True,
        )
        hc = json.loads(insp_proc.stdout)[0]["HostConfig"]
        assert hc["Memory"] == 128 * 1024 * 1024
        assert hc["MemorySwap"] == hc["Memory"]
        assert hc["NanoCpus"] == 500_000_000
        assert hc["PidsLimit"] == 256
        print(
            "EMPIRICAL_HOST_CONFIG:",
            json.dumps(
                {
                    "Memory": hc["Memory"],
                    "MemorySwap": hc["MemorySwap"],
                    "NanoCpus": hc["NanoCpus"],
                    "PidsLimit": hc["PidsLimit"],
                },
                sort_keys=True,
            ),
        )

        # 3. Start real AgentServer over AF_UNIX with real LogCollector & TelemetryCollector.
        redactor = LineLogRedactor()
        inspector = DockerInspector()
        log_collector = LogCollector(
            secret_provider=_LiveSecretProvider(),
            log_redactor=redactor,
            max_duration_s=60,
            idle_timeout_s=30,
            heartbeat_s=5.0,
        )
        telemetry_collector = TelemetryCollector(
            data_dir=tmp_path / "data",
            projects_root=tmp_path / "projects",
            inspector=inspector,
            cache_ttl_s=1.0,
        )
        cfg = AgentServerConfig(
            socket_path=sock_path,
            runtime_dir=runtime_dir,
            env="development",
            allowed_peer_uids=frozenset({os.getuid()}),
        )
        server = AgentServer(
            cfg,
            inspector=inspector,
            secret_provider=_LiveSecretProvider(),
            log_collector=log_collector,
            telemetry_collector=telemetry_collector,
        )
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.05)

        client = AgentClient(sock_path)
        logs_res = client.read_logs(ReadLogsParams(app_id=app_id, tail=20), request_id="live-read")
        assert logs_res["entries"]
        assert _LIVE_SECRET not in json.dumps(logs_res)
        assert "[REDACTED]" in json.dumps(logs_res)

        tel_res = client.get_telemetry(
            GetTelemetryParams(include_apps=True, app_id=app_id),
            request_id="live-tel",
        )
        assert tel_res["docker"]["reachable"] is True
        assert tel_res["docker"]["cgroup_version"] == "2"
        assert tel_res["docker"]["mem_limit_supported"] is True
        assert tel_res["docker"]["swap_limit_supported"] is True
        assert tel_res["docker"]["pids_limit_supported"] is True
        assert tel_res["host"]["memory"]["total_bytes"] > 0
        app_cont = tel_res["apps"][0]["containers"][0]
        assert app_cont["mem_limit_bytes"] == 128 * 1024 * 1024
        assert app_cont["pids_limit"] == 256
        assert app_cont["uptime_seconds"] is not None

        # 4. HQ Condition 3: 5 sequential connect -> live redacted line -> disconnect leak check.
        def _count_log_reader_threads() -> int:
            return sum(1 for t in threading.enumerate() if t.name.startswith("log-reader-"))

        def _count_fds() -> int:
            return len(os.listdir("/proc/self/fd"))

        fd_counts: list[int] = []

        async def _five_cycles() -> None:
            for cycle in range(5):
                stream = await open_log_stream(
                    sock_path,
                    StreamLogsParams(app_id=app_id, tail=2),
                    request_id=f"live-stream-{cycle}",
                )
                try:
                    got_live = False
                    async for frame in stream.iter_frames():
                        if frame.type == "log":
                            assert _LIVE_SECRET not in frame.data["message"]
                            assert "[REDACTED]" in frame.data["message"]
                            got_live = True
                            break
                    assert got_live
                finally:
                    await stream.aclose()

                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if _count_log_reader_threads() == 0 and not server._active_streams_by_app:  # type: ignore[union-attr]
                        break
                    time.sleep(0.05)
                assert _count_log_reader_threads() == 0
                assert not server._active_streams_by_app  # type: ignore[union-attr]
                fd_counts.append(_count_fds())

        asyncio.run(_five_cycles())
        print("LIVE_STREAM_FD_COUNTS:", fd_counts)
        assert fd_counts[-1] <= fd_counts[0] + 4
    finally:
        if server is not None:
            server.request_stop()
        if srv_thread is not None:
            srv_thread.join(timeout=5.0)
        subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                project_name,
                "--project-directory",
                str(proj_dir),
                "-f",
                str(compose_path),
                "-f",
                str(override_path),
                "down",
                "--volumes",
                "--remove-orphans",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
