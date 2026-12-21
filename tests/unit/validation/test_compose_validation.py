"""Unit tests for static Docker Compose security inspection."""

from __future__ import annotations

from pathlib import Path

import pytest

from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.service import validate_registration_package

BASE_MANIFEST = """
schema_version: "1.0"
app:
  id: fieldsense
  name: FieldSense
  source:
    type: git
    repository_url: https://github.com/example/fieldsense.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: api
  internal_port: 8000
  ports:
    - name: mqtt-ingest
      service: broker
      container_port: 1883
      protocol: tcp
      host_expose_requested: true
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 20
"""

VALID_COMPOSE = """
name: fieldsense
services:
  api:
    image: ghcr.io/example/fieldsense:1.0
    privileged: false
    expose:
      - "8000"
    volumes:
      - ./data:/app/data:rw
      - app_cache:/app/cache
    environment:
      LOG_LEVEL: info
      DATABASE_PASSWORD: ${DATABASE_PASSWORD}
    networks:
      - internal
  broker:
    image: eclipse-mosquitto:2
    ports:
      - "127.0.0.1:1883:1883/tcp"
    environment:
      - MQTT_USER=fieldsense
      - MQTT_PASSWORD=${MQTT_PASSWORD}
    networks:
      - internal
volumes:
  app_cache: {}
networks:
  internal: {}
"""


def _make_project(tmp_path: Path) -> tuple[Path, Path]:
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    app_dir = projects_root / "fieldsense"
    app_dir.mkdir()
    (app_dir / "data").mkdir()
    return projects_root, app_dir


