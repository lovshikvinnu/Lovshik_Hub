"""Static Docker Compose security inspection for M1 registration validation."""

from __future__ import annotations

import ipaddress
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hub.schemas.common import ErrorDetail
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.paths import validate_bind_mount_source
from hub.validation.schemas import ManifestSchema
from hub.validation.secrets import detect_literal_secret_issue

_ALLOWED_TOP_LEVEL_KEYS = frozenset({"services", "networks", "volumes", "name"})
_ALLOWED_LONG_VOLUME_KEYS = frozenset({"type", "source", "target", "read_only"})
_FORBIDDEN_TOP_VOLUME_KEYS = frozenset({"driver", "driver_opts", "external", "name"})
_FORBIDDEN_PORT_BINDINGS = frozenset({80, 443})
_ALLOWED_SHORT_VOLUME_MODES = frozenset({"ro", "rw", "z", "Z", "delegated", "cached", "consistent"})
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SHORT_PORT_RE = re.compile(
    r"^(?:(?:\[(?P<ipv6>[^\]]+)\]|(?P<ipv4>[^:]+)):)?(?P<host>[0-9]+):(?P<container>[0-9]+)(?:/(?P<proto>[a-zA-Z]+))?$"
)
_EXPOSE_PORT_RE = re.compile(r"^(?P<port>[0-9]+)(?:/(?P<proto>[a-zA-Z]+))?$")


@dataclass(frozen=True)
class ComposeInspectionSummary:
    """Normalized static metadata extracted from an inspected compose.yaml."""

    service_names: tuple[str, ...]
    declared_volumes: tuple[str, ...]
    verified_bind_sources: tuple[Path, ...]


def _normalize_security_opt(raw_opt: str) -> str:
    compact = re.sub(r"\s+", "", raw_opt.strip().lower())
    return compact.replace("=", ":")


def _is_forbidden_security_opt(raw_opt: str) -> bool:
    normalized = _normalize_security_opt(raw_opt)
    return normalized in {
        "seccomp:unconfined",
        "apparmor:unconfined",
        "label:disable",
    }


def _split_short_volume_parts(spec: str) -> list[str] | None:
    if not spec or "\x00" in spec or spec != spec.strip():
        return None
    # Detect Windows drive paths such as C:\foo:/bar before splitting on ':'.
    if re.match(r"^[A-Za-z]:[/\\]", spec):
        return [spec]
    return spec.split(":")


def _is_named_volume_source(source: str) -> bool:
    if source in {".", ".."}:
        return False
    if "/" in source or "\\" in source or source.startswith("."):
        return False
    return bool(re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$", source))


def _validate_volume_mode(mode_part: str) -> bool:
    if not mode_part:
        return False
    tokens = [tok for tok in mode_part.split(",") if tok]
    if not tokens:
        return False
    return all(tok in _ALLOWED_SHORT_VOLUME_MODES for tok in tokens)


def _inspect_service_volumes(
    service_name: str,
    raw_volumes: Any,
    *,
    declared_volumes: set[str],
    canonical_project_dir: Path | None,
    errors: list[ErrorDetail],
    verified_bind_sources: list[Path],
) -> None:
    base_field = f"services.{service_name}.volumes"
    if not isinstance(raw_volumes, list):
        errors.append(ErrorDetail(field=base_field, issue="Service volumes must be a list."))
        return

    for idx, entry in enumerate(raw_volumes):
        item_field = f"{base_field}[{idx}]"
        if isinstance(entry, str):
            parts = _split_short_volume_parts(entry)
            if parts is None or len(parts) not in (2, 3):
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Volume short syntax must be '<source>:<target>[:<mode>]' and cannot be anonymous.",
                    )
                )
                continue

            source, target = parts[0], parts[1]
            if not source or not target or not target.startswith("/"):
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Volume entry must specify a valid source and absolute container target path.",
                    )
                )
                continue
            if len(parts) == 3 and not _validate_volume_mode(parts[2]):
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Volume entry contains an unsupported mount mode.",
                    )
                )
                continue

            if _is_named_volume_source(source):
                if source not in declared_volumes:
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue=f"Named volume '{source}' must be declared under top-level volumes.",
                        )
                    )
            elif canonical_project_dir is None:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue=(
                            "Relative bind mounts require the trusted application project directory "
                            "to exist at the canonical projects root; use a declared named volume instead."
                        ),
                    )
                )
            else:
                try:
                    resolved = validate_bind_mount_source(
                        source,
                        canonical_project_dir,
                        field_path=item_field,
                    )
                except RegistrationValidationError as exc:
                    errors.extend(exc.errors)
                else:
                    verified_bind_sources.append(resolved)
        elif isinstance(entry, dict):
            unknown_vol_keys = sorted(set(entry.keys()) - _ALLOWED_LONG_VOLUME_KEYS)
            if unknown_vol_keys:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue=(
                            "Unsupported long volume syntax keys are not permitted in M1: "
                            f"{', '.join(unknown_vol_keys)}."
                        ),
                    )
                )
                continue

            if "read_only" in entry and not isinstance(entry["read_only"], bool):
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.read_only",
                        issue="Volume read_only option must be a boolean.",
                    )
                )
                continue

            vol_type = entry.get("type")
            source = entry.get("source")
            target = entry.get("target")
            if not isinstance(vol_type, str) or vol_type not in {"volume", "bind"}:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Long volume syntax must declare type 'volume' or 'bind'.",
                    )
                )
                continue
            if not isinstance(target, str) or not target.startswith("/"):
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.target",
                        issue="Volume target must be an absolute container path.",
                    )
                )
                continue
            if not isinstance(source, str) or not source:
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.source",
                        issue="Anonymous volumes without an explicit source are prohibited.",
                    )
                )
                continue

            if vol_type == "volume":
                if not _is_named_volume_source(source) or source not in declared_volumes:
                    errors.append(
                        ErrorDetail(
                            field=f"{item_field}.source",
                            issue=f"Named volume '{source}' must be declared under top-level volumes.",
                        )
                    )
            elif canonical_project_dir is None:
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.source",
                        issue=(
                            "Relative bind mounts require the trusted application project directory "
                            "to exist at the canonical projects root; use a declared named volume instead."
                        ),
                    )
                )
            else:
                try:
                    resolved = validate_bind_mount_source(
                        source,
                        canonical_project_dir,
                        field_path=f"{item_field}.source",
                    )
                except RegistrationValidationError as exc:
                    errors.extend(exc.errors)
                else:
                    verified_bind_sources.append(resolved)
        else:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue="Volume entry must be a short string or long mapping.",
                )
            )


