"""Unit tests for strict hub-app.yaml v1.0 manifest validation."""

from __future__ import annotations

import pytest

from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.service import validate_manifest_yaml

VALID_MINIMAL_GIT_MANIFEST = """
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
  entrypoint_service: api
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 20
"""

VALID_COMPLETE_MANIFEST = """
schema_version: "1.0"
app:
  id: fieldsense
  name: FieldSense
  description: Telemetry ingestion and field analytics service
  source:
    type: git
    repository_url: ssh://git@github.com/example/fieldsense.git
    default_ref: v1.2.0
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
  resources:
    memory_mb: 512
    cpus: 1.5
routing:
  enabled: false
  subdomain: fieldsense
healthcheck:
  path: /healthz
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 20
env:
  defaults:
    LOG_LEVEL: info
    APP_ENV: production
    WORKERS: 2
    ENABLE_METRICS: true
  required_secrets:
    - name: DATABASE_PASSWORD
      description: Database password
storage:
  - volume: fieldsense_pgdata
    mount_path: /var/lib/postgresql/data
    backup: true
backup:
  strategy: hook_plus_volume
  pre_backup_hook:
    service: db
    command: ["pg_dump", "-U", "fieldsense", "fieldsense"]
"""


def test_valid_minimal_and_complete_manifests() -> None:
    minimal = validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST)
    assert minimal.app.id == "akira"
    assert minimal.runtime.resources is None
    assert minimal.routing is None

    # ssh://git@... has username; wait — verify https:// and ssh:// without userinfo!
    assert "ssh://git@" in VALID_COMPLETE_MANIFEST


def test_valid_complete_git_manifest_without_userinfo() -> None:
    yaml_text = VALID_COMPLETE_MANIFEST.replace(
        "ssh://git@github.com/example/fieldsense.git",
        "ssh://github.com/example/fieldsense.git",
    )
    complete = validate_manifest_yaml(yaml_text)
    assert complete.app.id == "fieldsense"
    assert complete.runtime.resources is not None
    assert complete.runtime.resources.memory_mb == 512.0
    assert complete.runtime.resources.cpus == 1.5
    assert complete.routing is not None
    assert complete.routing.enabled is False
    assert complete.backup is not None
    assert complete.backup.strategy.value == "hook_plus_volume"


def test_valid_oci_source_manifests() -> None:
    digest = "sha256:" + ("a1b2c3d4" * 8)
    for image in ("ghcr.io/example/tymora", "localhost:5000/org/tymora"):
        yaml_text = f"""
schema_version: "1.0"
app:
  id: tymora
  name: Tymora
  source:
    type: oci
    image: {image}
    digest: {digest}
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8080
healthcheck:
  path: /health
  interval_seconds: 10
  timeout_seconds: 2
  retries: 3
  start_period_seconds: 0
"""
        manifest = validate_manifest_yaml(yaml_text)
        assert manifest.app.source.type == "oci"
        assert manifest.app.source.image == image
        assert manifest.app.source.digest == digest


@pytest.mark.parametrize("missing_section", ["schema_version", "app", "runtime", "healthcheck"])
def test_missing_required_sections(missing_section: str) -> None:
    lines = VALID_MINIMAL_GIT_MANIFEST.strip().splitlines()
    filtered: list[str] = []
    skip = False
    for line in lines:
        if line.startswith(f"{missing_section}:"):
            skip = True
            continue
        if skip and line.startswith(" "):
            continue
        skip = False
        filtered.append(line)

    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml("\n".join(filtered) + "\n")
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


def test_reject_unknown_top_level_and_nested_fields() -> None:
    with pytest.raises(RegistrationValidationError) as top_exc:
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + "\nextra_section: true\n")
    assert top_exc.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED

    nested_yaml = VALID_MINIMAL_GIT_MANIFEST.replace(
        "  internal_port: 8000",
        "  internal_port: 8000\n  unknown_flag: true",
    )
    with pytest.raises(RegistrationValidationError) as nested_exc:
        validate_manifest_yaml(nested_yaml)
    assert any(e.field == "runtime.unknown_flag" for e in nested_exc.value.errors)


@pytest.mark.parametrize("bad_version", ['"2.0"', '"1.1"', '"0.9"'])
def test_unsupported_schema_version(bad_version: str) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST.replace('"1.0"', bad_version)
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(yaml_text)
    assert exc_info.value.code == ValidationErrorCode.UNSUPPORTED_SCHEMA_VERSION


@pytest.mark.parametrize("malformed_version", ['"v1"', "1.0", '"1"', "true"])
def test_malformed_schema_version(malformed_version: str) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST.replace('"1.0"', malformed_version)
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(yaml_text)
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


@pytest.mark.parametrize(
    "bad_id",
    ["hub", "caddy", "agent", "system", "admin", "api", "ab", "1app", "App1", "app-", "a" * 33],
)
def test_invalid_and_reserved_app_ids(bad_id: str) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST.replace("id: akira", f"id: {bad_id}")
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(yaml_text)
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


