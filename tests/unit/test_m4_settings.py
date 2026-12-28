"""Unit tests for M4 HUB_* settings, 2048 MB default ceiling, and HQ Condition 2 clamping."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest

from hub.config.settings import Settings
from hub.db import create_db_engine, create_session_factory, ensure_wal_mode
from hub.db.models import App, AppActualState, AppDesiredState, AppSourceType, User
from hub.overrides.service import put_app_overrides, resolve_effective_bundle
from hub.schemas.overrides import OverridePutRequest

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "alembic.ini"

APP_MANIFEST = """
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
  resources:
    memory_mb: 256
    cpus: 0.5
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""

APP_COMPOSE = """
services:
  web:
    image: alpine:3.20
"""


def test_m4_settings_defaults() -> None:
    settings = Settings.from_env({})
    assert settings.max_memory_mb == 2048
    assert settings.default_memory_mb == 512
    assert settings.allow_container_swap is False
    assert settings.default_cpus == 1.0
    assert settings.default_pids_limit == 256
    assert settings.max_pids_limit == 1024
    assert settings.host_memory_reserve_mb == 1536
    assert settings.memory_budget_mode == "warn"
    assert settings.restart_loop_threshold == 3
    assert settings.telemetry_cache_ttl_s == 5.0
    assert settings.log_max_concurrent_streams == 4
    assert settings.log_stream_max_duration_s == 1800
    assert settings.log_stream_idle_timeout_s == 300
    assert settings.log_stream_heartbeat_s == 15.0


def test_m4_settings_from_env_parses_all_fields() -> None:
    settings = Settings.from_env(
        {
            "HUB_ENV": "development",
            "HUB_COOKIE_SECURE": "false",
            "HUB_MAX_MEMORY_MB": "3072",
            "HUB_DEFAULT_MEMORY_MB": "768",
            "HUB_ALLOW_CONTAINER_SWAP": "true",
            "HUB_MAX_CPUS": "6.0",
            "HUB_DEFAULT_CPUS": "1.5",
            "HUB_DEFAULT_PIDS_LIMIT": "128",
            "HUB_MAX_PIDS_LIMIT": "2048",
            "HUB_HOST_MEMORY_RESERVE_MB": "2048",
            "HUB_MEMORY_BUDGET_MODE": "enforce",
            "HUB_RESTART_LOOP_THRESHOLD": "5",
            "HUB_TELEMETRY_CACHE_TTL_S": "10.5",
            "HUB_LOG_MAX_CONCURRENT_STREAMS": "8",
            "HUB_LOG_STREAM_MAX_DURATION_S": "3600",
            "HUB_LOG_STREAM_IDLE_TIMEOUT_S": "600",
            "HUB_LOG_STREAM_HEARTBEAT_S": "20.0",
        }
    )
    assert settings.max_memory_mb == 3072
    assert settings.default_memory_mb == 768
    assert settings.allow_container_swap is True
    assert settings.default_cpus == 1.5
    assert settings.default_pids_limit == 128
    assert settings.max_pids_limit == 2048
    assert settings.host_memory_reserve_mb == 2048
    assert settings.memory_budget_mode == "enforce"
    assert settings.restart_loop_threshold == 5
    assert settings.telemetry_cache_ttl_s == 10.5
    assert settings.log_max_concurrent_streams == 8
    assert settings.log_stream_max_duration_s == 3600
    assert settings.log_stream_idle_timeout_s == 600
    assert settings.log_stream_heartbeat_s == 20.0


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"default_memory_mb": True},
        {"default_memory_mb": 63},
        {"default_memory_mb": 131073},
        {"default_memory_mb": "256.5"},
        {"allow_container_swap": "maybe"},
        {"allow_container_swap": 1},
        {"default_cpus": True},
        {"default_cpus": float("nan")},
        {"default_cpus": float("inf")},
        {"default_cpus": 0.05},
        {"default_cpus": 129.0},
        {"default_pids_limit": True},
        {"default_pids_limit": 15},
        {"max_pids_limit": 65537},
        {"host_memory_reserve_mb": True},
        {"host_memory_reserve_mb": 255},
        {"memory_budget_mode": "block"},
        {"memory_budget_mode": "WARN"},
        {"restart_loop_threshold": True},
        {"restart_loop_threshold": 0},
        {"restart_loop_threshold": 101},
        {"telemetry_cache_ttl_s": True},
        {"telemetry_cache_ttl_s": float("nan")},
        {"telemetry_cache_ttl_s": 0.1},
        {"telemetry_cache_ttl_s": 61.0},
        {"log_max_concurrent_streams": True},
        {"log_max_concurrent_streams": 0},
        {"log_max_concurrent_streams": 17},
        {"log_stream_max_duration_s": 9},
        {"log_stream_idle_timeout_s": 9},
        {"log_stream_heartbeat_s": float("inf")},
        {"log_stream_heartbeat_s": 0.5},
        {"log_stream_heartbeat_s": 61.0},
        # Cross-field constraints.
        {"default_memory_mb": 2049, "max_memory_mb": 2048},
        {"default_cpus": 3.0, "max_cpus": 2.0},
        {"default_pids_limit": 512, "max_pids_limit": 256},
    ],
)
def test_m4_settings_rejects_invalid_values(bad_kwargs: dict[str, object]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        Settings(**bad_kwargs)  # type: ignore[arg-type]


def test_hq_condition_2_existing_3072_override_clamps_to_2048_default(tmp_path: Path) -> None:
    db_file = tmp_path / "clamp_m4.db"
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.attributes["database_url"] = f"sqlite:///{db_file}"
    command.upgrade(cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_file}")
    ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(username="admin", password_hash="$argon2id$dummy", role="admin", is_active=True)
            db.add(user)
            db.flush()
            app_row = App(
                app_id="akira",
                name="Akira",
                source_type=AppSourceType.GIT.value,
                source_url="https://github.com/example/akira.git",
                source_ref="main",
                manifest_version="1.0",
                manifest_yaml=APP_MANIFEST,
                compose_yaml=APP_COMPOSE,
                desired_state=AppDesiredState.REGISTERED.value,
                actual_state=AppActualState.REGISTERED.value,
            )
            db.add(app_row)
            db.commit()

            high_settings = Settings(env="development", cookie_secure=False, max_memory_mb=4096)
            put_req = OverridePutRequest(
                overrides={"resources": {"memory_mb": 3072}},
                expected_version=0,
                reason="Set under prior 4096 ceiling",
            )
            put_app_overrides(
                db,
                app_id="akira",
                payload=put_req,
                actor_user=user,
                source_ip="127.0.0.1",
                request_id="req-m4-clamp-1",
                settings=high_settings,
            )

            default_settings = Settings.from_env({"HUB_ENV": "development", "HUB_COOKIE_SECURE": "false"})
            assert default_settings.max_memory_mb == 2048

            bundle = resolve_effective_bundle(db, app_row=app_row, settings=default_settings)
            assert bundle.effective_config.memory_mb == 2048.0
            assert "resources.memory_mb" in bundle.clamped_fields

            mem_row = next(row for row in bundle.diff_rows if row.field == "resources.memory_mb")
            assert mem_row.clamped is True
            assert mem_row.effective_value == 2048.0
    finally:
        engine.dispose()
