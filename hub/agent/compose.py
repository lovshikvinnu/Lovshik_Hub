"""Compose execution engine, override generator, post-merge security gate, and StackManager.

Plane-separation rule:
- Must NEVER import FastAPI, Starlette, ``hub.api.*``, or ``hub.db.engine``.
- ``docker`` SDK is imported lazily only inside helper methods.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading
import time
from typing import Any

import yaml

from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_APP_ROW_ID,
    LABEL_DEPLOYMENT_ID,
    LABEL_ENTRYPOINT,
    LABEL_MANAGED,
    LABEL_MANIFEST_VERSION,
    LABEL_SOURCE_REV,
    DockerInspector,
    DockerUnavailableError,
)
from hub.agent.git_source import GitSourceError, GitSourceManager
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.protocol import (
    MAX_REQUEST_BYTES,
    AgentErrorCode,
    DeployStackParams,
    EffectiveConfig,
    EffectivePortBinding,
    InspectStackParams,
    PurgeStackParams,
    StopStackParams,
    _sanitize_error_message,
    parse_strict_json_object,
)
from hub.agent.secrets_provider import (
    MissingRequiredSecretsError,
    NullSecretProvider,
    PerAppSecretLock,
    SecretProvider,
    SopsOperationError,
    SopsUnavailableError,
)
from hub.validation.exceptions import RegistrationValidationError
from hub.validation.service import validate_manifest_yaml, validate_registration_package

logger = logging.getLogger(__name__)

MAX_LOG_TAIL_BYTES = 65_536
_FORBIDDEN_SECURITY_OPTS = frozenset(
    {
        "seccomp:unconfined",
        "apparmor:unconfined",
        "label:disable",
    }
)
_SENSITIVE_HOST_PREFIXES = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/root",
    "/var/run",
    "/run",
    "/boot",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
)
_COMPOSE_TIMEOUT_S = 300
_CONFIG_TIMEOUT_S = 30
_BUILD_TIMEOUT_S = 600
_DOWN_TIMEOUT_S = 60
_TAG_PREFIX = "lovshik-hub/"


class StackLockError(RuntimeError):
    """Raised when an in-process per-app lifecycle lock is already held."""


class ComposePolicyError(RuntimeError):
    """Raised when the post-merge Compose config violates Hub security policy."""

    def __init__(
        self,
        message: str,
        *,
        code: AgentErrorCode = AgentErrorCode.COMPOSE_POLICY_VIOLATION,
        phase: str = "compose_config",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.phase = phase


class ComposeExecutionError(RuntimeError):
    """Raised when Compose execution or healthcheck polling fails."""

    def __init__(
        self,
        message: str,
        *,
        code: AgentErrorCode,
        phase: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.phase = phase
        self.retryable = retryable
        self.details = {} if details is None else dict(details)


class _ComposeResetList(list[Any]):
    """Marker list serialized with Compose YAML tag ``!reset``."""


class _ComposeOverrideList(list[Any]):
    """Marker list serialized with Compose YAML tag ``!override``."""


class _ComposeSafeDumper(yaml.SafeDumper):
    """PyYAML SafeDumper supporting Docker Compose ``!reset`` and ``!override`` tags."""


_ComposeSafeDumper.add_representer(
    _ComposeResetList,
    lambda dumper, data: dumper.represent_sequence("!reset", data, flow_style=True),
)
_ComposeSafeDumper.add_representer(
    _ComposeOverrideList,
    lambda dumper, data: dumper.represent_sequence("!override", data),
)


def _dump_compose_override_yaml(doc: dict[str, Any]) -> str:
    return yaml.dump(
        doc,
        Dumper=_ComposeSafeDumper,
        sort_keys=True,
        allow_unicode=False,
        default_flow_style=False,
    )


def _minimal_compose_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "HOME", "DOCKER_CONFIG"):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    return env


_DEFAULT_LOG_REDACTOR = LineLogRedactor()


def _sanitize_and_truncate_log_tail(
    raw_text: str,
    *,
    secret_values: tuple[str, ...] | list[str] = (),
    max_bytes: int = MAX_LOG_TAIL_BYTES,
    redactor: LineLogRedactor | None = None,
) -> str:
    """Scrub secrets, PEM blocks, credentials, and host paths; keep tail ``<= max_bytes``."""
    active_redactor = _DEFAULT_LOG_REDACTOR if redactor is None else redactor
    return active_redactor.redact_text(
        raw_text,
        max_bytes=max_bytes,
        exact_secrets=secret_values,
        keep_tail=True,
    )


def _short_deployment_tag(deployment_id: str) -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z]", "", deployment_id).lower()
    return cleaned[:12] or "latest"


def _write_secure_file(path: Path, content: str, *, mode: int = 0o600) -> None:
    parent = path.parent
    os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, mode)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp_path, mode)
    os.replace(tmp_path, path)


def _format_env_file(env_map: dict[str, str]) -> str:
    """Format Compose ``--env-file`` entries with strict literal quoting and ``$`` -> ``$$``."""
    lines: list[str] = []
    for key in sorted(env_map.keys()):
        val = env_map[key]
        if "\x00" in key or "\n" in key or "\r" in key or "=" in key:
            raise ComposePolicyError("Invalid environment variable name.")
        if "\x00" in val or "\n" in val or "\r" in val:
            raise ComposePolicyError("Environment value contains forbidden newline or NUL byte.")
        escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
        lines.append(f'{key}="{escaped}"')
    return ("\n".join(lines) + "\n") if lines else ""


def _parse_base_compose(compose_yaml: str) -> dict[str, Any]:
    parsed = yaml.safe_load(compose_yaml)
    if not isinstance(parsed, dict):
        raise ComposePolicyError("Base compose.yaml must be a YAML mapping.", phase="validation")
    services = parsed.get("services")
    if not isinstance(services, dict) or not services:
        raise ComposePolicyError("Base compose.yaml must define at least one service.", phase="validation")
    return parsed


def _normalize_security_opt(raw_opt: str) -> str:
    return re.sub(r"\s+", "", raw_opt.strip().lower()).replace("=", ":")


def _is_sensitive_host_path(source_str: str) -> bool:
    normalized = os.path.normpath(source_str)
    if normalized.endswith(".sock"):
        return True
    for prefix in _SENSITIVE_HOST_PREFIXES:
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return True
    return False


_MEM_UNIT_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "ki": 1024,
    "kib": 1024,
    "m": 1024 * 1024,
    "mb": 1024 * 1024,
    "mi": 1024 * 1024,
    "mib": 1024 * 1024,
    "g": 1024 * 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
    "gi": 1024 * 1024 * 1024,
    "gib": 1024 * 1024 * 1024,
    "t": 1024 * 1024 * 1024 * 1024,
    "tb": 1024 * 1024 * 1024 * 1024,
    "ti": 1024 * 1024 * 1024 * 1024,
    "tib": 1024 * 1024 * 1024 * 1024,
}
_MEM_STR_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)$")


def _parse_mem_bytes(value: Any) -> int | None:
    """Parse Compose JSON memory values (int bytes or unit strings like ``512m``)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0:
            return None
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == "-1":
            return -1
        match = _MEM_STR_RE.fullmatch(stripped)
        if match is None:
            return None
        num_str, unit = match.groups()
        mult = _MEM_UNIT_MULTIPLIERS.get(unit.lower())
        if mult is None:
            return None
        parsed = float(num_str) * mult
        if not math.isfinite(parsed) or parsed <= 0:
            return None
        return int(parsed)
    return None