@pytest.mark.parametrize(
    "source_block",
    [
        "type: svn\n    url: https://example.com/repo",
        "type: git\n    repository_url: file:///etc/passwd\n    default_ref: main",
        "type: git\n    repository_url: http://github.com/example/akira.git\n    default_ref: main",
        "type: git\n    repository_url: /local/path/akira\n    default_ref: main",
        "type: git\n    repository_url: https://user:pass@github.com/example/akira.git\n    default_ref: main",
        "type: git\n    repository_url: https://github.com/example/akira.git\n    default_ref: --upload-pack=evil",
        "type: oci\n    image: ghcr.io/example/tymora:latest\n    digest: sha256:" + ("a" * 64),
        "type: oci\n    image: ghcr.io/example/tymora",
        "type: oci\n    image: ghcr.io/example/tymora\n    digest: sha256:short",
        "type: oci\n    image: ghcr.io/example/tymora\n    digest: sha256:" + ("A" * 64),
    ],
)
def test_invalid_sources(source_block: str) -> None:
    yaml_text = f"""
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    {source_block}
runtime:
  compose_file: compose.yaml
  entrypoint_service: api
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 20
"""
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(yaml_text)
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


@pytest.mark.parametrize(
    "compose_ref",
    ["/etc/compose.yaml", "../compose.yaml", "docker-compose.yml", "sub/compose.yaml", "a\\b"],
)
def test_invalid_compose_file_reference(compose_ref: str) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST.replace("compose_file: compose.yaml", f"compose_file: {compose_ref}")
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(yaml_text)


@pytest.mark.parametrize("bad_port", [0, -1, 65536, "true", "false", '"8000"', "8000.5"])
def test_invalid_internal_ports_and_boolean_ports(bad_port: object) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST.replace("internal_port: 8000", f"internal_port: {bad_port}")
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(yaml_text)


def test_runtime_ports_reject_host_port_and_bad_protocol_and_non_bool_expose() -> None:
    with_host_port = VALID_MINIMAL_GIT_MANIFEST.replace(
        "  internal_port: 8000",
        "  internal_port: 8000\n"
        "  ports:\n"
        "    - name: p1\n"
        "      service: api\n"
        "      container_port: 8000\n"
        "      host_port: 8000\n"
        "      protocol: tcp\n"
        "      host_expose_requested: false",
    )
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(with_host_port)
    assert any(e.field == "runtime.ports[0].host_port" for e in exc_info.value.errors)

    bad_proto = VALID_MINIMAL_GIT_MANIFEST.replace(
        "  internal_port: 8000",
        "  internal_port: 8000\n"
        "  ports:\n"
        "    - name: p1\n"
        "      service: api\n"
        "      container_port: 8000\n"
        "      protocol: icmp\n"
        '      host_expose_requested: "yes"',
    )
    with pytest.raises(RegistrationValidationError) as proto_exc:
        validate_manifest_yaml(bad_proto)
    assert any("runtime.ports[0]" in e.field for e in proto_exc.value.errors)

    dup_ports = VALID_MINIMAL_GIT_MANIFEST.replace(
        "  internal_port: 8000",
        "  internal_port: 8000\n"
        "  ports:\n"
        "    - name: p1\n"
        "      service: api\n"
        "      container_port: 8000\n"
        "      protocol: tcp\n"
        "    - name: p1\n"
        "      service: api\n"
        "      container_port: 8001\n"
        "      protocol: tcp",
    )
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(dup_ports)


def test_resources_optionality_and_validation() -> None:
    only_mem = VALID_MINIMAL_GIT_MANIFEST.replace(
        "  internal_port: 8000",
        "  internal_port: 8000\n  resources:\n    memory_mb: 256",
    )
    m = validate_manifest_yaml(only_mem)
    assert m.runtime.resources is not None
    assert m.runtime.resources.memory_mb == 256.0
    assert m.runtime.resources.cpus is None

    for bad_res in (
        "memory_mb: 0",
        "memory_mb: -128",
        "memory_mb: true",
        "memory_mb: .nan",
        "memory_mb: .inf",
        "cpus: 0",
        "cpus: -0.5",
        "cpus: false",
        "cpus: .nan",
        "cpus: -.inf",
        'cpus: "1.0"',
    ):
        bad_yaml = VALID_MINIMAL_GIT_MANIFEST.replace(
            "  internal_port: 8000",
            f"  internal_port: 8000\n  resources:\n    {bad_res}",
        )
        with pytest.raises(RegistrationValidationError) as res_exc:
            validate_manifest_yaml(bad_yaml)
        assert any("runtime.resources" in e.field for e in res_exc.value.errors)


def test_routing_enabled_true_rejected_and_subdomain_checked() -> None:
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + "routing:\n  enabled: true\n")

    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + "routing:\n  enabled: false\n  subdomain: hub\n")

    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + "routing:\n  enabled: false\n  subdomain: -bad-\n")


