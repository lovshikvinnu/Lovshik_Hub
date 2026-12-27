"""Read-only docker-py runtime inspection for the Lovshik Hub execution agent.

Plane-separation rule:
- ``docker`` is imported lazily inside ``_default_docker_client_factory`` only.
- This module must NEVER import FastAPI, Starlette, ``hub.api.*``, or
  ``hub.db.engine``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
import os
import subprocess
from typing import Any

from hub.agent.protocol import InspectStackParams

# String constants matching hub.db.models.app.AppActualState without importing
# hub.db (whose __init__.py eagerly imports hub.db.engine).
_STATE_STOPPED = "stopped"
_STATE_DEPLOYING = "deploying"
_STATE_RUNNING_HEALTHY = "running_healthy"
_STATE_DEGRADED = "degraded"
_STATE_FAILED = "failed"

LABEL_MANAGED = "lovshik.hub.managed"
LABEL_APP_ID = "lovshik.hub.app_id"
LABEL_APP_ROW_ID = "lovshik.hub.app_row_id"
LABEL_DEPLOYMENT_ID = "lovshik.hub.deployment_id"
LABEL_SOURCE_REV = "lovshik.hub.source_rev"
LABEL_MANIFEST_VERSION = "lovshik.hub.manifest_version"
LABEL_ENTRYPOINT = "lovshik.hub.entrypoint"
LABEL_COMPOSE_SERVICE = "com.docker.compose.service"
LABEL_COMPOSE_PROJECT = "com.docker.compose.project"

_MAX_DIGESTS_PER_CONTAINER = 8
_FAILED_STATES = frozenset({"restarting", "dead"})
_STOPPED_STATES = frozenset({"exited", "created"})


class DockerUnavailableError(RuntimeError):
    """Raised when the Docker daemon cannot be reached or raises an SDK error."""


def _is_docker_sdk_error(exc: BaseException) -> bool:
    return any(
        (cls.__module__ or "").startswith("docker.errors")
        for cls in type(exc).__mro__
    )


def _is_docker_not_found(exc: BaseException) -> bool:
    return type(exc).__name__ == "NotFound" and _is_docker_sdk_error(exc)


def _is_docker_image_not_found(exc: BaseException) -> bool:
    return type(exc).__name__ in ("NotFound", "ImageNotFound") and _is_docker_sdk_error(exc)


def _default_docker_client_factory() -> Any:
    try:
        import docker
        from docker.errors import DockerException
    except ImportError as exc:
        raise DockerUnavailableError("docker Python SDK is not installed.") from exc

    try:
        return docker.from_env(timeout=10)
    except (DockerException, OSError) as exc:
        raise DockerUnavailableError("Unable to connect to Docker daemon.") from exc


def _minimal_subprocess_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "HOME"):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    return env


def _probe_compose_version() -> tuple[bool, str | None]:
    try:
        proc = subprocess.run(
            ["docker", "compose", "version", "--short"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
            env=_minimal_subprocess_env(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, None

    if proc.returncode != 0:
        return False, None
    version = proc.stdout.strip()
    return (True, version or None)


def _safe_close(client: Any) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _extract_mounts(raw_mounts: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_mounts, list):
        return []
    safe_mounts: list[dict[str, Any]] = []
    for mount in raw_mounts:
        if not isinstance(mount, dict):
            continue
        mount_type = str(mount.get("Type") or "").lower()
        if mount_type == "volume":
            vol_name = mount.get("Name")
            if isinstance(vol_name, str) and vol_name:
                safe_mounts.append(
                    {
                        "type": "volume",
                        "name": vol_name,
                        "destination": mount.get("Destination"),
                        "rw": bool(mount.get("RW", True)),
                    }
                )
        elif mount_type == "bind":
            # Never expose full host Source path.
            safe_mounts.append(
                {
                    "type": "bind",
                    "destination": mount.get("Destination"),
                    "rw": bool(mount.get("RW", True)),
                }
            )
    return safe_mounts


def _project_container(container: Any) -> tuple[dict[str, str], dict[str, Any]]:
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        attrs = {}
    config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
    raw_labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    if not raw_labels:
        fallback_labels = getattr(container, "labels", None)
        if isinstance(fallback_labels, dict):
            raw_labels = fallback_labels
    labels = {str(k): str(v) for k, v in raw_labels.items()}

    state_obj = attrs.get("State") if isinstance(attrs.get("State"), dict) else {}
    raw_status = state_obj.get("Status") or getattr(container, "status", "") or "unknown"
    state_str = str(raw_status).strip().lower()

    health_obj = state_obj.get("Health") if isinstance(state_obj.get("Health"), dict) else {}
    raw_health = health_obj.get("Status")
    if isinstance(raw_health, str) and raw_health.strip().lower() in {
        "healthy",
        "unhealthy",
        "starting",
    }:
        health_status = raw_health.strip().lower()
    else:
        health_status = "none"

    restart_count_raw = attrs.get("RestartCount", 0)
    restart_count = (
        restart_count_raw
        if isinstance(restart_count_raw, int) and not isinstance(restart_count_raw, bool)
        else 0
    )

    exit_code_raw = state_obj.get("ExitCode")
    exit_code = (
        exit_code_raw
        if isinstance(exit_code_raw, int) and not isinstance(exit_code_raw, bool)
        else None
    )

    started_at_raw = state_obj.get("StartedAt")
    started_at = started_at_raw if isinstance(started_at_raw, str) and started_at_raw else None

    image_ref: str | None = None
    image_digests: list[str] = []
    try:
        image_obj = getattr(container, "image", None)
        image_attrs = getattr(image_obj, "attrs", None) if image_obj is not None else None
        if not isinstance(image_attrs, dict):
            image_attrs = {}

        repo_tags = getattr(image_obj, "tags", None)
        if not isinstance(repo_tags, list):
            repo_tags = (
                image_attrs.get("RepoTags")
                if isinstance(image_attrs.get("RepoTags"), list)
                else []
            )

        for tag in repo_tags:
            if isinstance(tag, str) and tag:
                image_ref = tag
                break
        if image_ref is None:
            raw_short_id = getattr(image_obj, "short_id", None) or getattr(image_obj, "id", None)
            if isinstance(raw_short_id, str) and raw_short_id:
                image_ref = raw_short_id.removeprefix("sha256:")[:12]

        raw_digests = image_attrs.get("RepoDigests")
        if isinstance(raw_digests, list):
            for digest in raw_digests[:_MAX_DIGESTS_PER_CONTAINER]:
                if isinstance(digest, str) and digest:
                    image_digests.append(digest)
    except Exception as exc:
        if _is_docker_image_not_found(exc):
            image_ref = None
            image_digests = []
        elif isinstance(exc, OSError) or _is_docker_sdk_error(exc):
            raise DockerUnavailableError(
                "Unable to query Docker daemon for container image metadata."
            ) from exc
        else:
            raise

    network_settings = (
        attrs.get("NetworkSettings") if isinstance(attrs.get("NetworkSettings"), dict) else {}
    )
    raw_networks = (
        network_settings.get("Networks")
        if isinstance(network_settings.get("Networks"), dict)
        else {}
    )
    networks = sorted(str(name) for name in raw_networks.keys() if name)

    raw_cid = str(getattr(container, "id", "") or attrs.get("Id", ""))
    short_id = raw_cid[:12] if raw_cid else ""
    name = str(getattr(container, "name", "") or attrs.get("Name", "")).lstrip("/")
    service = labels.get(LABEL_COMPOSE_SERVICE) or ""

    # Strictly omit Config.Env, Config.Cmd, Config.Args, Config.Entrypoint, and bind Source paths.
    safe_container = {
        "id": short_id,
        "name": name,
        "service": service,
        "state": state_str,
        "health_status": health_status,
        "restart_count": restart_count,
        "image_ref": image_ref,
        "image_digests": image_digests,
        "is_entrypoint": labels.get(LABEL_ENTRYPOINT, "").lower() == "true",
        "networks": networks,
        "named_volumes": _extract_mounts(attrs.get("Mounts")),
        "started_at": started_at,
        "exit_code": exit_code,
    }
    return labels, safe_container


def derive_actual_state(containers: list[dict[str, Any]]) -> str:
    """Compute a deterministic ``AppActualState`` value from container projections."""
    if not containers:
        return _STATE_STOPPED

    for c in containers:
        state = c["state"]
        exit_code = c["exit_code"]
        if state in _FAILED_STATES or (
            state == "exited" and exit_code is not None and exit_code != 0
        ):
            return _STATE_FAILED

    if all(
        (c["state"] == "created") or (c["state"] == "exited" and (c["exit_code"] in (None, 0)))
        for c in containers
    ):
        return _STATE_STOPPED

    running = [c for c in containers if c["state"] == "running"]
    if any(c["health_status"] == "unhealthy" for c in running):
        return _STATE_DEGRADED

    if any(c["health_status"] == "starting" for c in running):
        return _STATE_DEPLOYING

    labeled_entrypoints = [c for c in containers if c["is_entrypoint"]]
    entrypoint_ok = (not labeled_entrypoints) or all(
        c["state"] == "running" for c in labeled_entrypoints
    )
    if (
        running
        and entrypoint_ok
        and all(c["health_status"] in {"healthy", "none"} for c in running)
    ):
        # Ensure no non-running container is paused.
        if any(c["state"] == "paused" for c in containers):
            return _STATE_DEGRADED
        return _STATE_RUNNING_HEALTHY

    return _STATE_DEGRADED


class DockerInspector:
    """Read-only Docker runtime inspector using an injectable client factory."""

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        *,
        caddy_container_name: str = "hub-caddy",
    ) -> None:
        self._client_factory = (
            _default_docker_client_factory if client_factory is None else client_factory
        )
        self._caddy_container_name = caddy_container_name

    def ping(self) -> dict[str, Any]:
        """Probe Docker daemon, Compose v2 CLI, and ``hub-caddy`` reachability."""
        docker_reachable = False
        docker_version: str | None = None
        docker_api_version: str | None = None
        caddy_reachable = False
        caddy_status: str | None = None

        compose_available, compose_version = _probe_compose_version()

        client: Any = None
        try:
            client = self._client_factory()
            ping_ok = bool(client.ping())
            if ping_ok:
                docker_reachable = True
                version_info = client.version()
                if isinstance(version_info, dict):
                    raw_ver = version_info.get("Version")
                    raw_api = version_info.get("ApiVersion")
                    docker_version = str(raw_ver) if raw_ver else None
                    docker_api_version = str(raw_api) if raw_api else None

                try:
                    caddy = client.containers.get(self._caddy_container_name)
                    raw_status = getattr(caddy, "status", None)
                    caddy_status = str(raw_status).strip().lower() if raw_status else None
                    caddy_reachable = caddy_status == "running"
                except Exception as exc:
                    if _is_docker_not_found(exc):
                        caddy_status = None
                        caddy_reachable = False
                    else:
                        caddy_status = None
                        caddy_reachable = False
        except Exception as exc:
            if isinstance(exc, (DockerUnavailableError, OSError)) or _is_docker_sdk_error(exc):
                docker_reachable = False
            else:
                docker_reachable = False
        finally:
            if client is not None:
                _safe_close(client)

        return {
            "docker_reachable": docker_reachable,
            "docker_version": docker_version,
            "docker_api_version": docker_api_version,
            "compose_available": compose_available,
            "compose_version": compose_version,
            "caddy_reachable": caddy_reachable,
            "caddy_status": caddy_status,
        }

    def inspect_stack(self, params: InspectStackParams) -> dict[str, Any]:
        """Inspect managed containers scoped by ``params`` without leaking secrets."""
        label_filters = [f"{LABEL_MANAGED}=true"]
        if not params.all_managed and params.app_id is not None:
            label_filters.append(f"{LABEL_APP_ID}={params.app_id}")

        client: Any = None
        grouped: dict[str, list[tuple[dict[str, str], dict[str, Any]]]] = defaultdict(list)
        try:
            client = self._client_factory()
            raw_containers = client.containers.list(
                all=True,
                filters={"label": label_filters},
            )
            for container in raw_containers or []:
                labels, projected = _project_container(container)
                app_id = labels.get(LABEL_APP_ID)
                if not app_id:
                    continue
                if params.app_row_id is not None and labels.get(LABEL_APP_ROW_ID) != params.app_row_id:
                    continue
                grouped[app_id].append((labels, projected))
        except DockerUnavailableError:
            raise
        except Exception as exc:
            if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                raise DockerUnavailableError(
                    "Unable to query Docker daemon for stack inspection."
                ) from exc
            raise
        finally:
            if client is not None:
                _safe_close(client)

        if not params.all_managed and params.app_id is not None and params.app_id not in grouped:
            return {
                "apps": [
                    {
                        "app_id": params.app_id,
                        "app_row_id": params.app_row_id,
                        "deployment_id": None,
                        "source_rev": None,
                        "manifest_version": None,
                        "derived_actual_state": _STATE_STOPPED,
                        "containers": [],
                    }
                ]
            }

        apps: list[dict[str, Any]] = []
        for app_id in sorted(grouped.keys()):
            entries = grouped[app_id]
            entries.sort(key=lambda pair: (pair[1]["service"], pair[1]["name"], pair[1]["id"]))
            containers = [pair[1] for pair in entries]
            # Use first labeled container (prefer entrypoint) for stack-level metadata.
            meta_labels = next(
                (labels for labels, proj in entries if proj["is_entrypoint"]),
                entries[0][0],
            )
            apps.append(
                {
                    "app_id": app_id,
                    "app_row_id": meta_labels.get(LABEL_APP_ROW_ID),
                    "deployment_id": meta_labels.get(LABEL_DEPLOYMENT_ID),
                    "source_rev": meta_labels.get(LABEL_SOURCE_REV),
                    "manifest_version": meta_labels.get(LABEL_MANIFEST_VERSION),
                    "derived_actual_state": derive_actual_state(containers),
                    "containers": containers,
                }
            )

        return {"apps": apps}