def _parse_port_number(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 65535 else None
    if isinstance(raw, str) and raw.isascii() and raw.isdigit():
        num = int(raw)
        return num if 1 <= num <= 65535 else None
    return None


def _inspect_service_ports(
    service_name: str,
    raw_ports: Any,
    *,
    declared_ports: set[tuple[str, int, str]],
    errors: list[ErrorDetail],
) -> None:
    base_field = f"services.{service_name}.ports"
    if not isinstance(raw_ports, list):
        errors.append(ErrorDetail(field=base_field, issue="Service ports must be a list."))
        return

    for idx, entry in enumerate(raw_ports):
        item_field = f"{base_field}[{idx}]"
        host_port: int | None = None
        container_port: int | None = None
        protocol = "tcp"

        if isinstance(entry, bool):
            errors.append(
                ErrorDetail(field=item_field, issue="Port entry cannot be a boolean.")
            )
            continue

        if isinstance(entry, int):
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue="Implicit or random host port bindings (e.g., bare container port) are prohibited.",
                )
            )
            continue

        if isinstance(entry, str):
            raw = entry.strip()
            match = _SHORT_PORT_RE.match(raw)
            if match is None:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Port syntax must explicitly specify '[host_ip:]host_port:container_port[/proto]' without ranges or omitted host ports.",
                    )
                )
                continue
            ipv6_raw = match.group("ipv6")
            ipv4_raw = match.group("ipv4")
            if ipv6_raw is not None:
                try:
                    parsed_ip = ipaddress.ip_address(ipv6_raw)
                except ValueError:
                    parsed_ip = None
                if not isinstance(parsed_ip, ipaddress.IPv6Address):
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue="Bracketed port host_ip must be a valid IPv6 address.",
                        )
                    )
                    continue
            elif ipv4_raw is not None:
                try:
                    parsed_ip = ipaddress.ip_address(ipv4_raw)
                except ValueError:
                    parsed_ip = None
                if not isinstance(parsed_ip, ipaddress.IPv4Address):
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue="Port host_ip must be a valid IPv4 address or bracketed IPv6 address.",
                        )
                    )
                    continue

            host_port = _parse_port_number(match.group("host"))
            container_port = _parse_port_number(match.group("container"))
            raw_proto = match.group("proto")
            if raw_proto is not None:
                protocol = raw_proto.lower()
                if protocol not in {"tcp", "udp"}:
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue="Port protocol must be 'tcp' or 'udp'.",
                        )
                    )
                    continue

        elif isinstance(entry, dict):
            allowed_keys = {"target", "published", "protocol", "host_ip", "mode"}
            unknown_keys = sorted(set(entry.keys()) - allowed_keys)
            if unknown_keys:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue=f"Unsupported long port keys: {', '.join(unknown_keys)}.",
                    )
                )
                continue

            container_port = _parse_port_number(entry.get("target"))
            host_port = _parse_port_number(entry.get("published"))
            if host_port is None or container_port is None:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Long port syntax requires valid integer 'published' and 'target' ports (1..65535).",
                    )
                )
                continue

            raw_proto = entry.get("protocol", "tcp")
            if not isinstance(raw_proto, str) or raw_proto.lower() not in {"tcp", "udp"}:
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.protocol",
                        issue="Port protocol must be 'tcp' or 'udp'.",
                    )
                )
                continue
            protocol = raw_proto.lower()

            if "host_ip" in entry and entry["host_ip"] is not None:
                raw_ip = entry["host_ip"]
                if not isinstance(raw_ip, str):
                    errors.append(
                        ErrorDetail(
                            field=f"{item_field}.host_ip",
                            issue="Port host_ip must be an IP address string.",
                        )
                    )
                    continue
                try:
                    ipaddress.ip_address(raw_ip)
                except ValueError:
                    errors.append(
                        ErrorDetail(
                            field=f"{item_field}.host_ip",
                            issue="Port host_ip must be a valid IPv4 or IPv6 address.",
                        )
                    )
                    continue

            if "mode" in entry and entry["mode"] not in {"host", "ingress"}:
                errors.append(
                    ErrorDetail(
                        field=f"{item_field}.mode",
                        issue="Port mode must be 'host' or 'ingress'.",
                    )
                )
                continue
        else:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue="Port entry must be a valid Compose short string or long mapping.",
                )
            )
            continue

        if host_port is None or container_port is None:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue="Port numbers must be integers in 1..65535.",
                )
            )
            continue

        if host_port in _FORBIDDEN_PORT_BINDINGS:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue=f"Direct host port binding to {host_port} is prohibited.",
                )
            )
            continue

        if (service_name, container_port, protocol) not in declared_ports:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue=(
                        f"Published port {container_port}/{protocol} on service '{service_name}' "
                        "is not declared in hub-app.yaml runtime.ports."
                    ),
                )
            )


