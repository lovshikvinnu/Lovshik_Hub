"""Tier-2 operator configuration overrides validation, persistence, and 3-tier resolution.

Plane-separation rule: must NEVER import ``docker``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from hub.agent.protocol import EffectiveConfig, EffectivePortBinding
from hub.api.errors import ErrorCode, HubAPIError
from hub.api.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, decode_cursor, encode_cursor
from hub.audit.service import record_event
from hub.config.settings import Settings
from hub.db.models.app import App
from hub.db.models.app_config_override import AppConfigOverride
from hub.db.models.app_port_approval import AppPortApproval
from hub.db.models.audit_event import AuditActorType, AuditOutcome
from hub.db.models.deployment import Deployment, DeploymentStatus
from hub.db.models.route import Route
from hub.db.models.user import User
from hub.db.session import OrmSession
from hub.schemas.overrides import (
    AppOverridesPayload,
    AppOverridesViewResponse,
    AppOverrideVersionResponse,
    EffectiveDiffRow,
    OverridePutRequest,
    Tier1LimitsView,
)
from hub.validation.exceptions import RegistrationValidationError
from hub.validation.secrets import detect_literal_secret_issue
from hub.validation.service import validate_manifest_yaml

DEFAULT_MEMORY_MB = 512.0
DEFAULT_CPUS = 1.0
DEFAULT_LOG_MAX_SIZE = "10m"
DEFAULT_LOG_MAX_FILE = "3"
DEFAULT_HEALTH_POLL_INTERVAL_S = 2

MIN_MEMORY_MB = 64
MIN_CPUS = 0.1
MIN_LOG_FILE = 1
MAX_LOG_FILE = 10
MAX_LOG_SIZE_BYTES = 50 * 1024 * 1024
MIN_HEALTH_WAIT_TIMEOUT_S = 10
MIN_HEALTH_POLL_INTERVAL_S = 2
MAX_HEALTH_POLL_INTERVAL_S = 30
MAX_ENV_KEYS = 64
MAX_ENV_VALUE_BYTES = 4096

_ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_LOG_SIZE_RE = re.compile(r"^([1-9][0-9]*)([kKmM])$")

_RESERVED_ENV_KEYS = frozenset({"PATH", "HOME", "SHELL", "USER", "LOGNAME", "TMPDIR"})
_RESERVED_ENV_PREFIXES = ("LD_", "DOCKER_", "GIT_", "SOPS_", "HUB_")


@dataclass(frozen=True)
class EffectiveBundle:
    """Resolved 3-tier effective config plus healthcheck timeouts, metadata, and diff view."""

    effective_config: EffectiveConfig
    health_wait_timeout_s: int
    health_poll_interval_s: int
    override_version: int | None
    override_sha256: str | None
    clamped_fields: tuple[str, ...]
    tier1_limits: Tier1LimitsView
    diff_rows: list[EffectiveDiffRow]
    active_override: AppConfigOverride | None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _forbidden_host_ports(settings: Settings) -> frozenset[int]:
    return frozenset({22, 80, 443, settings.caddy_http_port, settings.caddy_https_port})


def _get_live_app(db: OrmSession, app_id: str) -> App:
    app_row = db.scalars(
        select(App).where(
            App.app_id == app_id,
            App.unregistered_at.is_(None),
            App.purged_at.is_(None),
        )
    ).first()
    if app_row is None:
        raise HubAPIError(ErrorCode.RESOURCE_NOT_FOUND, "Requested application was not found.")
    return app_row


def _parse_app_manifest(app_row: App) -> Any:
    try:
        return validate_manifest_yaml(app_row.manifest_yaml)
    except RegistrationValidationError as exc:
        raise HubAPIError(ErrorCode.MANIFEST_VALIDATION_FAILED, exc.detail) from exc


def _parse_override_dict(row: AppConfigOverride | None) -> dict[str, Any]:
    if row is None:
        return {}
    try:
        parsed = json.loads(row.overrides_json)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _flatten_dotted(data: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for section, value in data.items():
        if isinstance(value, dict):
            for key, inner in value.items():
                flat[f"{section}.{key}"] = inner
        else:
            flat[section] = value
    return flat


def _parse_log_size_bytes(raw: Any) -> tuple[str, int]:
    if not isinstance(raw, str):
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "logging.max_size must be a string matching '<positive integer><k|m>'.",
        )
    if "\x00" in raw or any(ch.isspace() for ch in raw):
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "logging.max_size must not contain whitespace or NUL bytes.",
        )
    match = _LOG_SIZE_RE.fullmatch(raw)
    if match is None:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "logging.max_size must match '^[1-9][0-9]*[kKmM]$'.",
        )
    amount = int(match.group(1))
    unit = match.group(2).lower()
    multiplier = 1024 if unit == "k" else 1024 * 1024
    total_bytes = amount * multiplier
    if total_bytes > MAX_LOG_SIZE_BYTES:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"logging.max_size exceeds the maximum allowed size ({MAX_LOG_SIZE_BYTES} bytes).",
        )
    return f"{amount}{unit}", total_bytes


def _validate_strict_int_range(
    value: Any,
    *,
    field_name: str,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"{field_name} must be an integer.",
        )
    if value < minimum or value > maximum:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"{field_name} must be between {minimum} and {maximum}.",
        )
    return value


def _validate_strict_float_range(
    value: Any,
    *,
    field_name: str,
    minimum: float,
    maximum: float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"{field_name} must be a finite number.",
        )
    num = float(value)
    if not math.isfinite(num):
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"{field_name} must be a finite number.",
        )
    if num < minimum or num > maximum:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            f"{field_name} must be between {minimum} and {maximum}.",
        )
    return num


def _validate_and_normalize_overrides(
    payload: AppOverridesPayload,
    *,
    manifest: Any,
    settings: Settings,
) -> tuple[dict[str, Any], list[str]]:
    """Validate Tier-2 operator overrides and return sparse canonical dict + sorted env keys."""
    sparse: dict[str, Any] = {}
    env_keys: list[str] = []

    if payload.resources is not None:
        res_dict: dict[str, Any] = {}
        if payload.resources.memory_mb is not None:
            res_dict["memory_mb"] = _validate_strict_int_range(
                payload.resources.memory_mb,
                field_name="resources.memory_mb",
                minimum=MIN_MEMORY_MB,
                maximum=settings.max_memory_mb,
            )
        if payload.resources.cpus is not None:
            res_dict["cpus"] = _validate_strict_float_range(
                payload.resources.cpus,
                field_name="resources.cpus",
                minimum=MIN_CPUS,
                maximum=settings.max_cpus,
            )
        if res_dict:
            sparse["resources"] = res_dict

    if payload.env is not None:
        if not isinstance(payload.env, dict):
            raise HubAPIError(
                ErrorCode.MANIFEST_VALIDATION_FAILED,
                "env must be a JSON object mapping variable names to scalar values.",
            )
        if len(payload.env) > MAX_ENV_KEYS:
            raise HubAPIError(
                ErrorCode.MANIFEST_VALIDATION_FAILED,
                f"env may contain at most {MAX_ENV_KEYS} keys.",
            )

        required_secret_names = (
            {item.name for item in manifest.env.required_secrets}
            if manifest.env is not None
            else set()
        )
        normalized_env: dict[str, str | int | float | bool] = {}
        for raw_key, raw_val in payload.env.items():
            if not isinstance(raw_key, str) or not _ENV_KEY_RE.fullmatch(raw_key):
                raise HubAPIError(
                    ErrorCode.MANIFEST_VALIDATION_FAILED,
                    "env keys must match '^[A-Z_][A-Z0-9_]*$'.",
                )
            if raw_key in _RESERVED_ENV_KEYS or any(
                raw_key.startswith(prefix) for prefix in _RESERVED_ENV_PREFIXES
            ):
                raise HubAPIError(
                    ErrorCode.COMPOSE_SECURITY_VIOLATION,
                    f"env key '{raw_key}' is reserved by Hub security policy.",
                )
            if raw_key in required_secret_names:
                raise HubAPIError(
                    ErrorCode.MANIFEST_VALIDATION_FAILED,
                    f"env key '{raw_key}' collides with a declared required_secrets entry.",
                )

            if isinstance(raw_val, str):
                if "\x00" in raw_val or "\r" in raw_val or "\n" in raw_val:
                    raise HubAPIError(
                        ErrorCode.MANIFEST_VALIDATION_FAILED,
                        f"env value for '{raw_key}' must not contain newlines or NUL bytes.",
                    )
                if len(raw_val.encode("utf-8")) > MAX_ENV_VALUE_BYTES:
                    raise HubAPIError(
                        ErrorCode.MANIFEST_VALIDATION_FAILED,
                        f"env value for '{raw_key}' exceeds maximum length of {MAX_ENV_VALUE_BYTES} bytes.",
                    )
                val: str | int | float | bool = raw_val
            elif isinstance(raw_val, (bool, int)):
                val = raw_val
            elif isinstance(raw_val, float):
                if not math.isfinite(raw_val):
                    raise HubAPIError(
                        ErrorCode.MANIFEST_VALIDATION_FAILED,
                        f"env value for '{raw_key}' must be a finite number.",
                    )
                val = raw_val
            else:
                raise HubAPIError(
                    ErrorCode.MANIFEST_VALIDATION_FAILED,
                    f"env value for '{raw_key}' must be a non-null scalar string, number, or boolean.",
                )

            secret_issue = detect_literal_secret_issue(
                raw_key,
                val,
                allow_compose_var_ref=False,
            )
            if secret_issue is not None:
                raise HubAPIError(
                    ErrorCode.COMPOSE_SECURITY_VIOLATION,
                    f"env key '{raw_key}' violates Hub literal-secret policy.",
                )
            normalized_env[raw_key] = val

        if normalized_env:
            sparse["env"] = dict(sorted(normalized_env.items()))
            env_keys = sorted(normalized_env.keys())

    if payload.logging is not None:
        log_dict: dict[str, Any] = {}
        if payload.logging.max_size is not None:
            norm_size, _ = _parse_log_size_bytes(payload.logging.max_size)
            log_dict["max_size"] = norm_size
        if payload.logging.max_file is not None:
            log_dict["max_file"] = _validate_strict_int_range(
                payload.logging.max_file,
                field_name="logging.max_file",
                minimum=MIN_LOG_FILE,
                maximum=MAX_LOG_FILE,
            )
        if log_dict:
            sparse["logging"] = log_dict

    if payload.healthcheck is not None:
        hc_dict: dict[str, Any] = {}
        if payload.healthcheck.wait_timeout_s is not None:
            hc_dict["wait_timeout_s"] = _validate_strict_int_range(
                payload.healthcheck.wait_timeout_s,
                field_name="healthcheck.wait_timeout_s",
                minimum=MIN_HEALTH_WAIT_TIMEOUT_S,
                maximum=settings.deploy_health_timeout_max_s,
            )
        if payload.healthcheck.poll_interval_s is not None:
            hc_dict["poll_interval_s"] = _validate_strict_int_range(
                payload.healthcheck.poll_interval_s,
                field_name="healthcheck.poll_interval_s",
                minimum=MIN_HEALTH_POLL_INTERVAL_S,
                maximum=MAX_HEALTH_POLL_INTERVAL_S,
            )
        if hc_dict:
            sparse["healthcheck"] = hc_dict

    if not sparse:
        raise HubAPIError(
            ErrorCode.MANIFEST_VALIDATION_FAILED,
            "Overrides payload must specify at least one override field.",
        )

    return sparse, env_keys


def _get_active_override_row(db: OrmSession, app_row_id: str) -> AppConfigOverride | None:
    return db.scalars(
        select(AppConfigOverride).where(
            AppConfigOverride.app_row_id == app_row_id,
            AppConfigOverride.superseded_at.is_(None),
        )
    ).first()


def _compute_pending_redeploy(
    db: OrmSession,
    *,
    app_row: App,
    active_override: AppConfigOverride | None,
) -> bool:
    """Return True when the active override version/SHA differs from the last succeeded deploy."""
    prior_dep: Deployment | None = None
    if app_row.active_deployment_id:
        candidate = db.get(Deployment, app_row.active_deployment_id)
        if (
            candidate is not None
            and candidate.app_row_id == app_row.id
            and candidate.status == DeploymentStatus.SUCCEEDED.value
        ):
            prior_dep = candidate
    if prior_dep is None:
        prior_dep = db.scalars(
            select(Deployment)
            .where(
                Deployment.app_row_id == app_row.id,
                Deployment.status == DeploymentStatus.SUCCEEDED.value,
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        ).first()

    if prior_dep is None:
        return False

    try:
        snapshot = json.loads(prior_dep.effective_config_json)
    except Exception:
        snapshot = {}
    if not isinstance(snapshot, dict):
        snapshot = {}

    dep_ver = snapshot.get("config_override_version")
    dep_sha = snapshot.get("config_override_sha256")
    cur_ver = active_override.version if active_override is not None else None
    cur_sha = active_override.overrides_sha256 if active_override is not None else None
    return dep_ver != cur_ver or dep_sha != cur_sha


def resolve_effective_bundle(
    db: OrmSession,
    *,
    app_row: App,
    settings: Settings,
) -> EffectiveBundle:
    """Resolve 3-tier effective config, healthcheck settings, clamping, and diff rows."""
    manifest = _parse_app_manifest(app_row)
    active_override = _get_active_override_row(db, app_row.id)
    override_dict = _parse_override_dict(active_override)

    res_override = override_dict.get("resources") if isinstance(override_dict.get("resources"), dict) else {}
    env_override = override_dict.get("env") if isinstance(override_dict.get("env"), dict) else {}
    log_override = override_dict.get("logging") if isinstance(override_dict.get("logging"), dict) else {}
    hc_override = override_dict.get("healthcheck") if isinstance(override_dict.get("healthcheck"), dict) else {}

    clamped: list[str] = []
    diff_rows: list[EffectiveDiffRow] = []

    # --- resources.memory_mb ---
    manifest_mem = (
        float(manifest.runtime.resources.memory_mb)
        if manifest.runtime.resources is not None and manifest.runtime.resources.memory_mb is not None
        else None
    )
    ovr_mem = res_override.get("memory_mb")
    raw_mem = float(ovr_mem) if ovr_mem is not None else (manifest_mem if manifest_mem is not None else DEFAULT_MEMORY_MB)
    eff_mem = min(raw_mem, float(settings.max_memory_mb))
    mem_clamped = raw_mem > float(settings.max_memory_mb)
    if mem_clamped:
        clamped.append("resources.memory_mb")
    diff_rows.append(
        EffectiveDiffRow(
            field="resources.memory_mb",
            manifest_value=manifest_mem,
            override_value=ovr_mem,
            effective_value=eff_mem,
            source="override" if ovr_mem is not None else ("manifest" if manifest_mem is not None else "default"),
            clamped=mem_clamped,
        )
    )

    # --- resources.cpus ---
    manifest_cpus = (
        float(manifest.runtime.resources.cpus)
        if manifest.runtime.resources is not None and manifest.runtime.resources.cpus is not None
        else None
    )
    ovr_cpus = res_override.get("cpus")
    raw_cpus = float(ovr_cpus) if ovr_cpus is not None else (manifest_cpus if manifest_cpus is not None else DEFAULT_CPUS)
    eff_cpus = min(raw_cpus, float(settings.max_cpus))
    cpus_clamped = raw_cpus > float(settings.max_cpus)
    if cpus_clamped:
        clamped.append("resources.cpus")
    diff_rows.append(
        EffectiveDiffRow(
            field="resources.cpus",
            manifest_value=manifest_cpus,
            override_value=ovr_cpus,
            effective_value=eff_cpus,
            source="override" if ovr_cpus is not None else ("manifest" if manifest_cpus is not None else "default"),
            clamped=cpus_clamped,
        )
    )

    # --- logging.max_size ---
    ovr_log_size = log_override.get("max_size")
    eff_log_size = str(ovr_log_size) if isinstance(ovr_log_size, str) and ovr_log_size else DEFAULT_LOG_MAX_SIZE
    log_size_clamped = False
    if ovr_log_size is not None:
        match = _LOG_SIZE_RE.fullmatch(eff_log_size)
        if match is not None:
            amount = int(match.group(1))
            unit = match.group(2).lower()
            if amount * (1024 if unit == "k" else 1024 * 1024) > MAX_LOG_SIZE_BYTES:
                eff_log_size = f"{MAX_LOG_SIZE_BYTES // (1024 * 1024)}m"
                log_size_clamped = True
                clamped.append("logging.max_size")
    diff_rows.append(
        EffectiveDiffRow(
            field="logging.max_size",
            manifest_value=None,
            override_value=ovr_log_size,
            effective_value=eff_log_size,
            source="override" if ovr_log_size is not None else "default",
            clamped=log_size_clamped,
        )
    )

    # --- logging.max_file ---
    ovr_log_file = log_override.get("max_file")
    if isinstance(ovr_log_file, int) and not isinstance(ovr_log_file, bool):
        raw_log_file = ovr_log_file
        eff_log_file_int = min(max(raw_log_file, MIN_LOG_FILE), MAX_LOG_FILE)
        log_file_clamped = eff_log_file_int != raw_log_file
    else:
        eff_log_file_int = int(DEFAULT_LOG_MAX_FILE)
        log_file_clamped = False
    if log_file_clamped:
        clamped.append("logging.max_file")
    diff_rows.append(
        EffectiveDiffRow(
            field="logging.max_file",
            manifest_value=None,
            override_value=ovr_log_file,
            effective_value=eff_log_file_int,
            source="override" if ovr_log_file is not None else "default",
            clamped=log_file_clamped,
        )
    )

    # --- healthcheck.wait_timeout_s ---
    ovr_wait = hc_override.get("wait_timeout_s")
    if isinstance(ovr_wait, int) and not isinstance(ovr_wait, bool):
        raw_wait = max(ovr_wait, MIN_HEALTH_WAIT_TIMEOUT_S)
        eff_wait = min(raw_wait, settings.deploy_health_timeout_max_s)
        wait_clamped = ovr_wait > settings.deploy_health_timeout_max_s
    else:
        eff_wait = settings.deploy_health_timeout_max_s
        wait_clamped = False
    if wait_clamped:
        clamped.append("healthcheck.wait_timeout_s")
    diff_rows.append(
        EffectiveDiffRow(
            field="healthcheck.wait_timeout_s",
            manifest_value=None,
            override_value=ovr_wait,
            effective_value=eff_wait,
            source="override" if ovr_wait is not None else "default",
            clamped=wait_clamped,
        )
    )

    # --- healthcheck.poll_interval_s ---
    ovr_poll = hc_override.get("poll_interval_s")
    if isinstance(ovr_poll, int) and not isinstance(ovr_poll, bool):
        eff_poll = min(max(ovr_poll, MIN_HEALTH_POLL_INTERVAL_S), MAX_HEALTH_POLL_INTERVAL_S)
        poll_clamped = eff_poll != ovr_poll
    else:
        eff_poll = DEFAULT_HEALTH_POLL_INTERVAL_S
        poll_clamped = False
    if poll_clamped:
        clamped.append("healthcheck.poll_interval_s")
    diff_rows.append(
        EffectiveDiffRow(
            field="healthcheck.poll_interval_s",
            manifest_value=None,
            override_value=ovr_poll,
            effective_value=eff_poll,
            source="override" if ovr_poll is not None else "default",
            clamped=poll_clamped,
        )
    )

    # --- env merge (Tier-2 overrides over Tier-3 manifest.env.defaults) ---
    manifest_env = dict(manifest.env.defaults) if manifest.env is not None else {}
    effective_env: dict[str, str | int | float | bool] = dict(manifest_env)
    for key in sorted(set(manifest_env.keys()) | set(env_override.keys())):
        has_ovr = key in env_override
        m_val = manifest_env.get(key)
        o_val = env_override.get(key) if has_ovr else None
        e_val = o_val if has_ovr else m_val
        if has_ovr:
            effective_env[key] = o_val  # type: ignore[assignment]
        diff_rows.append(
            EffectiveDiffRow(
                field=f"env.{key}",
                manifest_value=m_val,
                override_value=o_val,
                effective_value=e_val,
                source="override" if has_ovr else "manifest",
                clamped=False,
            )
        )

    # --- Tier 2: routes table is authoritative over legacy apps.routing_enabled ---
    route_row = db.scalars(select(Route).where(Route.app_row_id == app_row.id)).first()
    if route_row is not None:
        routing_enabled = bool(route_row.enabled)
        subdomain: str | None = route_row.subdomain
    else:
        routing_enabled = False
        subdomain = app_row.subdomain

    # --- Tier 2: active port approvals validated against declared manifest ports ---
    declared_by_name = {p.name: p for p in manifest.runtime.ports}
    active_approvals = list(
        db.scalars(
            select(AppPortApproval).where(
                AppPortApproval.app_row_id == app_row.id,
                AppPortApproval.revoked_at.is_(None),
            )
        ).all()
    )
    forbidden = _forbidden_host_ports(settings)
    approved_ports: list[EffectivePortBinding] = []
    for appr in active_approvals:
        decl = declared_by_name.get(appr.port_name)
        if decl is None:
            continue
        if (
            decl.service != appr.service
            or decl.container_port != appr.container_port
            or decl.protocol != appr.protocol
        ):
            continue
        if appr.host_port in forbidden:
            continue
        approved_ports.append(
            EffectivePortBinding(
                port_name=appr.port_name,
                service=appr.service,
                container_port=appr.container_port,
                host_port=appr.host_port,
                protocol=appr.protocol,  # type: ignore[arg-type]
                host_bind_ip=appr.host_bind_ip,
                bind_scope=appr.bind_scope,  # type: ignore[arg-type]
            )
        )

    eff_cfg = EffectiveConfig(
        memory_mb=eff_mem,
        cpus=eff_cpus,
        routing_enabled=routing_enabled,
        subdomain=subdomain,
        internal_port=manifest.runtime.internal_port,
        entrypoint_service=manifest.runtime.entrypoint_service,
        env_defaults=effective_env,
        approved_ports=approved_ports,
        log_max_size=eff_log_size,
        log_max_file=str(eff_log_file_int),
    )

    tier1_limits = Tier1LimitsView(
        max_memory_mb=settings.max_memory_mb,
        max_cpus=settings.max_cpus,
        deploy_health_timeout_max_s=settings.deploy_health_timeout_max_s,
        log_max_size_bytes=MAX_LOG_SIZE_BYTES,
        log_max_file_max=MAX_LOG_FILE,
    )

    return EffectiveBundle(
        effective_config=eff_cfg,
        health_wait_timeout_s=eff_wait,
        health_poll_interval_s=eff_poll,
        override_version=active_override.version if active_override is not None else None,
        override_sha256=active_override.overrides_sha256 if active_override is not None else None,
        clamped_fields=tuple(sorted(set(clamped))),
        tier1_limits=tier1_limits,
        diff_rows=diff_rows,
        active_override=active_override,
    )


def _build_view_response(
    db: OrmSession,
    *,
    app_row: App,
    settings: Settings,
) -> AppOverridesViewResponse:
    bundle = resolve_effective_bundle(db, app_row=app_row, settings=settings)
    pending_redeploy = _compute_pending_redeploy(
        db,
        app_row=app_row,
        active_override=bundle.active_override,
    )
    effective_view = bundle.effective_config.model_dump(mode="json")
    effective_view["healthcheck"] = {
        "wait_timeout_s": bundle.health_wait_timeout_s,
        "poll_interval_s": bundle.health_poll_interval_s,
    }
    return AppOverridesViewResponse(
        app_id=app_row.app_id,
        active_version=bundle.override_version,
        active_override=(
            AppOverrideVersionResponse.from_model(bundle.active_override)
            if bundle.active_override is not None
            else None
        ),
        pending_redeploy=pending_redeploy,
        clamped_fields=list(bundle.clamped_fields),
        tier1_limits=bundle.tier1_limits,
        effective=effective_view,
        diff=bundle.diff_rows,
    )


def get_app_overrides(
    db: OrmSession,
    *,
    app_id: str,
    settings: Settings,
) -> AppOverridesViewResponse:
    """Return active overrides, Tier-1 ceilings, effective config, and field diff."""
    app_row = _get_live_app(db, app_id)
    return _build_view_response(db, app_row=app_row, settings=settings)


def put_app_overrides(
    db: OrmSession,
    *,
    app_id: str,
    payload: OverridePutRequest,
    settings: Settings,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> AppOverridesViewResponse:
    """Validate and append a new immutable Tier-2 override version atomically."""
    app_row = _get_live_app(db, app_id)
    manifest = _parse_app_manifest(app_row)
    sparse_overrides, env_keys = _validate_and_normalize_overrides(
        payload.overrides,
        manifest=manifest,
        settings=settings,
    )

    active_row = _get_active_override_row(db, app_row.id)
    current_version = active_row.version if active_row is not None else 0
    if payload.expected_version is not None and payload.expected_version != current_version:
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            f"Override version conflict: expected {payload.expected_version}, current is {current_version}.",
        )

    max_version = db.scalar(
        select(func.max(AppConfigOverride.version)).where(
            AppConfigOverride.app_row_id == app_row.id
        )
    )
    next_version = int(max_version or 0) + 1

    old_flat = _flatten_dotted(_parse_override_dict(active_row))
    new_flat = _flatten_dotted(sparse_overrides)
    changed_fields = sorted(
        key for key in (old_flat.keys() | new_flat.keys()) if old_flat.get(key) != new_flat.get(key)
    )

    overrides_json = _canonical_json(sparse_overrides)
    overrides_sha256 = _sha256_text(overrides_json)
    changed_fields_json = _canonical_json(changed_fields)
    now = _utcnow()

    try:
        if active_row is not None:
            active_row.superseded_at = now
            db.flush()

        new_row = AppConfigOverride(
            id=str(uuid.uuid4()),
            app_row_id=app_row.id,
            app_id=app_row.app_id,
            version=next_version,
            overrides_json=overrides_json,
            overrides_sha256=overrides_sha256,
            changed_fields_json=changed_fields_json,
            reason=payload.reason,
            created_by_user_id=actor_user.id,
            created_at=now,
            superseded_at=None,
        )
        db.add(new_row)
        db.flush()

        pending_redeploy = _compute_pending_redeploy(
            db,
            app_row=app_row,
            active_override=new_row,
        )
        record_event(
            db,
            actor_type=AuditActorType.ADMIN,
            actor_id=actor_user.id,
            action="app.override.updated",
            target_type="app",
            target_id=app_row.app_id,
            outcome=AuditOutcome.SUCCESS,
            request_id=request_id,
            source_ip=source_ip,
            details={
                "version": new_row.version,
                "overrides_sha256": new_row.overrides_sha256,
                "changed_fields": changed_fields,
                "reason": payload.reason,
                "pending_redeploy": pending_redeploy,
                "env_keys": env_keys,
            },
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HubAPIError(
            ErrorCode.STATE_OR_LOCK_CONFLICT,
            "Concurrent override update detected; retry with the latest version.",
        ) from exc

    return _build_view_response(db, app_row=app_row, settings=settings)


def reset_app_overrides(
    db: OrmSession,
    *,
    app_id: str,
    reason: str | None,
    actor_user: User,
    request_id: str | None,
    source_ip: str | None,
) -> None:
    """Idempotently supersede any active override row and emit audit event only if changed."""
    app_row = _get_live_app(db, app_id)
    if reason is not None:
        if "\x00" in reason or not reason.strip() or len(reason.strip()) > 500:
            raise HubAPIError(
                ErrorCode.INVALID_REQUEST,
                "reason must be a non-empty string up to 500 characters.",
            )
        clean_reason = reason.strip()
    else:
        clean_reason = "Operator reset overrides to manifest defaults."

    active_row = _get_active_override_row(db, app_row.id)
    if active_row is None:
        return

    now = _utcnow()
    active_row.superseded_at = now
    db.flush()

    pending_redeploy = _compute_pending_redeploy(
        db,
        app_row=app_row,
        active_override=None,
    )
    record_event(
        db,
        actor_type=AuditActorType.ADMIN,
        actor_id=actor_user.id,
        action="app.override.reset",
        target_type="app",
        target_id=app_row.app_id,
        outcome=AuditOutcome.SUCCESS,
        request_id=request_id,
        source_ip=source_ip,
        details={
            "superseded_version": active_row.version,
            "reason": clean_reason,
            "pending_redeploy": pending_redeploy,
        },
    )
    db.commit()


def list_override_history(
    db: OrmSession,
    *,
    app_id: str,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
) -> tuple[list[AppConfigOverride], str | None, bool]:
    """List append-only override versions ordered by ``(created_at ASC, id ASC)``."""
    app_row = _get_live_app(db, app_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_PAGE_LIMIT:
        raise HubAPIError(ErrorCode.INVALID_REQUEST, "Invalid limit parameter.")

    stmt = select(AppConfigOverride).where(AppConfigOverride.app_row_id == app_row.id)
    if cursor is not None:
        decoded = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                AppConfigOverride.created_at > decoded.created_at,
                (AppConfigOverride.created_at == decoded.created_at)
                & (AppConfigOverride.id > decoded.id),
            )
        )
    rows = list(
        db.scalars(
            stmt.order_by(AppConfigOverride.created_at.asc(), AppConfigOverride.id.asc()).limit(
                limit + 1
            )
        ).all()
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = (
        encode_cursor(items[-1].created_at, items[-1].id)
        if has_more and items
        else None
    )
    return items, next_cursor, has_more