def _parse_cpus(value: Any) -> float | None:
    """Parse Compose JSON CPU values (float, int, or numeric string)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        try:
            parsed = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


def build_override_document(
    *,
    params: DeployStackParams,
    base_compose: dict[str, Any],
    source_revision: str,
    default_memory_mb: int = 512,
    max_memory_mb: int = 2048,
    default_cpus: float = 1.0,
    max_cpus: float = 4.0,
    default_pids_limit: int = 256,
    max_pids_limit: int = 1024,
    allow_container_swap: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Construct the non-mutating ``hub.override.yaml`` dict and expected image tags."""
    app_id = params.app_id
    eff = params.effective_config
    services_raw = base_compose["services"]
    short_tag = _short_deployment_tag(params.deployment_id)

    base_labels = {
        LABEL_MANAGED: "true",
        LABEL_APP_ID: app_id,
        LABEL_APP_ROW_ID: params.app_row_id,
        LABEL_DEPLOYMENT_ID: params.deployment_id,
        LABEL_SOURCE_REV: source_revision,
        LABEL_MANIFEST_VERSION: "1.0",
    }

    approved_by_service: dict[str, list[EffectivePortBinding]] = {}
    for binding in eff.approved_ports:
        approved_by_service.setdefault(binding.service, []).append(binding)

    resolved_mem_mb = eff.memory_mb if eff.memory_mb > 0 else float(default_memory_mb)
    clamped_mem_mb = min(resolved_mem_mb, float(max_memory_mb))
    mem_mb_int = max(1, math.ceil(clamped_mem_mb))

    resolved_cpus = eff.cpus if eff.cpus > 0 else float(default_cpus)
    clamped_cpus = min(float(resolved_cpus), float(max_cpus))
    eff_pids_limit = min(int(default_pids_limit), int(max_pids_limit))

    override_services: dict[str, Any] = {}
    image_tags: dict[str, str] = {}

    for svc_name, svc_def in services_raw.items():
        svc_mapping = svc_def if isinstance(svc_def, dict) else {}
        svc_labels = dict(base_labels)
        if svc_name == eff.entrypoint_service:
            svc_labels[LABEL_ENTRYPOINT] = "true"

        svc_networks: dict[str, Any] = {"hub_internal": None}
        if eff.routing_enabled and svc_name == eff.entrypoint_service:
            svc_networks["hub_ingress"] = {"aliases": [f"hub-{app_id}"]}

        svc_approved_ports = approved_by_service.get(svc_name, [])
        if svc_approved_ports:
            ports_override: Any = _ComposeOverrideList(
                [
                    {
                        "target": b.container_port,
                        "published": b.host_port,
                        "protocol": b.protocol,
                        "host_ip": b.host_bind_ip,
                        "mode": "host",
                    }
                    for b in svc_approved_ports
                ]
            )
        else:
            ports_override = _ComposeResetList()

        svc_override: dict[str, Any] = {
            "privileged": False,
            "security_opt": ["no-new-privileges:true"],
            "mem_limit": f"{mem_mb_int}m",
            "cpus": float(clamped_cpus),
            "pids_limit": eff_pids_limit,
            "logging": {
                "driver": "json-file",
                "options": {
                    "max-size": eff.log_max_size,
                    "max-file": eff.log_max_file,
                },
            },
            "networks": svc_networks,
            "ports": ports_override,
            "labels": svc_labels,
        }
        if not allow_container_swap:
            svc_override["memswap_limit"] = f"{mem_mb_int}m"

        if params.action == "rollback":
            assert params.rollback_target is not None
            pinned_img = params.rollback_target.image_tags.get(svc_name)
            if not pinned_img:
                raise ComposePolicyError(
                    f"Rollback target is missing image tag for service '{svc_name}'.",
                    phase="override",
                )
            svc_override["image"] = pinned_img
            image_tags[svc_name] = pinned_img
        elif params.action in ("start", "restart") and params.pinned_image_tags is not None:
            pinned_img = params.pinned_image_tags.get(svc_name)
            if not pinned_img:
                raise ComposePolicyError(
                    f"Pinned image tags missing entry for service '{svc_name}'.",
                    phase="override",
                )
            svc_override["image"] = pinned_img
            image_tags[svc_name] = pinned_img
        elif params.source.type == "oci":
            pinned_oci = f"{params.source.source_url}@{source_revision}"
            if svc_name == eff.entrypoint_service:
                svc_override["image"] = pinned_oci
                image_tags[svc_name] = pinned_oci
            elif isinstance(svc_mapping.get("image"), str):
                image_tags[svc_name] = svc_mapping["image"]
        elif params.action in ("start", "restart"):
            # Do not fabricate a new :<deployment_id> tag when reusing existing images.
            if isinstance(svc_mapping.get("image"), str) and svc_mapping["image"]:
                image_tags[svc_name] = svc_mapping["image"]
        else:
            # Git deploy: namespace repo by app_id/service to prevent prefix collisions.
            local_tag = f"{_TAG_PREFIX}{app_id}/{svc_name}:{short_tag}"
            if svc_mapping.get("build") is not None:
                svc_override["image"] = local_tag
            image_tags[svc_name] = local_tag

        override_services[svc_name] = svc_override

    networks_doc: dict[str, Any] = {
        "hub_internal": {
            "name": f"{app_id}_internal",
            "driver": "bridge",
            "labels": dict(base_labels),
        }
    }
    if eff.routing_enabled:
        networks_doc["hub_ingress"] = {
            "external": True,
            "name": "hub_ingress",
        }

    doc: dict[str, Any] = {
        "services": override_services,
        "networks": networks_doc,
    }

    raw_volumes = base_compose.get("volumes")
    if isinstance(raw_volumes, dict) and raw_volumes:
        doc["volumes"] = {
            vol_name: {"labels": dict(base_labels)}
            for vol_name in raw_volumes.keys()
        }

    return doc, image_tags