def _inspect_service_expose(
    service_name: str,
    raw_expose: Any,
    *,
    errors: list[ErrorDetail],
) -> None:
    base_field = f"services.{service_name}.expose"
    if not isinstance(raw_expose, list):
        errors.append(ErrorDetail(field=base_field, issue="Service expose must be a list."))
        return

    for idx, entry in enumerate(raw_expose):
        item_field = f"{base_field}[{idx}]"
        if isinstance(entry, bool):
            errors.append(ErrorDetail(field=item_field, issue="Expose entry cannot be a boolean."))
        elif isinstance(entry, int):
            if entry < 1 or entry > 65535:
                errors.append(
                    ErrorDetail(field=item_field, issue="Exposed port must be between 1 and 65535.")
                )
        elif isinstance(entry, str):
            match = _EXPOSE_PORT_RE.match(entry.strip())
            if match is None:
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Expose entry must be '<port>' or '<port>/<tcp|udp>'.",
                    )
                )
                continue
            port_num = _parse_port_number(match.group("port"))
            proto = match.group("proto")
            if port_num is None or (proto is not None and proto.lower() not in {"tcp", "udp"}):
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Expose entry must use a valid port (1..65535) and optional tcp/udp protocol.",
                    )
                )
        else:
            errors.append(
                ErrorDetail(
                    field=item_field,
                    issue="Expose entry must be an integer or '<port>[/proto]' string.",
                )
            )