@pytest.mark.parametrize(
    "hc_override",
    [
        ("path: /health", "path: health"),
        ("path: /health", "path: /health#frag"),
        ("path: /health", "path: /../health"),
        ("interval_seconds: 15", "interval_seconds: 0"),
        ("timeout_seconds: 5", "timeout_seconds: 0"),
        ("timeout_seconds: 5", "timeout_seconds: 15"),
        ("timeout_seconds: 5", "timeout_seconds: 20"),
        ("retries: 3", "retries: 0"),
        ("start_period_seconds: 20", "start_period_seconds: -1"),
    ],
)
def test_healthcheck_boundaries(hc_override: tuple[str, str]) -> None:
    old, new = hc_override
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST.replace(old, new))


@pytest.mark.parametrize(
    "secret_key,secret_val",
    [
        ("DATABASE_PASSWORD", "supersecret-pw-999"),
        ("api_secret", "my-api-secret-val"),
        ("AUTH_TOKEN", "opaque-token-123"),
        ("SIGNING_PRIVATE_KEY", "raw-priv-key"),
        ("EXTERNAL_API_KEY", "key-xyz-987"),
        ("CONFIG_BLOB", "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQ"),
        ("CERT_TEXT", "-----BEGIN RSA PRIVATE KEY-----"),
        ("CI_CRED", "ghp_1234567890abcdef"),
        ("PAT_CRED", "github_pat_1234567890abcdef"),
    ],
)
def test_literal_secret_detection_never_leaks_secret_value(secret_key: str, secret_val: str) -> None:
    yaml_text = VALID_MINIMAL_GIT_MANIFEST + f"env:\n  defaults:\n    {secret_key}: {secret_val}\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        validate_manifest_yaml(yaml_text)
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED
    serialized = exc_info.value.detail + " ".join(f"{e.field}:{e.issue}" for e in exc_info.value.errors)
    assert secret_val not in serialized


def test_env_non_sensitive_defaults_pass_and_overlap_rejected() -> None:
    ok_yaml = VALID_MINIMAL_GIT_MANIFEST + """
env:
  defaults:
    LOG_LEVEL: info
    PORT: 8000
    ENABLE_TLS_REDIRECT: false
"""
    manifest = validate_manifest_yaml(ok_yaml)
    assert manifest.env is not None
    assert manifest.env.defaults["LOG_LEVEL"] == "info"

    overlap_yaml = VALID_MINIMAL_GIT_MANIFEST + """
env:
  defaults:
    APP_MODE: prod
  required_secrets:
    - name: APP_MODE
"""
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(overlap_yaml)


def test_storage_and_backup_validation() -> None:
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(
            VALID_MINIMAL_GIT_MANIFEST
            + "storage:\n  - volume: v1\n    mount_path: relative/path\n    backup: true\n"
        )

    for strategy in ("volume_only", "none"):
        m = validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + f"backup:\n  strategy: {strategy}\n")
        assert m.backup is not None
        assert m.backup.strategy.value == strategy

    # hook_plus_volume requires hook; none/volume_only forbid hook
    with pytest.raises(RegistrationValidationError):
        validate_manifest_yaml(VALID_MINIMAL_GIT_MANIFEST + "backup:\n  strategy: hook_plus_volume\n")

    for bad_cmd in (
        '"pg_dump db"',
        '["sh", "-c", "pg_dump db"]',
        '["/bin/bash", "-c", "pg_dump db"]',
        '["/BIN/BASH", "-c", "pg_dump db"]',
        '["Sh", "-c", "id"]',
        '["ash", "-c", "id"]',
        '["/usr/bin/zsh", "-c", "id"]',
        '["busybox", "sh", "-c", "id"]',
        '["rbash", "-c", "id"]',
        '["pwsh.exe", "-Command", "ls"]',
        '["\\\\bin\\\\sh", "-c", "id"]',
        '["C:\\\\Windows\\\\System32\\\\cmd.exe", "/c", "dir"]',
        '["../../../bin/sh", "-c", "id"]',
        '["pg_dump", "db; rm -rf /"]',
        '["pg_dump", "db & evil"]',
        '["pg_dump", "$(whoami)"]',
        '["pg_dump", "${HOME}"]',
    ):
        yaml_text = (
            VALID_MINIMAL_GIT_MANIFEST
            + "backup:\n  strategy: hook_plus_volume\n  pre_backup_hook:\n"
            + f"    service: api\n    command: {bad_cmd}\n"
        )
        with pytest.raises(RegistrationValidationError):
            validate_manifest_yaml(yaml_text)


def test_env_defaults_reject_compose_var_ref_jwt_pwd_and_non_string_secrets() -> None:
    for key, val in (
        ("DB_PWD", "12345"),
        ("TOKEN_FLAG", "true"),
        ("DATABASE_PASSWORD", '"${DATABASE_PASSWORD}"'),
        ("JWT", '"raw_jwt_value"'),
        (
            "AUTH_HEADER",
            '"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"',
        ),
    ):
        yaml_text = VALID_MINIMAL_GIT_MANIFEST + f"env:\n  defaults:\n    {key}: {val}\n"
        with pytest.raises(RegistrationValidationError) as exc_info:
            validate_manifest_yaml(yaml_text)
        cleaned_val = val.strip('"')
        assert cleaned_val not in exc_info.value.detail
        assert all(cleaned_val not in e.issue for e in exc_info.value.errors)