def test_valid_compose_with_bind_mount_named_volume_and_declared_port(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    result = validate_registration_package(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=VALID_COMPOSE,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    assert result.manifest.app.id == "fieldsense"
    assert result.compose_summary.service_names == ("api", "broker")
    assert result.compose_summary.declared_volumes == ("app_cache",)
    assert result.compose_summary.verified_bind_sources == ((app_dir / "data").resolve(),)


def test_missing_or_empty_services_and_missing_entrypoint(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    for bad_compose in (
        "networks:\n  internal: {}\n",
        "services: {}\n",
        "services:\n  worker:\n    image: alpine\n",
        "services:\n  api: not_a_mapping\n",
    ):
        with pytest.raises(RegistrationValidationError) as exc_info:
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=bad_compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )
        assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_compose_duplicate_keys_rejected(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    dup_compose = "services:\n  api:\n    image: app\n    image: app2\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=dup_compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "forbidden_snippet",
    [
        "privileged: true",
        "network_mode: host",
        "network_mode: bridge",
        "network_mode: none",
        "network_mode: service:broker",
        "pid: host",
        "ipc: host",
        "cap_add:\n      - NET_BIND_SERVICE",
        "security_opt:\n      - seccomp:unconfined",
        "security_opt:\n      - apparmor=unconfined",
        "security_opt:\n      - label:disable",
        "devices:\n      - /dev/ttyUSB0:/dev/ttyUSB0",
    ],
)
def test_prohibited_service_privileges_and_namespaces(
    tmp_path: Path, forbidden_snippet: str
) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    compose = f"""
services:
  api:
    image: app:1
  broker:
    image: broker:1
    {forbidden_snippet}
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "bad_volume",
    [
        "/var/run/docker.sock:/var/run/docker.sock",
        "/run/docker.sock:/var/run/docker.sock",
        "./run/hub.sock:/app/hub.sock",
        "/etc/passwd:/etc/passwd:ro",
        "/tmp/hostdir:/app/data",
        "../outside:/app/data",
        "./sub/../../outside:/app/data",
        "undeclared_vol:/app/cache",
        "/anonymous/container/path",
        "./malformed_no_target",
        "./data:/app/data:rw:extra",
        {"type": "volume", "target": "/app/cache"},
        {"type": "tmpfs", "target": "/tmp"},
        {"type": "bind", "source": "/etc", "target": "/host_etc"},
        {"type": "bind", "source": "../outside", "target": "/app/out"},
    ],
)
def test_prohibited_compose_volumes(tmp_path: Path, bad_volume: object) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    import yaml

    vol_block = yaml.safe_dump({"volumes": [bad_volume]}, sort_keys=False).strip()
    indented = "\n    ".join(vol_block.splitlines())
    compose = f"""
services:
  api:
    image: app:1
    {indented}
  broker:
    image: broker:1
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_symlink_escape_in_bind_mount_and_project_dir_rejected(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    escape_link = app_dir / "escape"
    escape_link.symlink_to(outside)

    compose = """
services:
  api:
    image: app:1
    volumes:
      - ./escape:/app/escape
  broker:
    image: broker:1
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION

    # Project directory itself being a symlink escaping projects_root is rejected.
    escaping_project = projects_root / "symlinked_app"
    escaping_project.symlink_to(outside)
    with pytest.raises(RegistrationValidationError) as root_exc:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml="services:\n  api:\n    image: a\n  broker:\n    image: b\n",
            project_dir=escaping_project,
            projects_root=projects_root,
        )
    assert root_exc.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_long_form_in_project_bind_mount_and_missing_project_dir(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    compose = """
services:
  api:
    image: app:1
    volumes:
      - type: bind
        source: ./data
        target: /app/data
  broker:
    image: broker:1
"""
    result = validate_registration_package(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=compose,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    assert result.compose_summary.verified_bind_sources == ((app_dir / "data").resolve(),)

    missing_dir = projects_root / "missing"
    with pytest.raises(RegistrationValidationError):
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=missing_dir,
            projects_root=projects_root,
        )


@pytest.mark.parametrize(
    "bad_port_entry",
    [
        "80:8000",
        "443:8443",
        "127.0.0.1:80:1883",
        "8080",
        8080,
        ":1883",
        "8000-8010:8000-8010",
        "1999:1999",
        "1883:1883/udp",
        {"target": 1883, "published": 80, "protocol": "tcp"},
        {"target": 1883},
        {"target": 1883, "published": "8000-8002"},
        {"target": 9999, "published": 9999, "protocol": "tcp"},
    ],
)
def test_compose_port_inspection_rejects_prohibited_or_undeclared_ports(
    tmp_path: Path, bad_port_entry: object
) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    import yaml

    ports_block = yaml.safe_dump({"ports": [bad_port_entry]}, sort_keys=False).strip()
    indented = "\n    ".join(ports_block.splitlines())
    compose = f"""
services:
  api:
    image: app:1
  broker:
    image: broker:1
    {indented}
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_long_form_declared_port_and_internal_expose_pass(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    compose = """
services:
  api:
    image: app:1
    expose:
      - 8000
      - "9090/tcp"
  broker:
    image: broker:1
    ports:
      - target: 1883
        published: 1883
        protocol: tcp
        host_ip: 127.0.0.1
"""
    result = validate_registration_package(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=compose,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    assert result.compose_summary.service_names == ("api", "broker")


@pytest.mark.parametrize(
    "env_block",
    [
        "environment:\n      DB_PASSWORD: raw-password-1234",
        "environment:\n      - API_TOKEN=secret-token-xyz",
        "environment:\n      - APP_KEY=ghp_1234567890abcdef",
        "environment: invalid_string_form",
        "environment:\n      - 12345",
    ],
)
def test_compose_environment_secret_and_structure_validation(
    tmp_path: Path, env_block: str
) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    compose = f"""
services:
  api:
    image: app:1
    {env_block}
  broker:
    image: broker:1
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION
    joined = exc_info.value.detail + " ".join(e.issue for e in exc_info.value.errors)
    assert "raw-password-1234" not in joined
    assert "secret-token-xyz" not in joined
    assert "ghp_1234567890abcdef" not in joined


def test_trusted_project_dir_boundary_errors_and_windows_bind_paths(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    for bad_dir in ("", "   ", "app\x00dir", 123):
        with pytest.raises(RegistrationValidationError):
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml="services:\n  api:\n    image: a\n  broker:\n    image: b\n",
                project_dir=bad_dir,  # type: ignore[arg-type]
                projects_root=projects_root,
            )

    missing_root = tmp_path / "missing_projects_root"
    with pytest.raises(RegistrationValidationError):
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml="services:\n  api:\n    image: a\n  broker:\n    image: b\n",
            project_dir=app_dir,
            projects_root=missing_root,
        )

    with pytest.raises(RegistrationValidationError):
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml="services:\n  api:\n    image: a\n    volumes:\n      - C:\\data:/app/data\n  broker:\n    image: b\n",
            project_dir=app_dir,
            projects_root=projects_root,
        )


def test_compose_top_level_volume_driver_opts_external_and_long_syntax_options_rejected(
    tmp_path: Path,
) -> None:
    projects_root, app_dir = _make_project(tmp_path)

    bad_top_volumes = (
        "volumes:\n  host_etc:\n    driver: local\n    driver_opts:\n      type: none\n      o: bind\n      device: /etc\n",
        "volumes:\n  ext_vol:\n    external: true\n",
        "volumes:\n  renamed_vol:\n    name: shared_host_vol\n",
    )
    for vol_section in bad_top_volumes:
        compose = (
            "services:\n"
            "  api:\n"
            "    image: a\n"
            "    volumes:\n"
            f"      - {vol_section.splitlines()[1].strip().rstrip(':')}:/mnt\n"
            "  broker:\n"
            "    image: b\n"
            f"{vol_section}"
        )
        with pytest.raises(RegistrationValidationError) as exc_info:
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )
        assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION

    # Unsupported long-syntax volume options (e.g. bind propagation) must be rejected.
    propagation_compose = """
services:
  api:
    image: a
    volumes:
      - type: bind
        source: ./data
        target: /app/data
        bind:
          propagation: rshared
  broker:
    image: b
"""
    with pytest.raises(RegistrationValidationError) as prop_exc:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=propagation_compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert prop_exc.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION

    # read_only boolean in long syntax is permitted; non-boolean read_only is rejected.
    ok_ro_compose = """
services:
  api:
    image: a
    volumes:
      - type: bind
        source: ./data
        target: /app/data
        read_only: true
  broker:
    image: b
"""
    res = validate_registration_package(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=ok_ro_compose,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    assert res.compose_summary.verified_bind_sources == ((app_dir / "data").resolve(),)


def test_compose_include_extends_and_volumes_from_rejected(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    for bad_compose in (
        "include:\n  - ../other.yaml\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
        "services:\n  api:\n    image: a\n    extends:\n      file: ../other.yaml\n      service: root\n  broker:\n    image: b\n",
        "services:\n  api:\n    image: a\n    volumes_from:\n      - other_container\n  broker:\n    image: b\n",
    ):
        with pytest.raises(RegistrationValidationError) as exc_info:
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=bad_compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )
        assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_compose_ipv6_ports_unicode_digits_and_env_edge_cases(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)

    ipv6_ok = """
services:
  api:
    image: a
    environment:
      EMPTY_VAL: ""
      UNSET_VAL: null
      FLAG_VAL: true
      NUM_VAL: 42
      PASS_REF: ${DB_PASSWORD:?missing}
  broker:
    image: b
    ports:
      - "[::1]:1883:1883/tcp"
"""
    res = validate_registration_package(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=ipv6_ok,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    assert res.compose_summary.service_names == ("api", "broker")

    for bad_port in ('"[127.0.0.1]:1883:1883"', '"::1:1883:1883"', '"٨٠:1883"'):
        compose = f"services:\n  api:\n    image: a\n  broker:\n    image: b\n    ports:\n      - {bad_port}\n"
        with pytest.raises(RegistrationValidationError):
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )

    for bad_env in (
        "DATABASE_PASSWORD: 12345",
        "API_TOKEN: true",
        "DATABASE_PASSWORD: ${DATABASE_PASSWORD:-fallback_secret_99}",
        "BAD_FLOAT: .nan",
    ):
        compose = f"services:\n  api:\n    image: a\n    environment:\n      {bad_env}\n  broker:\n    image: b\n"
        with pytest.raises(RegistrationValidationError) as env_exc:
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )
        assert "fallback_secret_99" not in env_exc.value.detail
        assert all("fallback_secret_99" not in e.issue for e in env_exc.value.errors)


def test_validate_registration_against_projects_root_existing_and_missing_dirs(
    tmp_path: Path,
) -> None:
    from hub.validation.service import validate_registration_against_projects_root

    projects_root = tmp_path / "projects"
    projects_root.mkdir()

    # 1. Missing candidate dir (<projects_root>/fieldsense): named volume and volume-less pass.
    named_vol_compose = """
services:
  api:
    image: app:1
    volumes:
      - app_data:/data
  broker:
    image: broker:1
volumes:
  app_data: {}
"""
    res_named = validate_registration_against_projects_root(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml=named_vol_compose,
        projects_root=projects_root,
    )
    assert res_named.canonical_project_dir is None
    assert res_named.compose_summary.verified_bind_sources == ()

    # 2. Missing candidate dir with relative bind mount (short or long) fails with COMPOSE_SECURITY_VIOLATION.
    for bind_compose in (
        "services:\n  api:\n    image: app:1\n    volumes:\n      - ./data:/app/data\n  broker:\n    image: broker:1\n",
        "services:\n  api:\n    image: app:1\n    volumes:\n      - type: bind\n        source: ./data\n        target: /app/data\n  broker:\n    image: broker:1\n",
    ):
        with pytest.raises(RegistrationValidationError) as exc_info:
            validate_registration_against_projects_root(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=bind_compose,
                projects_root=projects_root,
            )
        assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION

    # 3. Existing candidate dir validates relative bind mounts and rejects symlink escapes.
    app_dir = projects_root / "fieldsense"
    app_dir.mkdir()
    (app_dir / "data").mkdir()
    res_existing = validate_registration_against_projects_root(
        manifest_yaml=BASE_MANIFEST,
        compose_yaml="services:\n  api:\n    image: app:1\n    volumes:\n      - ./data:/app/data\n  broker:\n    image: broker:1\n",
        projects_root=projects_root,
    )
    assert res_existing.canonical_project_dir == app_dir.resolve()
    assert res_existing.compose_summary.verified_bind_sources == ((app_dir / "data").resolve(),)

    # 4. Symlinked candidate dir escaping projects_root is rejected.
    outside = tmp_path / "outside"
    outside.mkdir()
    (app_dir / "data").rmdir()
    app_dir.rmdir()
    app_dir.symlink_to(outside)
    with pytest.raises(RegistrationValidationError) as esc_exc:
        validate_registration_against_projects_root(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml="services:\n  api:\n    image: app:1\n  broker:\n    image: broker:1\n",
            projects_root=projects_root,
        )
    assert esc_exc.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "bad_top_level",
    [
        "name: ''\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
        "networks: bad\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
        "networks:\n  net1: bad\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
        "volumes: bad\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
        "volumes:\n  vol1: bad\nservices:\n  api:\n    image: a\n  broker:\n    image: b\n",
    ],
)
def test_compose_invalid_top_level_network_volume_and_name_structures(
    tmp_path: Path, bad_top_level: str
) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=bad_top_level,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


@pytest.mark.parametrize(
    "bad_port_extra",
    [
        "not_an_ip:1883:1883",
        "127.0.0.1:1883:1883/sctp",
        {"target": 1883, "published": 1883, "extra_key": 1},
        {"target": 1883, "published": 1883, "protocol": "icmp"},
        {"target": 1883, "published": 1883, "host_ip": "not-an-ip"},
        {"target": 1883, "published": 1883, "mode": "bad"},
        True,
    ],
)
def test_compose_port_extra_malformed_cases(
    tmp_path: Path, bad_port_extra: object
) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    import yaml

    ports_block = yaml.safe_dump({"ports": [bad_port_extra]}, sort_keys=False).strip()
    indented = "\n    ".join(ports_block.splitlines())
    compose = f"services:\n  api:\n    image: a\n  broker:\n    image: b\n    {indented}\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_registration_package(
            manifest_yaml=BASE_MANIFEST,
            compose_yaml=compose,
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert exc_info.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION


def test_compose_invalid_expose_and_backup_hook_missing_service(tmp_path: Path) -> None:
    projects_root, app_dir = _make_project(tmp_path)
    for bad_expose in ("expose:\n      - 0", 'expose:\n      - "8000/icmp"', "expose:\n      - true"):
        compose = f"services:\n  api:\n    image: a\n    {bad_expose}\n  broker:\n    image: b\n"
        with pytest.raises(RegistrationValidationError):
            validate_registration_package(
                manifest_yaml=BASE_MANIFEST,
                compose_yaml=compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )

    manifest_with_hook = BASE_MANIFEST + (
        "backup:\n"
        "  strategy: hook_plus_volume\n"
        "  pre_backup_hook:\n"
        "    service: missing_db\n"
        '    command: ["pg_dump", "app"]\n'
    )
    with pytest.raises(RegistrationValidationError) as hook_exc:
        validate_registration_package(
            manifest_yaml=manifest_with_hook,
            compose_yaml="services:\n  api:\n    image: a\n  broker:\n    image: b\n",
            project_dir=app_dir,
            projects_root=projects_root,
        )
    assert hook_exc.value.code == ValidationErrorCode.COMPOSE_SECURITY_VIOLATION