def _inspect_service_environment(
    service_name: str,
    raw_env: Any,
    *,
    errors: list[ErrorDetail],
) -> None:
    base_field = f"services.{service_name}.environment"
    if raw_env is None:
        return

    if isinstance(raw_env, dict):
        for key, value in raw_env.items():
            if not isinstance(key, str) or not _ENV_KEY_RE.match(key):
                errors.append(
                    ErrorDetail(
                        field=base_field,
                        issue="Compose environment mapping keys must be valid environment variable identifiers.",
                    )
                )
                continue
            if value is not None and not isinstance(value, (str, int, float, bool)):
                errors.append(
                    ErrorDetail(
                        field=f"{base_field}.{key}",
                        issue="Compose environment values must be scalar values or null.",
                    )
                )
                continue
            if isinstance(value, float) and not math.isfinite(value):
                errors.append(
                    ErrorDetail(
                        field=f"{base_field}.{key}",
                        issue="Compose environment numeric values must be finite.",
                    )
                )
                continue
            issue = detect_literal_secret_issue(key, value, allow_compose_var_ref=True)
            if issue is not None:
                errors.append(ErrorDetail(field=f"{base_field}.{key}", issue=issue))
        return

    if isinstance(raw_env, list):
        for idx, entry in enumerate(raw_env):
            item_field = f"{base_field}[{idx}]"
            if not isinstance(entry, str) or not entry.strip():
                errors.append(
                    ErrorDetail(
                        field=item_field,
                        issue="Compose environment list entries must be non-empty strings.",
                    )
                )
                continue
            if "=" in entry:
                key, value = entry.split("=", maxsplit=1)
                key = key.strip()
                if not _ENV_KEY_RE.match(key):
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue="Compose environment entry must have a valid environment variable name.",
                        )
                    )
                    continue
                issue = detect_literal_secret_issue(key, value, allow_compose_var_ref=True)
                if issue is not None:
                    errors.append(ErrorDetail(field=f"{item_field}({key})", issue=issue))
            else:
                key = entry.strip()
                if not _ENV_KEY_RE.match(key):
                    errors.append(
                        ErrorDetail(
                            field=item_field,
                            issue="Compose environment pass-through entry must be a valid variable name.",
                        )
                    )
        return

    errors.append(
        ErrorDetail(
            field=base_field,
            issue="Compose environment must be a mapping or a list of 'KEY=VALUE' strings.",
        )
    )


