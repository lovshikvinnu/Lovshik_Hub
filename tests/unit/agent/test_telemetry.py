"""Unit tests for TelemetryCollector host metrics, container stats, caching, and warning rules."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

from hub.agent.docker_inspect import LABEL_APP_ID, LABEL_COMPOSE_SERVICE, LABEL_MANAGED
from hub.agent.protocol import GetTelemetryParams
from hub.agent.telemetry import TelemetryCollector


def _write_proc(proc_dir: Path, *, cpu_line: str, total_kb: int, avail_kb: int) -> None:
    proc_dir.mkdir(parents=True, exist_ok=True)
    (proc_dir / "stat").write_text(f"{cpu_line}\n", encoding="utf-8")
    (proc_dir / "meminfo").write_text(
        f"MemTotal:       {total_kb} kB\n"
        f"MemFree:        {avail_kb // 2} kB\n"
        f"MemAvailable:   {avail_kb} kB\n"
        f"SwapTotal:      0 kB\n"
        f"SwapFree:       0 kB\n",
        encoding="utf-8",
    )
    (proc_dir / "uptime").write_text("1234.56 4000.0\n", encoding="utf-8")


class _FakeStatsContainer:
    def __init__(
        self,
        *,
        cid: str,
        service: str,
        state: str = "running",
        restart_count: int = 0,
        oom_killed: bool = False,
        started_at: str = "2026-12-28T09:59:00Z",
        mem_limit: int = 512 * 1024 * 1024,
        stats_payload: dict[str, Any] | None = None,
        reject_one_shot: bool = False,
    ) -> None:
        self.id = cid
        self.name = f"akira-{service}-1"
        self.status = state
        self.attrs = {
            "Id": cid,
            "Name": f"/akira-{service}-1",
            "RestartCount": restart_count,
            "Config": {
                "Labels": {
                    LABEL_MANAGED: "true",
                    LABEL_APP_ID: "akira",
                    LABEL_COMPOSE_SERVICE: service,
                },
                "Env": ["LEAK_CHECK=SUPER_SECRET"],
                "Cmd": ["secret-cmd"],
                "Args": ["--secret"],
            },
            "Mounts": [{"Type": "bind", "Source": "/secret/host/path", "Destination": "/app"}],
            "State": {
                "Status": state,
                "OOMKilled": oom_killed,
                "ExitCode": 0 if state == "running" else 137,
                "StartedAt": started_at,
                "Health": {"Status": "healthy"},
            },
            "HostConfig": {
                "Memory": mem_limit,
                "NanoCpus": 1_000_000_000,
                "PidsLimit": 256,
            },
        }
        self._stats_payload = stats_payload or {}
        self._reject_one_shot = reject_one_shot
        self.stats_calls = 0

    def stats(self, **kwargs: Any) -> dict[str, Any]:
        if self._reject_one_shot and "one_shot" in kwargs:
            raise TypeError("unexpected keyword argument 'one_shot'")
        self.stats_calls += 1
        return self._stats_payload


class _FakeInspector:
    def __init__(self) -> None:
        self.calls = 0

    def ping(self) -> dict[str, Any]:
        self.calls += 1
        return {
            "docker_reachable": True,
            "docker_version": "27.0.0",
            "docker_api_version": "1.46",
            "compose_available": True,
            "compose_version": "2.40.3",
            "caddy_reachable": True,
            "caddy_status": "running",
        }


class _FakeDockerClient:
    def __init__(self, containers: list[_FakeStatsContainer], caddy: Any = None) -> None:
        self._containers = containers
        self._caddy = caddy

        class _Containers:
            def __init__(self, outer: _FakeDockerClient) -> None:
                self._outer = outer

            def list(self, *, all: bool = True, filters: dict[str, Any] | None = None):
                del all, filters
                return self._outer._containers

            def get(self, _name: str):
                if self._outer._caddy is not None:
                    return self._outer._caddy
                not_found_cls = type("NotFound", (Exception,), {"__module__": "docker.errors"})
                raise not_found_cls("missing")

        self.containers = _Containers(self)

    def info(self) -> dict[str, Any]:
        return {
            "CgroupDriver": "systemd",
            "CgroupVersion": 2,
            "MemoryLimit": True,
            "SwapLimit": True,
            "PidsLimit": True,
        }

    def close(self) -> None:
        pass


def test_telemetry_cpu_delta_inactive_file_oneshot_fallback_and_warnings(tmp_path: Path) -> None:
    proc_dir = tmp_path / "proc"
    data_dir = tmp_path / "data"
    projects_dir = tmp_path / "projects"
    _write_proc(proc_dir, cpu_line="cpu  100 0 100 800 0", total_kb=4096 * 1024, avail_kb=1000 * 1024)

    now_epoch = 1798452000.0  # 2026-12-28T10:00:00Z
    # 500 MB usage minus 100 MB inactive_file = 400 MB effective on 512 MB limit -> 78.12%
    # Second container hits 96% mem + oom_killed + restart loop + rejects one_shot kwarg.
    c_healthy = _FakeStatsContainer(
        cid="111111111111aaaa",
        service="web",
        mem_limit=512 * 1024 * 1024,
        stats_payload={
            "memory_stats": {
                "usage": 500 * 1024 * 1024,
                "limit": 512 * 1024 * 1024,
                "stats": {"inactive_file": 100 * 1024 * 1024},
            },
            "cpu_stats": {"cpu_usage": {"total_usage": 1_000}, "system_cpu_usage": 10_000, "online_cpus": 2},
            "pids_stats": {"current": 12, "limit": 256},
            "networks": {"eth0": {"rx_bytes": 1024, "tx_bytes": 2048}},
        },
    )
    c_bad = _FakeStatsContainer(
        cid="222222222222bbbb",
        service="worker",
        restart_count=4,
        oom_killed=True,
        started_at="2026-12-28T09:59:30Z",
        mem_limit=100 * 1024 * 1024,
        reject_one_shot=True,
        stats_payload={
            "memory_stats": {
                "usage": 96 * 1024 * 1024,
                "limit": 100 * 1024 * 1024,
                "stats": {},
            },
            "cpu_stats": {"cpu_usage": {"total_usage": 2_000}, "system_cpu_usage": 10_000, "online_cpus": 1},
        },
    )
    c_stopped = _FakeStatsContainer(cid="333333333333cccc", service="cron", state="exited")
    caddy = SimpleNamespace(status="running", attrs={"State": {"Status": "running", "StartedAt": "2026-12-28T09:50:00Z"}})

    mono = [0.0]

    def _statvfs(_path: str):
        # 85% disk usage -> warning
        return SimpleNamespace(f_blocks=1000, f_bavail=150, f_frsize=4096)

    def _stat(_path: Path):
        # All mounts share same st_dev -> DISK_USAGE_HIGH must be deduplicated!
        return SimpleNamespace(st_dev=42)

    inspector = _FakeInspector()
    collector = TelemetryCollector(
        data_dir=data_dir,
        projects_root=projects_dir,
        inspector=inspector,  # type: ignore[arg-type]
        client_factory=lambda: _FakeDockerClient([c_healthy, c_bad, c_stopped], caddy=caddy),
        cache_ttl_s=5.0,
        host_memory_reserve_mb=1536,
        restart_loop_threshold=3,
        proc_dir=proc_dir,
        clock=lambda: mono[0],
        wall_clock=lambda: now_epoch,
        statvfs_fn=_statvfs,
        stat_fn=_stat,
        loadavg_fn=lambda: (0.5, 0.4, 0.3),
    )

    # Cold sample: CPU% is None (no sleep!).
    snap1 = collector.get_telemetry(GetTelemetryParams(include_apps=True))
    assert snap1["host"]["cpu_percent"] is None
    assert snap1["host"]["memory"]["available_bytes"] == 1000 * 1024 * 1024
    assert c_stopped.stats_calls == 0
    assert c_bad.stats_calls == 1

    # No raw host paths or sensitive container fields anywhere in JSON output.
    rendered = json.dumps(snap1)
    assert str(tmp_path) not in rendered
    assert "SUPER_SECRET" not in rendered
    assert "secret-cmd" not in rendered
    assert "/secret/host/path" not in rendered

    # Disk dedup check: data and projects share st_dev=42 with '/'.
    disks_by_mount = {d["mount"]: d for d in snap1["host"]["disks"]}
    assert disks_by_mount["/"]["same_fs_as_root"] is False
    assert disks_by_mount["data"]["same_fs_as_root"] is True
    assert disks_by_mount["projects"]["same_fs_as_root"] is True
    disk_warns = [w for w in snap1["warnings"] if w["code"] == "DISK_USAGE_HIGH"]
    assert len(disk_warns) == 1
    assert disk_warns[0]["severity"] == "warning"

    # Memory inactive_file subtraction check.
    web = next(c for c in snap1["apps"][0]["containers"] if c["service"] == "web")
    assert web["mem_usage_bytes"] == 400 * 1024 * 1024
    assert web["mem_percent"] == 78.12

    warn_codes = {(w["code"], w["severity"]) for w in snap1["warnings"]}
    assert ("OOM_KILLED", "critical") in warn_codes
    assert ("RESTART_LOOP", "critical") in warn_codes
    assert ("CONTAINER_MEMORY_HIGH", "critical") in warn_codes
    assert ("HOST_MEMORY_PRESSURE", "critical") in warn_codes

    # Advance past TTL with updated CPU counters -> warm delta computed.
    mono[0] = 6.0
    _write_proc(proc_dir, cpu_line="cpu  200 0 100 900 0", total_kb=4096 * 1024, avail_kb=2000 * 1024)
    c_healthy._stats_payload["cpu_stats"] = {
        "cpu_usage": {"total_usage": 2_000},
        "system_cpu_usage": 14_000,
        "online_cpus": 2,
    }
    snap2 = collector.get_telemetry(GetTelemetryParams(include_apps=True))
    # Host delta: d_total=200, d_idle=100 -> 50.0%
    assert snap2["host"]["cpu_percent"] == 50.0
    web2 = next(c for c in snap2["apps"][0]["containers"] if c["service"] == "web")
    # Container delta: (1000 / 4000) * 2 * 100 = 50.0%
    assert web2["cpu_percent"] == 50.0


def test_telemetry_single_flight_ttl_cache_coalesces_concurrent_calls(tmp_path: Path) -> None:
    proc_dir = tmp_path / "proc"
    _write_proc(proc_dir, cpu_line="cpu  100 0 100 800 0", total_kb=4096 * 1024, avail_kb=3000 * 1024)
    inspector = _FakeInspector()
    entered = threading.Event()

    def _slow_factory():
        entered.set()
        time.sleep(0.1)
        return _FakeDockerClient([])

    collector = TelemetryCollector(
        data_dir=tmp_path / "data",
        projects_root=tmp_path / "projects",
        inspector=inspector,  # type: ignore[arg-type]
        client_factory=_slow_factory,
        cache_ttl_s=30.0,
        proc_dir=proc_dir,
    )
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _i: collector.get_telemetry(), range(6)))

    assert inspector.calls == 1
    assert all(r["collected_at"] == results[0]["collected_at"] for r in results)