def verify_post_merge_compose_config(
    *,
    config_json_text: str,
    canonical_project_dir: Path,
    effective_config: EffectiveConfig,
    max_memory_mb: int = 2048,
    max_cpus: float = 4.0,
    max_pids_limit: int = 1024,
    allow_container_swap: bool = False,
) -> dict[str, Any]:
    """Enforce mandatory post-merge security gate on ``docker compose config --format json``."""
    try:
        parsed = parse_strict_json_object(config_json_text.encode("utf-8"))
    except Exception as exc:
        raise ComposePolicyError(
            "Merged Compose configuration output is not valid JSON.",
            code=AgentErrorCode.COMPOSE_POLICY_VIOLATION,
        ) from exc

    services = parsed.get("services")
    if not isinstance(services, dict) or not services:
        raise ComposePolicyError("Merged Compose configuration contains no services.")

    canonical_root = Path(os.path.realpath(canonical_project_dir))
    approved_lookup: dict[tuple[str, int, str], EffectivePortBinding] = {
        (b.service, b.container_port, b.protocol): b
        for b in effective_config.approved_ports
    }

    # Inspect top-level networks for aliased hub_ingress or unauthorized external networks.
    ingress_net_keys: set[str] = {"hub_ingress"}
    top_networks = parsed.get("networks")
    if isinstance(top_networks, dict):
        for net_key, net_cfg in top_networks.items():
            net_name = net_cfg.get("name") if isinstance(net_cfg, dict) else None
            if net_key == "hub_ingress" or net_name == "hub_ingress":
                ingress_net_keys.add(net_key)
                continue
            if isinstance(net_cfg, dict) and net_cfg.get("external"):
                raise ComposePolicyError(
                    f"External network '{net_key}' is forbidden in managed Compose stacks."
                )

    for svc_name, svc_cfg in services.items():
        if not isinstance(svc_cfg, dict):
            raise ComposePolicyError(f"Service '{svc_name}' configuration is invalid.")

        if svc_cfg.get("privileged") is True:
            raise ComposePolicyError(f"Service '{svc_name}' must not run privileged.")

        for forbidden_field in ("network_mode", "pid", "ipc", "cap_add", "devices"):
            val = svc_cfg.get(forbidden_field)
            if val:
                raise ComposePolicyError(
                    f"Service '{svc_name}' uses forbidden directive '{forbidden_field}'."
                )

        sec_opts = svc_cfg.get("security_opt")
        if isinstance(sec_opts, list):
            for opt in sec_opts:
                if isinstance(opt, str) and _normalize_security_opt(opt) in _FORBIDDEN_SECURITY_OPTS:
                    raise ComposePolicyError(
                        f"Service '{svc_name}' disables container confinement via security_opt."
                    )

        # Bind mount checks
        volumes = svc_cfg.get("volumes")
        if isinstance(volumes, list):
            for mount in volumes:
                if not isinstance(mount, dict):
                    continue
                if str(mount.get("type") or "").lower() != "bind":
                    continue
                source = mount.get("source")
                if not isinstance(source, str) or not source:
                    raise ComposePolicyError(
                        f"Service '{svc_name}' has an invalid bind mount source.",
                        code=AgentErrorCode.BIND_MOUNT_ESCAPE,
                    )
                if _is_sensitive_host_path(source):
                    raise ComposePolicyError(
                        f"Service '{svc_name}' bind mount targets a forbidden host path.",
                        code=AgentErrorCode.BIND_MOUNT_ESCAPE,
                    )
                resolved_source = Path(os.path.realpath(source))
                if _is_sensitive_host_path(str(resolved_source)):
                    raise ComposePolicyError(
                        f"Service '{svc_name}' bind mount resolves to a forbidden host path.",
                        code=AgentErrorCode.BIND_MOUNT_ESCAPE,
                    )
                if not resolved_source.is_relative_to(canonical_root):
                    raise ComposePolicyError(
                        f"Service '{svc_name}' bind mount escapes the project directory.",
                        code=AgentErrorCode.BIND_MOUNT_ESCAPE,
                    )

        # Published port checks
        ports = svc_cfg.get("ports")
        if isinstance(ports, list):
            for p in ports:
                if not isinstance(p, dict):
                    raise ComposePolicyError(
                        f"Service '{svc_name}' has an invalid non-object published port entry."
                    )
                target_raw = p.get("target")
                pub_raw = p.get("published")
                proto = str(p.get("protocol") or "tcp").lower()
                host_ip = str(p.get("host_ip") or "").strip()

                try:
                    target = int(target_raw)  # type: ignore[arg-type]
                    published = int(pub_raw)  # type: ignore[arg-type]
                except (TypeError, ValueError) as exc:
                    raise ComposePolicyError(
                        f"Service '{svc_name}' has an invalid published port entry."
                    ) from exc

                if published in (80, 443):
                    raise ComposePolicyError(
                        f"Service '{svc_name}' cannot publish reserved ingress port {published}."
                    )

                approved = approved_lookup.get((svc_name, target, proto))
                if approved is None:
                    raise ComposePolicyError(
                        f"Service '{svc_name}' publishes unapproved port {target}/{proto}."
                    )
                if published != approved.host_port or host_ip != approved.host_bind_ip:
                    raise ComposePolicyError(
                        f"Service '{svc_name}' published port does not match approved binding."
                    )

        # Ingress network checks (including aliased top-level keys pointing to hub_ingress)
        networks = svc_cfg.get("networks")
        if isinstance(networks, dict) and any(k in ingress_net_keys for k in networks):
            if not effective_config.routing_enabled:
                raise ComposePolicyError(
                    f"Service '{svc_name}' attached to hub_ingress while routing is disabled."
                )
            if svc_name != effective_config.entrypoint_service:
                raise ComposePolicyError(
                    f"Non-entrypoint service '{svc_name}' must not attach to hub_ingress."
                )

        # Cgroup v2 guardrail checks (mem_limit, memswap_limit, cpus, pids_limit)
        deploy_limits = (
            svc_cfg.get("deploy", {}).get("resources", {}).get("limits", {})
            if isinstance(svc_cfg.get("deploy"), dict)
            and isinstance(svc_cfg.get("deploy", {}).get("resources"), dict)
            and isinstance(svc_cfg.get("deploy", {}).get("resources", {}).get("limits"), dict)
            else {}
        )
        raw_mem = svc_cfg.get("mem_limit")
        if raw_mem is None:
            raw_mem = deploy_limits.get("memory")
        mem_bytes = _parse_mem_bytes(raw_mem)
        max_mem_bytes = int(max_memory_mb) * 1024 * 1024
        if mem_bytes is None or mem_bytes <= 0:
            raise ComposePolicyError(
                f"Service '{svc_name}' is missing a valid mem_limit."
            )
        if mem_bytes > max_mem_bytes:
            raise ComposePolicyError(
                f"Service '{svc_name}' mem_limit exceeds configured ceiling ({max_memory_mb} MB)."
            )

        if not allow_container_swap:
            raw_memswap = svc_cfg.get("memswap_limit")
            memswap_bytes = _parse_mem_bytes(raw_memswap)
            if memswap_bytes is None or memswap_bytes <= 0:
                raise ComposePolicyError(
                    f"Service '{svc_name}' is missing a valid memswap_limit (swap disabled)."
                )
            if memswap_bytes > mem_bytes:
                raise ComposePolicyError(
                    f"Service '{svc_name}' memswap_limit exceeds mem_limit while swap is disabled."
                )

        raw_cpus = svc_cfg.get("cpus")
        if raw_cpus is None:
            raw_cpus = deploy_limits.get("cpus")
        cpus_val = _parse_cpus(raw_cpus)
        if cpus_val is None:
            raw_nano = svc_cfg.get("nano_cpus")
            if isinstance(raw_nano, int) and not isinstance(raw_nano, bool) and raw_nano > 0:
                cpus_val = raw_nano / 1_000_000_000.0
        if cpus_val is None:
            raise ComposePolicyError(
                f"Service '{svc_name}' is missing a valid cpus limit."
            )
        if cpus_val > float(max_cpus):
            raise ComposePolicyError(
                f"Service '{svc_name}' cpus limit exceeds configured ceiling ({max_cpus})."
            )

        raw_pids = svc_cfg.get("pids_limit")
        if isinstance(raw_pids, str) and raw_pids.strip().isdigit():
            pids_val: int | None = int(raw_pids.strip())
        elif isinstance(raw_pids, int) and not isinstance(raw_pids, bool):
            pids_val = raw_pids
        else:
            pids_val = None
        if pids_val is None or pids_val <= 0:
            raise ComposePolicyError(
                f"Service '{svc_name}' is missing a valid pids_limit."
            )
        if pids_val > int(max_pids_limit):
            raise ComposePolicyError(
                f"Service '{svc_name}' pids_limit exceeds configured ceiling ({max_pids_limit})."
            )

    return parsed