def inspect_compose_document(
    compose_data: dict[Any, Any],
    manifest: ManifestSchema,
    canonical_project_dir: Path | None,
) -> ComposeInspectionSummary:
    """Statically inspect compose.yaml against M1 security rules and manifest declarations."""
    errors: list[ErrorDetail] = []

    for key in compose_data:
        if not isinstance(key, str):
            errors.append(
                ErrorDetail(field="compose", issue="Top-level Compose keys must be strings.")
            )

    if "include" in compose_data:
        errors.append(
            ErrorDetail(
                field="include",
                issue="Compose 'include' directives referencing external files are prohibited in M1.",
            )
        )

    if "name" in compose_data:
        name_val = compose_data["name"]
        if not isinstance(name_val, str) or not name_val.strip():
            errors.append(
                ErrorDetail(field="name", issue="Top-level Compose 'name' must be a non-empty string.")
            )

    raw_networks = compose_data.get("networks")
    if "networks" in compose_data and raw_networks is not None:
        if not isinstance(raw_networks, dict):
            errors.append(ErrorDetail(field="networks", issue="Top-level networks must be a mapping."))
        else:
            for net_name, net_cfg in raw_networks.items():
                if not isinstance(net_name, str) or not net_name.strip():
                    errors.append(
                        ErrorDetail(field="networks", issue="Network names must be non-empty strings.")
                    )
                elif net_cfg is not None and not isinstance(net_cfg, dict):
                    errors.append(
                        ErrorDetail(
                            field=f"networks.{net_name}",
                            issue="Network configuration must be a mapping or null.",
                        )
                    )

    declared_volumes: set[str] = set()
    raw_volumes = compose_data.get("volumes")
    if "volumes" in compose_data and raw_volumes is not None:
        if not isinstance(raw_volumes, dict):
            errors.append(ErrorDetail(field="volumes", issue="Top-level volumes must be a mapping."))
        else:
            for vol_name, vol_cfg in raw_volumes.items():
                if not isinstance(vol_name, str) or not vol_name.strip():
                    errors.append(
                        ErrorDetail(field="volumes", issue="Volume names must be non-empty strings.")
                    )
                    continue
                if vol_cfg is not None and not isinstance(vol_cfg, dict):
                    errors.append(
                        ErrorDetail(
                            field=f"volumes.{vol_name}",
                            issue="Volume configuration must be a mapping or null.",
                        )
                    )
                    continue
                if isinstance(vol_cfg, dict):
                    disallowed = sorted(set(vol_cfg.keys()) & _FORBIDDEN_TOP_VOLUME_KEYS)
                    if disallowed:
                        errors.append(
                            ErrorDetail(
                                field=f"volumes.{vol_name}",
                                issue=(
                                    "Top-level named volumes cannot declare external, custom driver, "
                                    f"or host-binding volume options ({', '.join(disallowed)})."
                                ),
                            )
                        )
                        continue
                declared_volumes.add(vol_name)

    raw_services = compose_data.get("services")
    if not isinstance(raw_services, dict) or not raw_services:
        errors.append(
            ErrorDetail(
                field="services",
                issue="Compose file must define a non-empty 'services' mapping.",
            )
        )
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Compose static inspection failed.",
            errors=errors,
        )

    service_names: list[str] = []
    declared_ports = {
        (port.service, port.container_port, port.protocol) for port in manifest.runtime.ports
    }
    verified_bind_sources: list[Path] = []

    if manifest.runtime.entrypoint_service not in raw_services:
        errors.append(
            ErrorDetail(
                field="runtime.entrypoint_service",
                issue=(
                    f"Entrypoint service '{manifest.runtime.entrypoint_service}' was not found in Compose services."
                ),
            )
        )

    for port_decl in manifest.runtime.ports:
        if port_decl.service not in raw_services:
            errors.append(
                ErrorDetail(
                    field="runtime.ports",
                    issue=(
                        f"Declared port service '{port_decl.service}' was not found in Compose services."
                    ),
                )
            )

    if manifest.backup is not None and manifest.backup.pre_backup_hook is not None:
        hook_service = manifest.backup.pre_backup_hook.service
        if hook_service not in raw_services:
            errors.append(
                ErrorDetail(
                    field="backup.pre_backup_hook.service",
                    issue=f"Backup hook service '{hook_service}' was not found in Compose services.",
                )
            )

    for service_name, service_cfg in raw_services.items():
        if not isinstance(service_name, str) or not service_name.strip():
            errors.append(
                ErrorDetail(field="services", issue="Compose service names must be non-empty strings.")
            )
            continue
        service_names.append(service_name)
        if not isinstance(service_cfg, dict):
            errors.append(
                ErrorDetail(
                    field=f"services.{service_name}",
                    issue="Compose service definition must be a mapping.",
                )
            )
            continue

        if "privileged" in service_cfg:
            if service_cfg["privileged"] is not False:
                errors.append(
                    ErrorDetail(
                        field=f"services.{service_name}.privileged",
                        issue="Privileged containers are prohibited.",
                    )
                )

        for forbidden_field, message in (
            ("network_mode", "network_mode is prohibited in M1; use Compose networks instead."),
            ("pid", "Sharing host or external PID namespaces via 'pid' is prohibited."),
            ("ipc", "Sharing host or external IPC namespaces via 'ipc' is prohibited."),
            ("cap_add", "Adding Linux capabilities via 'cap_add' is prohibited in M1."),
            ("devices", "Host device passthrough via 'devices' is prohibited."),
            ("extends", "Service 'extends' referencing external Compose definitions is prohibited in M1."),
            ("volumes_from", "Service 'volumes_from' referencing external containers is prohibited in M1."),
        ):
            if forbidden_field in service_cfg:
                errors.append(
                    ErrorDetail(field=f"services.{service_name}.{forbidden_field}", issue=message)
                )

        if "security_opt" in service_cfg:
            sec_opts = service_cfg["security_opt"]
            if not isinstance(sec_opts, list) or not all(isinstance(opt, str) for opt in sec_opts):
                errors.append(
                    ErrorDetail(
                        field=f"services.{service_name}.security_opt",
                        issue="security_opt must be a list of strings.",
                    )
                )
            else:
                for idx, opt in enumerate(sec_opts):
                    if _is_forbidden_security_opt(opt):
                        errors.append(
                            ErrorDetail(
                                field=f"services.{service_name}.security_opt[{idx}]",
                                issue="Security options that disable seccomp, AppArmor, or SELinux confinement are prohibited.",
                            )
                        )

        if "volumes" in service_cfg:
            _inspect_service_volumes(
                service_name,
                service_cfg["volumes"],
                declared_volumes=declared_volumes,
                canonical_project_dir=canonical_project_dir,
                errors=errors,
                verified_bind_sources=verified_bind_sources,
            )

        if "ports" in service_cfg:
            _inspect_service_ports(
                service_name,
                service_cfg["ports"],
                declared_ports=declared_ports,
                errors=errors,
            )

        if "expose" in service_cfg:
            _inspect_service_expose(service_name, service_cfg["expose"], errors=errors)

        if "environment" in service_cfg:
            _inspect_service_environment(service_name, service_cfg["environment"], errors=errors)

    # Note: unknown top-level/service keys outside the M1 security grammar are explicitly
    # permitted for standard Compose compatibility (normalized by M3 docker compose config).
    _ = _ALLOWED_TOP_LEVEL_KEYS

    if errors:
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Compose static security inspection failed.",
            errors=errors,
        )

    return ComposeInspectionSummary(
        service_names=tuple(sorted(service_names)),
        declared_volumes=tuple(sorted(declared_volumes)),
        verified_bind_sources=tuple(verified_bind_sources),
    )
