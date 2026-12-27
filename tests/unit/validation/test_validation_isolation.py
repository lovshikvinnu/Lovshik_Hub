"""Isolation, side-effect absence, error alignment, and determinism tests for T5."""

from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import urllib.request
from pathlib import Path

import pytest
import sqlalchemy

from hub.api.errors import ErrorCode
from hub.validation.exceptions import ValidationErrorCode
from hub.validation.service import validate_registration_package

MANIFEST_YAML = """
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

COMPOSE_YAML = """
services:
  api:
    image: ghcr.io/example/akira:1.0
    volumes:
      - ./config:/app/config:ro
"""


def test_error_codes_align_with_api_error_registry() -> None:
    for code in ValidationErrorCode:
        assert ErrorCode(code.value).value == code.value


def test_validation_has_no_db_subprocess_network_docker_or_fs_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    app_dir = projects_root / "akira"
    app_dir.mkdir()
    cfg_dir = app_dir / "config"
    cfg_dir.mkdir()
    marker = cfg_dir / "app.json"
    marker.write_text('{"unchanged": true}\n', encoding="utf-8")

    def _forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("Forbidden external side effect invoked during static validation!")

    monkeypatch.setattr(sqlite3, "connect", _forbid)
    monkeypatch.setattr(sqlalchemy, "create_engine", _forbid)
    monkeypatch.setattr(subprocess, "Popen", _forbid)
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(os, "system", _forbid)
    monkeypatch.setattr(socket, "create_connection", _forbid)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid)

    before_entries = sorted(p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*"))
    first = validate_registration_package(
        manifest_yaml=MANIFEST_YAML,
        compose_yaml=COMPOSE_YAML,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    second = validate_registration_package(
        manifest_yaml=MANIFEST_YAML,
        compose_yaml=COMPOSE_YAML,
        project_dir=app_dir,
        projects_root=projects_root,
    )
    after_entries = sorted(p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*"))

    assert first == second
    assert before_entries == after_entries
    assert marker.read_text(encoding="utf-8") == '{"unchanged": true}\n'


def test_validation_errors_are_deterministic(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    app_dir = projects_root / "akira"
    app_dir.mkdir()

    bad_compose = """
services:
  api:
    privileged: true
    network_mode: host
    cap_add:
      - ALL
"""
    errors_runs = []
    for _ in range(3):
        with pytest.raises(Exception) as exc_info:
            validate_registration_package(
                manifest_yaml=MANIFEST_YAML,
                compose_yaml=bad_compose,
                project_dir=app_dir,
                projects_root=projects_root,
            )
        errors_runs.append(exc_info.value.errors)  # type: ignore[attr-defined]

    assert errors_runs[0] == errors_runs[1] == errors_runs[2]
    assert len(errors_runs[0]) == 3


def test_error_messages_never_disclose_sensitive_user_inputs() -> None:
    from hub.validation.service import validate_manifest_yaml

    secret_token = "SUPER_SECRET_INPUT_VALUE_DO_NOT_LEAK"

    malformed_yaml = f"schema_version: '1.0'\napp:\n  id: [broken {secret_token}\n"
    with pytest.raises(Exception) as yaml_exc:
        validate_manifest_yaml(malformed_yaml)
    assert secret_token not in yaml_exc.value.detail  # type: ignore[attr-defined]
    assert all(secret_token not in e.issue for e in yaml_exc.value.errors)  # type: ignore[attr-defined]

    git_cred_yaml = (
        MANIFEST_YAML.replace(
            "https://github.com/example/akira.git",
            f"https://admin:{secret_token}@github.com/example/akira.git",
        )
        + f"extra_unknown_key: {secret_token}\n"
    )
    with pytest.raises(Exception) as schema_exc:
        validate_manifest_yaml(git_cred_yaml)
    assert secret_token not in schema_exc.value.detail  # type: ignore[attr-defined]
    assert all(secret_token not in e.issue for e in schema_exc.value.errors)  # type: ignore[attr-defined]
