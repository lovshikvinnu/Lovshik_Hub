"""Non-blocking cached Linux host and managed-container telemetry collector.

Plane-separation rule:
- Must NEVER import FastAPI, Starlette, SQLAlchemy, ``hub.api.*``, or ``hub.db.engine``.
- ``docker`` SDK is imported lazily inside ``_default_docker_client_factory`` only.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any

from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_COMPOSE_SERVICE,
    LABEL_MANAGED,
    DockerInspector,
    DockerUnavailableError,
    _default_docker_client_factory,
    _is_docker_not_found,
    _is_docker_sdk_error,
    _safe_close,
)
from hub.agent.protocol import GetTelemetryParams

logger = logging.getLogger(__name__)

_STATS_WORKERS = 4
_STATS_TIMEOUT_S = 3.0
_BYTES_PER_MB = 1024 * 1024


def _parse_proc_stat(text: str) -> tuple[int, int] | None:
    """Return ``(total_jiffies, idle_jiffies)`` from ``/proc/stat`` first ``cpu`` line."""
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()[1:]
            if len(parts) < 4:
                return None
            try:
                nums = [int(p) for p in parts]
            except ValueError:
                return None
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            return total, idle
    return None


def _parse_proc_meminfo(text: str) -> dict[str, int]:
    """Parse key memory counters (bytes) from ``/proc/meminfo``, preferring ``MemAvailable``."""
    kv_kb: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, rest = line.split(":", 1)
        tokens = rest.strip().split()
        if not tokens:
            continue
        try:
            kv_kb[k.strip()] = int(tokens[0])
        except ValueError:
            continue
    total_b = kv_kb.get("MemTotal", 0) * 1024
    avail_b = kv_kb.get("MemAvailable", kv_kb.get("MemFree", 0)) * 1024
    swap_total_b = kv_kb.get("SwapTotal", 0) * 1024
    swap_free_b = kv_kb.get("SwapFree", 0) * 1024
    used_b = max(0, total_b - avail_b)
    return {
        "total_bytes": total_b,
        "available_bytes": avail_b,
        "used_bytes": used_b,
        "swap_total_bytes": swap_total_b,
        "swap_used_bytes": max(0, swap_total_b - swap_free_b),
    }


def _nearest_existing_parent(path: Path) -> Path:
    cur = path
    while not os.path.exists(cur) and cur != cur.parent:
        cur = cur.parent
    return cur


def _parse_started_at_uptime_s(started_at: str | None, now_epoch: float) -> float | None:
    if not started_at or started_at.startswith("0001-01-01"):
        return None
    norm = started_at[:-1] + "+00:00" if started_at.endswith("Z") else started_at
    if "." in norm:
        head, tail = norm.split(".", 1)
        frac, tz = tail.split("+", 1)
        norm = f"{head}.{frac[:6]}+{tz}"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, round(now_epoch - dt.timestamp(), 2))


def _compute_memory_from_stats(stats: dict[str, Any]) -> tuple[int | None, int | None, float | None]:
    mem_stats = stats.get("memory_stats")
    if not isinstance(mem_stats, dict):
        return None, None, None
    raw_usage = mem_stats.get("usage")
    raw_limit = mem_stats.get("limit")
    if not isinstance(raw_usage, (int, float)) or isinstance(raw_usage, bool):
        return None, None, None
    sub_stats = mem_stats.get("stats") if isinstance(mem_stats.get("stats"), dict) else {}
    # cgroup v2 uses inactive_file; fall back to v1 cache when absent.
    reclaimable = sub_stats.get("inactive_file")
    if not isinstance(reclaimable, (int, float)) or isinstance(reclaimable, bool):
        reclaimable = sub_stats.get("cache", 0)
    if not isinstance(reclaimable, (int, float)) or isinstance(reclaimable, bool):
        reclaimable = 0
    usage = max(0, int(raw_usage) - int(reclaimable))
    limit = (
        int(raw_limit)
        if isinstance(raw_limit, (int, float)) and not isinstance(raw_limit, bool) and raw_limit > 0
        else None
    )
    pct = round((usage / limit) * 100.0, 2) if limit else None
    return usage, limit, pct


def _extract_cpu_sample(stats: dict[str, Any]) -> tuple[int, int, int] | None:
    cpu_stats = stats.get("cpu_stats")
    if not isinstance(cpu_stats, dict):
        return None
    usage_obj = cpu_stats.get("cpu_usage")
    if not isinstance(usage_obj, dict):
        return None
    total_usage = usage_obj.get("total_usage")
    sys_usage = cpu_stats.get("system_cpu_usage")
    online_cpus = cpu_stats.get("online_cpus")
    if not isinstance(online_cpus, int) or isinstance(online_cpus, bool) or online_cpus < 1:
        percpu = usage_obj.get("percpu_usage")
        online_cpus = len(percpu) if isinstance(percpu, list) and percpu else 1
    if (
        isinstance(total_usage, int)
        and not isinstance(total_usage, bool)
        and isinstance(sys_usage, int)
        and not isinstance(sys_usage, bool)
    ):
        return total_usage, sys_usage, online_cpus
    return None


def _extract_network_bytes(stats: dict[str, Any]) -> tuple[int, int]:
    networks = stats.get("networks")
    if not isinstance(networks, dict):
        return 0, 0
    rx = 0
    tx = 0
    for net in networks.values():
        if not isinstance(net, dict):
            continue
        r = net.get("rx_bytes")
        t = net.get("tx_bytes")
        if isinstance(r, int) and not isinstance(r, bool):
            rx += r
        if isinstance(t, int) and not isinstance(t, bool):
            tx += t
    return rx, tx


def _extract_pids(stats: dict[str, Any]) -> tuple[int | None, int | None]:
    pids_stats = stats.get("pids_stats")
    if not isinstance(pids_stats, dict):
        return None, None
    cur = pids_stats.get("current")
    lim = pids_stats.get("limit")
    cur_i = cur if isinstance(cur, int) and not isinstance(cur, bool) else None
    lim_i = lim if isinstance(lim, int) and not isinstance(lim, bool) and lim > 0 else None
    return cur_i, lim_i


def _call_container_stats(container: Any) -> dict[str, Any]:
    try:
        res = container.stats(stream=False, one_shot=True)
    except TypeError:
        res = container.stats(stream=False)
    return res if isinstance(res, dict) else {}


class TelemetryCollector:
    """Non-blocking, single-flight TTL-cached host and container telemetry collector."""

    def __init__(
        self,
        *,
        data_dir: Path,
        projects_root: Path,
        inspector: DockerInspector | None = None,
        client_factory: Callable[[], Any] | None = None,
        caddy_container_name: str = "hub-caddy",
        cache_ttl_s: float = 5.0,
        host_memory_reserve_mb: int = 1536,
        memory_budget_mode: str = "warn",
        restart_loop_threshold: int = 3,
        proc_dir: Path = Path("/proc"),
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        statvfs_fn: Callable[[str], Any] = os.statvfs,
        stat_fn: Callable[[Path], Any] = os.stat,
        loadavg_fn: Callable[[], tuple[float, float, float]] = os.getloadavg,
    ) -> None:
        self._data_dir = Path(os.path.abspath(str(data_dir)))
        self._projects_root = Path(os.path.abspath(str(projects_root)))
        self._inspector = DockerInspector(caddy_container_name=caddy_container_name) if inspector is None else inspector
        self._client_factory = _default_docker_client_factory if client_factory is None else client_factory
        self._caddy_container_name = caddy_container_name
        self._cache_ttl_s = cache_ttl_s
        self._host_memory_reserve_mb = host_memory_reserve_mb
        self._memory_budget_mode = memory_budget_mode
        self._restart_loop_threshold = restart_loop_threshold
        self._proc_dir = Path(proc_dir)
        self._clock = clock
        self._wall_clock = wall_clock
        self._statvfs_fn = statvfs_fn
        self._stat_fn = stat_fn
        self._loadavg_fn = loadavg_fn

        self._prev_host_cpu: tuple[int, int] | None = None
        self._prev_container_cpu: dict[str, tuple[int, int, int]] = {}
        self._state_lock = threading.Lock()

        # Single-flight TTL cache keyed by (include_apps, app_id).
        self._cache_lock = threading.Lock()
        self._cache_entries: dict[tuple[bool, str | None], tuple[float, dict[str, Any]]] = {}
        self._inflight: dict[tuple[bool, str | None], threading.Event] = {}

    def _collect_host_metrics(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        cpu_percent: float | None = None
        try:
            proc_stat_text = (self._proc_dir / "stat").read_text(encoding="utf-8")
            sample = _parse_proc_stat(proc_stat_text)
            if sample is not None:
                with self._state_lock:
                    prev = self._prev_host_cpu
                    self._prev_host_cpu = sample
                if prev is not None:
                    d_total = sample[0] - prev[0]
                    d_idle = sample[1] - prev[1]
                    if d_total > 0:
                        cpu_percent = round(max(0.0, min(100.0, ((d_total - d_idle) / d_total) * 100.0)), 2)
        except OSError:
            cpu_percent = None

        mem_info = {
            "total_bytes": 0,
            "available_bytes": 0,
            "used_bytes": 0,
            "swap_total_bytes": 0,
            "swap_used_bytes": 0,
        }
        try:
            mem_info = _parse_proc_meminfo((self._proc_dir / "meminfo").read_text(encoding="utf-8"))
        except OSError:
            pass

        uptime_s: float | None = None
        try:
            raw_up = (self._proc_dir / "uptime").read_text(encoding="utf-8").split()[0]
            uptime_s = round(float(raw_up), 2)
        except (OSError, ValueError, IndexError):
            uptime_s = None

        try:
            load1, load5, load15 = self._loadavg_fn()
            load_avg = [round(load1, 2), round(load5, 2), round(load15, 2)]
        except OSError:
            load_avg = [0.0, 0.0, 0.0]

        mounts_cfg: list[tuple[str, Path]] = [
            ("/", Path("/")),
            ("data", self._data_dir),
            ("projects", self._projects_root),
        ]
        root_dev: int | None = None
        try:
            root_dev = self._stat_fn(Path("/")).st_dev
        except OSError:
            root_dev = None

        disks: list[dict[str, Any]] = []
        seen_devs: set[int] = set()
        warnings: list[dict[str, Any]] = []
        for label, target_path in mounts_cfg:
            probe = _nearest_existing_parent(target_path)
            try:
                vfs = self._statvfs_fn(str(probe))
                st = self._stat_fn(probe)
            except OSError:
                continue
            total_b = int(vfs.f_blocks) * int(vfs.f_frsize)
            avail_b = int(vfs.f_bavail) * int(vfs.f_frsize)
            used_b = max(0, total_b - avail_b)
            used_pct = round((used_b / total_b) * 100.0, 2) if total_b > 0 else 0.0
            same_fs_as_root = bool(label != "/" and root_dev is not None and st.st_dev == root_dev)
            disks.append(
                {
                    "mount": label,
                    "total_bytes": total_b,
                    "used_bytes": used_b,
                    "available_bytes": avail_b,
                    "used_percent": used_pct,
                    "same_fs_as_root": same_fs_as_root,
                }
            )
            if st.st_dev not in seen_devs:
                seen_devs.add(st.st_dev)
                if used_pct >= 90.0:
                    warnings.append(
                        {
                            "code": "DISK_USAGE_HIGH",
                            "severity": "critical",
                            "target": label,
                            "message": f"Disk usage on '{label}' is at {used_pct:.1f}%.",
                        }
                    )
                elif used_pct >= 80.0:
                    warnings.append(
                        {
                            "code": "DISK_USAGE_HIGH",
                            "severity": "warning",
                            "target": label,
                            "message": f"Disk usage on '{label}' is at {used_pct:.1f}%.",
                        }
                    )

        host = {
            "cpu_percent": cpu_percent,
            "cpu_count": os.cpu_count() or 1,
            "load_avg": load_avg,
            "uptime_seconds": uptime_s,
            "memory": mem_info,
            "disks": disks,
        }
        return host, warnings

    def _collect_docker_and_apps(
        self,
        params: GetTelemetryParams,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]], int, list[dict[str, Any]]]:
        ping_data = self._inspector.ping()
        docker_info: dict[str, Any] = {
            "reachable": bool(ping_data.get("docker_reachable")),
            "version": ping_data.get("docker_version"),
            "api_version": ping_data.get("docker_api_version"),
            "compose_available": bool(ping_data.get("compose_available")),
            "compose_version": ping_data.get("compose_version"),
            "cgroup_driver": None,
            "cgroup_version": None,
            "mem_limit_supported": None,
            "swap_limit_supported": None,
            "pids_limit_supported": None,
        }
        caddy_info: dict[str, Any] = {
            "reachable": bool(ping_data.get("caddy_reachable")),
            "status": ping_data.get("caddy_status"),
            "uptime_seconds": None,
        }
        summary = {"total": 0, "running": 0, "stopped": 0, "unhealthy": 0, "restarting": 0}
        apps_map: dict[str, list[dict[str, Any]]] = {}
        allocated_limits_bytes = 0
        warnings: list[dict[str, Any]] = []

        if not docker_info["reachable"]:
            return docker_info, caddy_info, summary, [], 0, warnings

        now_epoch = self._wall_clock()
        client: Any = None
        try:
            client = self._client_factory()
            try:
                info = client.info()
                if isinstance(info, dict):
                    docker_info["cgroup_driver"] = info.get("CgroupDriver")
                    docker_info["cgroup_version"] = str(info.get("CgroupVersion")) if info.get("CgroupVersion") is not None else None
                    docker_info["mem_limit_supported"] = info.get("MemoryLimit") if isinstance(info.get("MemoryLimit"), bool) else None
                    docker_info["swap_limit_supported"] = info.get("SwapLimit") if isinstance(info.get("SwapLimit"), bool) else None
                    docker_info["pids_limit_supported"] = info.get("PidsLimit") if isinstance(info.get("PidsLimit"), bool) else None
            except Exception as exc:
                if not (_is_docker_sdk_error(exc) or isinstance(exc, OSError)):
                    raise

            try:
                caddy = client.containers.get(self._caddy_container_name)
                c_attrs = getattr(caddy, "attrs", None) if isinstance(getattr(caddy, "attrs", None), dict) else {}
                c_state = c_attrs.get("State") if isinstance(c_attrs.get("State"), dict) else {}
                caddy_status = str(c_state.get("Status") or getattr(caddy, "status", "") or "").lower() or None
                caddy_info["status"] = caddy_status
                caddy_info["reachable"] = caddy_status == "running"
                caddy_info["uptime_seconds"] = _parse_started_at_uptime_s(
                    c_state.get("StartedAt") if caddy_status == "running" else None,
                    now_epoch,
                )
            except Exception as exc:
                if _is_docker_not_found(exc) or _is_docker_sdk_error(exc) or isinstance(exc, OSError):
                    pass
                else:
                    raise

            label_filters = [f"{LABEL_MANAGED}=true"]
            if params.app_id is not None:
                label_filters.append(f"{LABEL_APP_ID}={params.app_id}")
            containers = list(client.containers.list(all=True, filters={"label": label_filters}) or [])

            running_containers: list[tuple[str, Any]] = []
            container_records: list[tuple[str, dict[str, Any], Any]] = []
            for container in containers:
                attrs = getattr(container, "attrs", None)
                if not isinstance(attrs, dict):
                    attrs = {}
                config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
                raw_labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
                if not raw_labels and isinstance(getattr(container, "labels", None), dict):
                    raw_labels = getattr(container, "labels")
                app_id = str(raw_labels.get(LABEL_APP_ID) or "")
                if not app_id:
                    continue
                service = str(raw_labels.get(LABEL_COMPOSE_SERVICE) or "")
                state_obj = attrs.get("State") if isinstance(attrs.get("State"), dict) else {}
                state_str = str(state_obj.get("Status") or getattr(container, "status", "") or "unknown").lower()
                health_obj = state_obj.get("Health") if isinstance(state_obj.get("Health"), dict) else {}
                raw_health = health_obj.get("Status")
                health_status = (
                    raw_health.strip().lower()
                    if isinstance(raw_health, str) and raw_health.strip().lower() in {"healthy", "unhealthy", "starting"}
                    else "none"
                )
                rc_raw = attrs.get("RestartCount", 0)
                restart_count = rc_raw if isinstance(rc_raw, int) and not isinstance(rc_raw, bool) else 0
                oom_killed = bool(state_obj.get("OOMKilled", False))
                exit_raw = state_obj.get("ExitCode")
                exit_code = exit_raw if isinstance(exit_raw, int) and not isinstance(exit_raw, bool) else None
                started_at = state_obj.get("StartedAt") if isinstance(state_obj.get("StartedAt"), str) else None
                uptime_s = _parse_started_at_uptime_s(started_at if state_str == "running" else None, now_epoch)

                host_cfg = attrs.get("HostConfig") if isinstance(attrs.get("HostConfig"), dict) else {}
                cfg_mem = host_cfg.get("Memory")
                mem_limit_cfg = (
                    int(cfg_mem)
                    if isinstance(cfg_mem, int) and not isinstance(cfg_mem, bool) and cfg_mem > 0
                    else None
                )
                nano_cpus = host_cfg.get("NanoCpus")
                cpu_limit_cores = (
                    round(nano_cpus / 1_000_000_000.0, 4)
                    if isinstance(nano_cpus, int) and not isinstance(nano_cpus, bool) and nano_cpus > 0
                    else None
                )
                cfg_pids = host_cfg.get("PidsLimit")
                pids_limit_cfg = (
                    int(cfg_pids)
                    if isinstance(cfg_pids, int) and not isinstance(cfg_pids, bool) and cfg_pids > 0
                    else None
                )

                raw_cid = str(getattr(container, "id", "") or attrs.get("Id", ""))
                cid12 = raw_cid[:12] if raw_cid else ""
                name = str(getattr(container, "name", "") or attrs.get("Name", "")).lstrip("/")

                summary["total"] += 1
                if state_str == "running":
                    summary["running"] += 1
                    if mem_limit_cfg:
                        allocated_limits_bytes += mem_limit_cfg
                    running_containers.append((cid12, container))
                elif state_str in ("exited", "created", "dead"):
                    summary["stopped"] += 1
                elif state_str == "restarting":
                    summary["restarting"] += 1
                if health_status == "unhealthy":
                    summary["unhealthy"] += 1

                rec = {
                    "id": cid12,
                    "name": name,
                    "service": service,
                    "state": state_str,
                    "health_status": health_status,
                    "restart_count": restart_count,
                    "oom_killed": oom_killed,
                    "exit_code": exit_code,
                    "started_at": started_at,
                    "uptime_seconds": uptime_s,
                    "cpu_percent": None,
                    "cpu_limit_cores": cpu_limit_cores,
                    "mem_usage_bytes": None,
                    "mem_limit_bytes": mem_limit_cfg,
                    "mem_percent": None,
                    "pids_current": None,
                    "pids_limit": pids_limit_cfg,
                    "net_rx_bytes": 0,
                    "net_tx_bytes": 0,
                }
                container_records.append((app_id, rec, container))

            # Collect stats ONLY for running containers via bounded executor with 3s timeout.
            # Shutdown with wait=False so a hung stats() call cannot block past _STATS_TIMEOUT_S.
            stats_by_cid: dict[str, dict[str, Any]] = {}
            if params.include_apps and running_containers:
                pool = ThreadPoolExecutor(max_workers=_STATS_WORKERS, thread_name_prefix="telemetry-stats")
                try:
                    futures = {
                        cid12: pool.submit(_call_container_stats, container)
                        for cid12, container in running_containers
                    }
                    for cid12, fut in futures.items():
                        try:
                            stats_by_cid[cid12] = fut.result(timeout=_STATS_TIMEOUT_S)
                        except (FutureTimeoutError, Exception):
                            stats_by_cid[cid12] = {}
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)

            for app_id, rec, _container in container_records:
                cid12 = rec["id"]
                stats = stats_by_cid.get(cid12)
                if stats:
                    mem_usage, mem_lim_s, mem_pct = _compute_memory_from_stats(stats)
                    rec["mem_usage_bytes"] = mem_usage
                    if rec["mem_limit_bytes"] is None and mem_lim_s is not None:
                        rec["mem_limit_bytes"] = mem_lim_s
                    if mem_usage is not None and rec["mem_limit_bytes"]:
                        rec["mem_percent"] = round((mem_usage / rec["mem_limit_bytes"]) * 100.0, 2)
                    else:
                        rec["mem_percent"] = mem_pct

                    cpu_sample = _extract_cpu_sample(stats)
                    if cpu_sample is not None:
                        with self._state_lock:
                            prev_c = self._prev_container_cpu.get(cid12)
                            self._prev_container_cpu[cid12] = cpu_sample
                        if prev_c is not None:
                            d_cpu = cpu_sample[0] - prev_c[0]
                            d_sys = cpu_sample[1] - prev_c[1]
                            if d_cpu >= 0 and d_sys > 0:
                                # Docker CLI scale: 100% = 1 full core.
                                rec["cpu_percent"] = round((d_cpu / d_sys) * cpu_sample[2] * 100.0, 2)

                    pids_cur, pids_lim = _extract_pids(stats)
                    rec["pids_current"] = pids_cur
                    if rec["pids_limit"] is None and pids_lim is not None:
                        rec["pids_limit"] = pids_lim

                    rx, tx = _extract_network_bytes(stats)
                    rec["net_rx_bytes"] = rx
                    rec["net_tx_bytes"] = tx

                # Stateless container anomaly warnings.
                target_name = f"{app_id}/{rec['service'] or rec['name']}"
                if rec["oom_killed"] is True:
                    warnings.append(
                        {
                            "code": "OOM_KILLED",
                            "severity": "critical",
                            "target": target_name,
                            "message": f"Container '{target_name}' was killed by OOM.",
                        }
                    )
                if rec["state"] == "restarting" or (
                    rec["restart_count"] >= self._restart_loop_threshold
                    and rec["uptime_seconds"] is not None
                    and rec["uptime_seconds"] < 120.0
                ):
                    warnings.append(
                        {
                            "code": "RESTART_LOOP",
                            "severity": "critical",
                            "target": target_name,
                            "message": f"Container '{target_name}' appears to be in a restart loop.",
                        }
                    )
                if isinstance(rec["mem_percent"], (int, float)):
                    if rec["mem_percent"] >= 95.0:
                        warnings.append(
                            {
                                "code": "CONTAINER_MEMORY_HIGH",
                                "severity": "critical",
                                "target": target_name,
                                "message": f"Container '{target_name}' memory is at {rec['mem_percent']:.1f}%.",
                            }
                        )
                    elif rec["mem_percent"] >= 85.0:
                        warnings.append(
                            {
                                "code": "CONTAINER_MEMORY_HIGH",
                                "severity": "warning",
                                "target": target_name,
                                "message": f"Container '{target_name}' memory is at {rec['mem_percent']:.1f}%.",
                            }
                        )

                if params.include_apps:
                    apps_map.setdefault(app_id, []).append(rec)
        except DockerUnavailableError:
            docker_info["reachable"] = False
        except Exception as exc:
            if _is_docker_sdk_error(exc) or isinstance(exc, OSError):
                docker_info["reachable"] = False
            else:
                raise
        finally:
            if client is not None:
                _safe_close(client)

        apps_list = [
            {
                "app_id": app_id,
                "containers": sorted(clist, key=lambda c: (c["service"], c["name"], c["id"])),
            }
            for app_id, clist in sorted(apps_map.items())
        ]
        allocated_limits_mb = allocated_limits_bytes // _BYTES_PER_MB
        return docker_info, caddy_info, summary, apps_list, allocated_limits_mb, warnings

    def _collect_uncached(self, params: GetTelemetryParams) -> dict[str, Any]:
        host, host_warnings = self._collect_host_metrics()
        docker_info, caddy_info, summary, apps_list, allocated_limits_mb, app_warnings = (
            self._collect_docker_and_apps(params)
        )

        total_mb = host["memory"]["total_bytes"] // _BYTES_PER_MB
        available_mb = host["memory"]["available_bytes"] // _BYTES_PER_MB
        allocatable_mb = max(0, total_mb - self._host_memory_reserve_mb)
        warnings = list(host_warnings) + list(app_warnings)

        if available_mb < self._host_memory_reserve_mb:
            warnings.append(
                {
                    "code": "HOST_MEMORY_PRESSURE",
                    "severity": "critical",
                    "target": "host",
                    "message": (
                        f"Host available memory ({available_mb} MB) is below reserve "
                        f"({self._host_memory_reserve_mb} MB)."
                    ),
                }
            )
        elif allocated_limits_mb > allocatable_mb:
            warnings.append(
                {
                    "code": "HOST_MEMORY_PRESSURE",
                    "severity": "warning",
                    "target": "host",
                    "message": (
                        f"Allocated container limits ({allocated_limits_mb} MB) exceed "
                        f"allocatable host budget ({allocatable_mb} MB)."
                    ),
                }
            )

        return {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "host": host,
            "docker": docker_info,
            "caddy": caddy_info,
            "containers_summary": summary,
            "memory_budget": {
                "mode": self._memory_budget_mode,
                "reserve_mb": self._host_memory_reserve_mb,
                "total_mb": total_mb,
                "allocatable_mb": allocatable_mb,
                "allocated_limits_mb": allocated_limits_mb,
                "available_mb": available_mb,
            },
            "warnings": warnings,
            "apps": apps_list,
        }

    def get_telemetry(self, params: GetTelemetryParams | None = None) -> dict[str, Any]:
        """Return a single-flight TTL-cached telemetry snapshot."""
        req = GetTelemetryParams() if params is None else params
        cache_key = (req.include_apps, req.app_id)

        while True:
            now = self._clock()
            with self._cache_lock:
                cached = self._cache_entries.get(cache_key)
                if cached is not None and (now - cached[0]) < self._cache_ttl_s:
                    return cached[1]
                wait_event = self._inflight.get(cache_key)
                if wait_event is None:
                    wait_event = threading.Event()
                    self._inflight[cache_key] = wait_event
                    is_leader = True
                else:
                    is_leader = False

            if not is_leader:
                wait_event.wait(timeout=10.0)
                continue

            try:
                snapshot = self._collect_uncached(req)
                with self._cache_lock:
                    self._cache_entries[cache_key] = (self._clock(), snapshot)
                return snapshot
            finally:
                with self._cache_lock:
                    ev = self._inflight.pop(cache_key, None)
                    if ev is not None:
                        ev.set()