def _default_docker_client_factory() -> Any:
    try:
        import docker
        from docker.errors import DockerException
    except ImportError as exc:
        raise DockerUnavailableError("docker Python SDK is not installed.") from exc
    try:
        return docker.from_env(timeout=15)
    except (DockerException, OSError) as exc:
        raise DockerUnavailableError("Unable to connect to Docker daemon.") from exc


@dataclass(frozen=True)
class _CmdResult:
    returncode: int
    stdout: str
    stderr: str


def _default_compose_runner(
    argv: list[str],
    *,
    timeout_s: int,
    env: dict[str, str],
) -> _CmdResult:
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            check=False,
        )
        return _CmdResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="ignore") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="ignore") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return _CmdResult(returncode=124, stdout=stdout, stderr=stderr + "\nCompose command timed out.")
    except OSError as exc:
        raise DockerUnavailableError("Unable to execute docker compose CLI.") from exc


class StackManager:
    """Lifecycle execution manager for managed Docker Compose applications."""

    def __init__(
        self,
        *,
        projects_root: Path,
        agent_runtime_dir: Path,
        git_keys_dir: Path,
        inspector: DockerInspector | None = None,
        git_source: GitSourceManager | None = None,
        secret_provider: SecretProvider | None = None,
        secret_lock: PerAppSecretLock | None = None,
        caddy_manager: Any | None = None,
        log_redactor: LineLogRedactor | None = None,
        compose_runner: Callable[..., _CmdResult] | None = None,
        docker_client_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        default_memory_mb: int = 512,
        max_memory_mb: int = 2048,
        default_cpus: float = 1.0,
        max_cpus: float = 4.0,
        default_pids_limit: int = 256,
        max_pids_limit: int = 1024,
        allow_container_swap: bool = False,
    ) -> None:
        self._projects_root = Path(os.path.abspath(str(projects_root)))
        self._runtime_dir = Path(os.path.abspath(str(agent_runtime_dir)))
        self._inspector = DockerInspector() if inspector is None else inspector
        self._git_source = (
            GitSourceManager(self._projects_root, git_keys_dir)
            if git_source is None
            else git_source
        )
        self._secret_provider: SecretProvider = (
            NullSecretProvider() if secret_provider is None else secret_provider
        )
        self._secret_lock = secret_lock
        self._caddy_manager = caddy_manager
        self._log_redactor = _DEFAULT_LOG_REDACTOR if log_redactor is None else log_redactor
        self._compose_runner = _default_compose_runner if compose_runner is None else compose_runner
        self._docker_client_factory = (
            _default_docker_client_factory
            if docker_client_factory is None
            else docker_client_factory
        )
        self._clock = clock
        self._sleeper = sleeper
        self._default_memory_mb = default_memory_mb
        self._max_memory_mb = max_memory_mb
        self._default_cpus = default_cpus
        self._max_cpus = max_cpus
        self._default_pids_limit = default_pids_limit
        self._max_pids_limit = max_pids_limit
        self._allow_container_swap = allow_container_swap
        self._locks_guard = threading.Lock()
        self._app_locks: dict[str, threading.Lock] = {}

    def _get_app_lock(self, app_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._app_locks.get(app_id)
            if lock is None:
                lock = threading.Lock()
                self._app_locks[app_id] = lock
            return lock

    def _override_path(self, app_id: str) -> Path:
        return self._runtime_dir / "overrides" / app_id / "hub.override.yaml"

    def _ephemeral_env_path(self, deployment_id: str) -> Path:
        return self._runtime_dir / "ephemeral" / f"{deployment_id}.env"

    def _oci_stage_dir(self, app_id: str) -> Path:
        return self._runtime_dir / "oci" / app_id

    def _compose_base_argv(
        self,
        *,
        app_id: str,
        project_dir: Path,
        compose_file: Path,
        override_path: Path,
        env_path: Path | None = None,
    ) -> list[str]:
        argv = [
            "docker",
            "compose",
            "--project-name",
            f"hub-{app_id}",
            "--project-directory",
            str(project_dir),
            "-f",
            str(compose_file),
            "-f",
            str(override_path),
        ]
        if env_path is not None:
            argv.extend(["--env-file", str(env_path)])
        return argv

    def _tag_non_build_git_images(
        self,
        *,
        app_id: str,
        base_compose: dict[str, Any],
        image_tags: dict[str, str],
    ) -> None:
        services = base_compose.get("services")
        if not isinstance(services, dict):
            return
        client: Any = None
        try:
            client = self._docker_client_factory()
            for svc_name, svc_def in services.items():
                if not isinstance(svc_def, dict):
                    continue
                if svc_def.get("build") is not None:
                    continue
                src_image = svc_def.get("image")
                target_tag = image_tags.get(svc_name)
                if not isinstance(src_image, str) or not target_tag:
                    continue
                try:
                    img = client.images.get(src_image)
                    if ":" in target_tag:
                        repo, tag = target_tag.rsplit(":", 1)
                        img.tag(repo, tag=tag)
                except Exception:
                    logger.warning(
                        "Failed to apply immutable local tag for pulled image (app=%s, service=%s).",
                        app_id,
                        svc_name,
                    )
        except Exception:
            logger.warning("Skipping local image tagging (app=%s): docker client unavailable.", app_id)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _prune_old_image_tags(
        self,
        *,
        app_id: str,
        service_names: list[str],
        active_tags: set[str],
        retain_count: int,
    ) -> None:
        """Best-effort retention pruning for ``lovshik-hub/<app_id>-<service>:*`` tags."""
        client: Any = None
        try:
            client = self._docker_client_factory()
            in_use_tags: set[str] = set(active_tags)
            try:
                for cont in client.containers.list(
                    all=True,
                    filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}={app_id}"]},
                ):
                    img_obj = getattr(cont, "image", None)
                    for t in getattr(img_obj, "tags", None) or []:
                        in_use_tags.add(str(t))
            except Exception:
                pass

            for svc_name in service_names:
                repo = f"{_TAG_PREFIX}{app_id}/{svc_name}"
                try:
                    images = client.images.list(name=repo)
                except Exception:
                    continue
                candidates: list[tuple[str, str]] = []
                for img in images or []:
                    attrs = getattr(img, "attrs", None) or {}
                    created = str(attrs.get("Created") or "")
                    for tag in getattr(img, "tags", None) or []:
                        if isinstance(tag, str) and tag.startswith(f"{repo}:"):
                            candidates.append((created, tag))
                # Sort newest first by ISO Created timestamp.
                candidates.sort(key=lambda pair: pair[0], reverse=True)
                keep = {tag for _ts, tag in candidates[:retain_count]} | in_use_tags
                for _ts, tag in candidates[retain_count:]:
                    if tag in keep:
                        continue
                    try:
                        client.images.remove(image=tag, force=False)
                    except Exception:
                        logger.warning("Failed to prune old image tag %s.", tag)
        except Exception:
            logger.warning("Image tag pruning skipped for app=%s.", app_id)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _poll_health(
        self,
        *,
        app_id: str,
        app_row_id: str,
        timeout_s: int,
        interval_s: int,
    ) -> dict[str, Any] | None:
        deadline = self._clock() + timeout_s
        last_entry: dict[str, Any] | None = None
        while True:
            inspect_res = self._inspector.inspect_stack(
                InspectStackParams(app_id=app_id, app_row_id=app_row_id)
            )
            apps = inspect_res.get("apps") or []
            if apps:
                last_entry = apps[0]
                state = last_entry.get("derived_actual_state")
                if state == "running_healthy":
                    return last_entry
                if state == "failed":
                    return last_entry
            if self._clock() >= deadline:
                return last_entry
            self._sleeper(interval_s)

    def deploy_stack(self, params: DeployStackParams) -> dict[str, Any]:
        """Execute deploy, start, restart, or rollback under per-app lock with security gate."""
        lock = self._get_app_lock(params.app_id)
        if not lock.acquire(blocking=False):
            raise StackLockError(f"Another operation is already running for app '{params.app_id}'.")

        override_path = self._override_path(params.app_id)
        env_path = self._ephemeral_env_path(params.deployment_id)
        partial_provenance: dict[str, Any] = {}
        log_chunks: list[str] = []
        resolved_secrets: dict[str, str] = {}
        secret_values_for_scrub: list[str] = []

        try:
            # 1. Source checkout / staging
            source_revision = params.source.pinned_revision
            if params.source.type == "git":
                if params.action == "rollback":
                    assert params.rollback_target is not None
                    source_revision = params.rollback_target.source_revision
                    project_dir = Path(os.path.realpath(self._projects_root)) / params.app_id
                    if not project_dir.is_dir():
                        raise ComposeExecutionError(
                            "Project directory missing for rollback.",
                            code=AgentErrorCode.COMPOSE_FAILED,
                            phase="source",
                            details=partial_provenance,
                        )
                    compose_file = project_dir / "compose.yaml"
                    if not os.path.lexists(compose_file) or not stat.S_ISREG(os.lstat(compose_file).st_mode):
                        raise ComposeExecutionError(
                            "compose.yaml missing or unsafe for rollback.",
                            code=AgentErrorCode.VALIDATION_ERROR,
                            phase="source",
                            details=partial_provenance,
                        )
                elif params.action == "deploy":
                    try:
                        project_dir, source_revision = self._git_source.checkout(
                            app_id=params.app_id,
                            source_url=params.source.source_url,
                            source_ref=params.source.source_ref,
                        )
                    except GitSourceError as exc:
                        raise ComposeExecutionError(
                            str(exc),
                            code=AgentErrorCode.GIT_FAILED,
                            phase="source",
                            details=partial_provenance,
                        ) from exc
                    compose_file = project_dir / "compose.yaml"
                else:
                    project_dir = Path(os.path.realpath(self._projects_root)) / params.app_id
                    compose_file = project_dir / "compose.yaml"
                    if not os.path.lexists(compose_file):
                        raise ComposeExecutionError(
                            "Project directory or compose.yaml missing.",
                            code=AgentErrorCode.COMPOSE_FAILED,
                            phase="source",
                            details=partial_provenance,
                        )
                    if not source_revision:
                        raise ComposeExecutionError(
                            "Missing pinned source_revision for start/restart.",
                            code=AgentErrorCode.VALIDATION_ERROR,
                            phase="source",
                            details=partial_provenance,
                        )
            else:
                # OCI source: stage compose.yaml inside agent_runtime_dir/oci/<app_id>
                if not source_revision:
                    raise ComposeExecutionError(
                        "OCI source requires an immutable sha256 digest.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="source",
                    )
                project_dir = self._oci_stage_dir(params.app_id)
                compose_file = project_dir / "compose.yaml"
                _write_secure_file(compose_file, params.compose_yaml, mode=0o600)

            assert source_revision is not None
            partial_provenance["source_revision"] = source_revision

            # 1b. Checked-out compose.yaml integrity check for Git apps (all actions).
            if params.source.type == "git":
                try:
                    compose_st = os.lstat(compose_file)
                except OSError as exc:
                    raise ComposeExecutionError(
                        "Checked-out compose.yaml is missing.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                        details=partial_provenance,
                    ) from exc
                if not stat.S_ISREG(compose_st.st_mode):
                    raise ComposeExecutionError(
                        "Checked-out compose.yaml must be a regular file (not a symlink).",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                        details=partial_provenance,
                    )
                max_compose_bytes = MAX_REQUEST_BYTES // 2
                if compose_st.st_size > max_compose_bytes:
                    raise ComposeExecutionError(
                        "Checked-out compose.yaml exceeds maximum allowed size.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                        details=partial_provenance,
                    )
                try:
                    disk_bytes = compose_file.read_bytes()
                    disk_bytes.decode("utf-8", errors="strict")
                except (OSError, UnicodeDecodeError) as exc:
                    raise ComposeExecutionError(
                        "Checked-out compose.yaml is unreadable or invalid UTF-8.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                        details=partial_provenance,
                    ) from exc
                expected_sha = hashlib.sha256(params.compose_yaml.encode("utf-8")).hexdigest()
                disk_sha = hashlib.sha256(disk_bytes).hexdigest()
                if disk_sha != expected_sha:
                    raise ComposeExecutionError(
                        "Checked-out compose.yaml does not match registered compose.yaml.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                        details=partial_provenance,
                    )

            # 2. Re-run static validation
            try:
                manifest = validate_manifest_yaml(params.manifest_yaml)
                validate_registration_package(
                    manifest_yaml=params.manifest_yaml,
                    compose_yaml=params.compose_yaml,
                    project_dir=project_dir,
                    projects_root=self._projects_root if params.source.type == "git" else self._runtime_dir / "oci",
                )
            except RegistrationValidationError as exc:
                raise ComposeExecutionError(
                    exc.detail,
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                    details=partial_provenance,
                ) from exc

            # 3. Resolve secrets via SecretProvider seam
            required_keys = (
                [item.name for item in manifest.env.required_secrets]
                if manifest.env is not None
                else []
            )
            try:
                resolved_secrets = self._secret_provider.resolve_secrets(params.app_id, required_keys)
            except MissingRequiredSecretsError as exc:
                raise ComposeExecutionError(
                    str(exc),
                    code=AgentErrorCode.MISSING_REQUIRED_SECRETS,
                    phase="secrets",
                    details={"missing_keys": list(exc.missing_keys), **partial_provenance},
                ) from exc
            except (SopsUnavailableError, SopsOperationError) as exc:
                raise ComposeExecutionError(
                    str(exc),
                    code=AgentErrorCode.SOPS_UNAVAILABLE,
                    phase="secrets",
                    retryable=isinstance(exc, SopsUnavailableError),
                    details=partial_provenance,
                ) from exc
            secret_values_for_scrub = list(resolved_secrets.values())

            # 4. Generate hub.override.yaml (never mutating project_dir)
            base_compose = _parse_base_compose(params.compose_yaml)
            override_doc, image_tags = build_override_document(
                params=params,
                base_compose=base_compose,
                source_revision=source_revision,
                default_memory_mb=self._default_memory_mb,
                max_memory_mb=self._max_memory_mb,
                default_cpus=self._default_cpus,
                max_cpus=self._max_cpus,
                default_pids_limit=self._default_pids_limit,
                max_pids_limit=self._max_pids_limit,
                allow_container_swap=self._allow_container_swap,
            )
            override_yaml = _dump_compose_override_yaml(override_doc)
            override_sha256 = hashlib.sha256(override_yaml.encode("utf-8")).hexdigest()
            _write_secure_file(override_path, override_yaml, mode=0o600)

            partial_provenance["override_sha256"] = override_sha256
            partial_provenance["override_yaml"] = override_yaml
            partial_provenance["image_tags"] = image_tags

            # 5. Write ephemeral .env (mode 0600, always deleted in finally)
            env_map = {k: str(v) for k, v in params.effective_config.env_defaults.items()}
            env_map.update(resolved_secrets)
            _write_secure_file(env_path, _format_env_file(env_map), mode=0o600)

            base_argv = self._compose_base_argv(
                app_id=params.app_id,
                project_dir=project_dir,
                compose_file=compose_file,
                override_path=override_path,
                env_path=env_path,
            )
            cmd_env = _minimal_compose_env()

            # 6. Mandatory post-merge security gate
            cfg_res = self._compose_runner(
                [*base_argv, "config", "--format", "json"],
                timeout_s=_CONFIG_TIMEOUT_S,
                env=cmd_env,
            )
            log_chunks.append(cfg_res.stdout + "\n" + cfg_res.stderr)
            if cfg_res.returncode != 0:
                partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                    "\n".join(log_chunks),
                    secret_values=secret_values_for_scrub,
                    redactor=self._log_redactor,
                )
                raise ComposeExecutionError(
                    "docker compose config failed.",
                    code=AgentErrorCode.COMPOSE_FAILED,
                    phase="compose_config",
                    details=partial_provenance,
                )

            try:
                verify_post_merge_compose_config(
                    config_json_text=cfg_res.stdout,
                    canonical_project_dir=project_dir,
                    effective_config=params.effective_config,
                    max_memory_mb=self._max_memory_mb,
                    max_cpus=self._max_cpus,
                    max_pids_limit=self._max_pids_limit,
                    allow_container_swap=self._allow_container_swap,
                )
            except ComposePolicyError as exc:
                partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                    "\n".join(log_chunks),
                    secret_values=secret_values_for_scrub,
                    redactor=self._log_redactor,
                )
                safe_msg, _ = self._log_redactor.redact_line(
                    str(exc),
                    exact_secrets=secret_values_for_scrub,
                )
                raise ComposeExecutionError(
                    safe_msg,
                    code=exc.code,
                    phase=exc.phase,
                    details=partial_provenance,
                ) from exc

            # 7. Action-specific Compose execution
            if params.action == "deploy":
                if params.source.type == "oci":
                    pull_res = self._compose_runner([*base_argv, "pull"], timeout_s=_BUILD_TIMEOUT_S, env=cmd_env)
                    log_chunks.append(pull_res.stdout + "\n" + pull_res.stderr)
                    if pull_res.returncode != 0:
                        partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                            "\n".join(log_chunks),
                            secret_values=secret_values_for_scrub,
                            redactor=self._log_redactor,
                        )
                        raise ComposeExecutionError(
                            "Failed to pull OCI image.",
                            code=AgentErrorCode.OCI_PULL_FAILED,
                            phase="pull",
                            details=partial_provenance,
                        )
                else:
                    services_dict = base_compose.get("services") or {}
                    has_build = any(
                        isinstance(s, dict) and s.get("build") is not None
                        for s in services_dict.values()
                    )
                    if has_build:
                        build_res = self._compose_runner([*base_argv, "build"], timeout_s=_BUILD_TIMEOUT_S, env=cmd_env)
                        log_chunks.append(build_res.stdout + "\n" + build_res.stderr)
                        if build_res.returncode != 0:
                            partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                                "\n".join(log_chunks),
                                secret_values=secret_values_for_scrub,
                                redactor=self._log_redactor,
                            )
                            raise ComposeExecutionError(
                                "docker compose build failed.",
                                code=AgentErrorCode.BUILD_FAILED,
                                phase="build",
                                details=partial_provenance,
                            )
                    has_pull = any(
                        isinstance(s, dict) and s.get("build") is None and s.get("image") is not None
                        for s in services_dict.values()
                    )
                    if has_pull:
                        pull_res = self._compose_runner([*base_argv, "pull"], timeout_s=_BUILD_TIMEOUT_S, env=cmd_env)
                        log_chunks.append(pull_res.stdout + "\n" + pull_res.stderr)
                        if pull_res.returncode != 0:
                            partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                                "\n".join(log_chunks),
                                secret_values=secret_values_for_scrub,
                                redactor=self._log_redactor,
                            )
                            raise ComposeExecutionError(
                                "docker compose pull failed.",
                                code=AgentErrorCode.OCI_PULL_FAILED,
                                phase="pull",
                                details=partial_provenance,
                            )
                        self._tag_non_build_git_images(
                            app_id=params.app_id,
                            base_compose=base_compose,
                            image_tags=image_tags,
                        )
                up_args = [*base_argv, "up", "-d", "--remove-orphans"]
            elif params.action == "start":
                up_args = [*base_argv, "up", "-d", "--no-build", "--remove-orphans"]
            elif params.action == "restart":
                up_args = [*base_argv, "up", "-d", "--force-recreate", "--no-build", "--remove-orphans"]
            else:
                # rollback: never rebuild
                up_args = [*base_argv, "up", "-d", "--no-build", "--remove-orphans"]

            up_res = self._compose_runner(up_args, timeout_s=_COMPOSE_TIMEOUT_S, env=cmd_env)
            log_chunks.append(up_res.stdout + "\n" + up_res.stderr)
            if up_res.returncode != 0:
                partial_provenance["log_tail"] = _sanitize_and_truncate_log_tail(
                    "\n".join(log_chunks),
                    secret_values=secret_values_for_scrub,
                    redactor=self._log_redactor,
                )
                raise ComposeExecutionError(
                    "docker compose up failed.",
                    code=AgentErrorCode.COMPOSE_FAILED,
                    phase="up",
                    details=partial_provenance,
                )

            # 8. Healthcheck polling (IMP-LC-01: no automatic rollback on failure/timeout)
            final_inspect = self._poll_health(
                app_id=params.app_id,
                app_row_id=params.app_row_id,
                timeout_s=params.health_wait_timeout_s,
                interval_s=params.health_poll_interval_s,
            )
            log_tail = _sanitize_and_truncate_log_tail(
                "\n".join(log_chunks),
                secret_values=secret_values_for_scrub,
                redactor=self._log_redactor,
            )
            partial_provenance["log_tail"] = log_tail

            if final_inspect is None or final_inspect.get("derived_actual_state") != "running_healthy":
                raise ComposeExecutionError(
                    "Application did not reach running_healthy state before timeout.",
                    code=AgentErrorCode.HEALTHCHECK_TIMEOUT,
                    phase="healthcheck",
                    details=partial_provenance,
                )

            # 9. Best-effort tag retention pruning (IMP-LC-03)
            if params.source.type == "git" and params.action == "deploy":
                self._prune_old_image_tags(
                    app_id=params.app_id,
                    service_names=list((base_compose.get("services") or {}).keys()),
                    active_tags=set(image_tags.values()),
                    retain_count=params.retain_image_tags,
                )

            return {
                "app_id": params.app_id,
                "deployment_id": params.deployment_id,
                "action": params.action,
                "source_revision": source_revision,
                "override_sha256": override_sha256,
                "override_yaml": override_yaml,
                "image_tags": image_tags,
                "derived_actual_state": "running_healthy",
                "log_tail": log_tail,
            }
        finally:
            resolved_secrets.clear()
            secret_values_for_scrub.clear()
            try:
                if os.path.lexists(env_path):
                    os.unlink(env_path)
            except OSError:
                logger.warning("Failed to delete ephemeral env file for deployment=%s.", params.deployment_id)
            lock.release()

    def stop_stack(self, params: StopStackParams) -> dict[str, Any]:
        """Non-destructively stop a managed stack (never passes ``-v``/``--volumes``)."""
        lock = self._get_app_lock(params.app_id)
        if not lock.acquire(blocking=False):
            raise StackLockError(f"Another operation is already running for app '{params.app_id}'.")
        try:
            caddy_removed = False
            if self._caddy_manager is not None:
                try:
                    caddy_removed = bool(self._caddy_manager.remove_route(params.app_id))
                except Exception:
                    logger.warning("Caddy route cleanup failed during stop for app=%s.", params.app_id)

            override_path = self._override_path(params.app_id)
            project_dir = Path(os.path.realpath(self._projects_root)) / params.app_id
            oci_dir = self._oci_stage_dir(params.app_id)
            active_dir = project_dir if (project_dir / "compose.yaml").is_file() else oci_dir
            compose_file = active_dir / "compose.yaml"

            stopped_via_compose = False
            if compose_file.is_file() and override_path.is_file():
                argv = [
                    *self._compose_base_argv(
                        app_id=params.app_id,
                        project_dir=active_dir,
                        compose_file=compose_file,
                        override_path=override_path,
                    ),
                    "down",
                    "--remove-orphans",
                ]
                res = self._compose_runner(argv, timeout_s=_DOWN_TIMEOUT_S, env=_minimal_compose_env())
                stopped_via_compose = res.returncode == 0

            stopped_containers: list[str] = []
            if not stopped_via_compose:
                # Fallback: stop/remove labeled containers via docker-py without touching volumes.
                client: Any = None
                try:
                    client = self._docker_client_factory()
                    containers = client.containers.list(
                        all=True,
                        filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}={params.app_id}"]},
                    )
                    for cont in containers or []:
                        cid = str(getattr(cont, "id", ""))[:12]
                        try:
                            cont.stop(timeout=15)
                        except Exception:
                            pass
                        try:
                            cont.remove(v=False, force=True)
                            stopped_containers.append(cid)
                        except Exception:
                            pass
                except Exception as exc:
                    raise DockerUnavailableError("Unable to stop stack containers.") from exc
                finally:
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass

            return {
                "app_id": params.app_id,
                "derived_actual_state": "stopped",
                "stopped_via_compose": stopped_via_compose,
                "removed_containers": stopped_containers,
                "caddy_removed": caddy_removed,
            }
        finally:
            lock.release()

    def purge_stack(self, params: PurgeStackParams) -> dict[str, Any]:
        """Destructively purge labeled stack resources and optionally images/project dir."""
        lock = self._get_app_lock(params.app_id)
        if not lock.acquire(blocking=False):
            raise StackLockError(f"Another operation is already running for app '{params.app_id}'.")
        try:
            caddy_removed = False
            if self._caddy_manager is not None:
                try:
                    caddy_removed = bool(self._caddy_manager.remove_route(params.app_id))
                except Exception:
                    logger.warning("Caddy route cleanup failed during purge for app=%s.", params.app_id)

            override_path = self._override_path(params.app_id)
            project_dir = Path(os.path.realpath(self._projects_root)) / params.app_id
            oci_dir = self._oci_stage_dir(params.app_id)
            active_dir = project_dir if (project_dir / "compose.yaml").is_file() else oci_dir
            compose_file = active_dir / "compose.yaml"

            if compose_file.is_file() and override_path.is_file():
                argv = [
                    *self._compose_base_argv(
                        app_id=params.app_id,
                        project_dir=active_dir,
                        compose_file=compose_file,
                        override_path=override_path,
                    ),
                    "down",
                    "--volumes",
                    "--remove-orphans",
                ]
                self._compose_runner(argv, timeout_s=_DOWN_TIMEOUT_S, env=_minimal_compose_env())

            removed_containers: list[str] = []
            removed_volumes: list[str] = []
            removed_networks: list[str] = []
            removed_images: list[str] = []
            label_filter = {"label": [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}={params.app_id}"]}

            client: Any = None
            try:
                client = self._docker_client_factory()
                for cont in client.containers.list(all=True, filters=label_filter) or []:
                    cid = str(getattr(cont, "id", ""))[:12]
                    try:
                        cont.remove(v=True, force=True)
                        removed_containers.append(cid)
                    except Exception:
                        logger.warning("Failed to remove container %s during purge.", cid)

                for vol in client.volumes.list(filters=label_filter) or []:
                    vname = str(getattr(vol, "name", ""))
                    if not vname:
                        continue
                    try:
                        vol.remove(force=True)
                        removed_volumes.append(vname)
                    except Exception:
                        logger.warning("Failed to remove volume %s during purge.", vname)

                for net in client.networks.list(filters=label_filter) or []:
                    nname = str(getattr(net, "name", ""))
                    if not nname or nname == "hub_ingress":
                        continue
                    try:
                        net.remove()
                        removed_networks.append(nname)
                    except Exception:
                        logger.warning("Failed to remove network %s during purge.", nname)

                if params.remove_images:
                    prefix = f"{_TAG_PREFIX}{params.app_id}/"
                    seen_tags: set[str] = set()
                    for img in client.images.list() or []:
                        for tag in getattr(img, "tags", None) or []:
                            if isinstance(tag, str) and tag.startswith(prefix) and tag not in seen_tags:
                                seen_tags.add(tag)
                                try:
                                    client.images.remove(image=tag, force=False)
                                    removed_images.append(tag)
                                except Exception:
                                    logger.warning("Failed to remove image %s during purge.", tag)
            except Exception as exc:
                raise DockerUnavailableError("Unable to complete stack resource purge.") from exc
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass

            # Clean up agent-owned override and OCI stage dirs.
            for agent_dir in (override_path.parent, oci_dir):
                if os.path.lexists(agent_dir):
                    shutil.rmtree(agent_dir, ignore_errors=True)

            removed_project_dir = False
            if params.remove_project_dir:
                canonical_root = Path(os.path.realpath(self._projects_root))
                candidate = canonical_root / params.app_id
                if os.path.lexists(candidate):
                    resolved = Path(os.path.realpath(candidate))
                    if (
                        resolved != canonical_root
                        and resolved.is_relative_to(canonical_root)
                        and stat.S_ISDIR(os.lstat(candidate).st_mode)
                    ):
                        shutil.rmtree(candidate)
                        removed_project_dir = True
                    else:
                        raise ComposePolicyError(
                            "Refusing to remove project directory outside projects_root.",
                            code=AgentErrorCode.BIND_MOUNT_ESCAPE,
                            phase="preflight",
                        )

            removed_secrets_file = False
            if params.remove_secrets:
                remove_fn = getattr(self._secret_provider, "remove_secrets_file", None)
                if callable(remove_fn):
                    removed_secrets_file = bool(remove_fn(params.app_id))

            return {
                "app_id": params.app_id,
                "removed_containers": removed_containers,
                "removed_volumes": removed_volumes,
                "removed_networks": removed_networks,
                "removed_images": removed_images,
                "removed_project_dir": removed_project_dir,
                "removed_secrets_file": removed_secrets_file,
                "caddy_removed": caddy_removed,
            }
        finally:
            lock.release()
