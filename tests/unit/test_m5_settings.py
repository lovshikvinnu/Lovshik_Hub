"""Unit tests for M5 HUB_* backup settings, custody rules, and non-overlap policies."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import ValidationError
import pytest

from hub.config.settings import Settings, _DEFAULT_REPO_ROOT


def test_m5_settings_defaults_boot_without_restic_on_disk() -> None:
    prod = Settings.from_env({})
    assert prod.backup_backend == "local"
    assert prod.restic_password_file == Path("/etc/lovshik-hub/restic/password")
    assert prod.restic_repository == Path(os.path.abspath(str(_DEFAULT_REPO_ROOT / "data" / "restic-repo")))
    assert prod.backup_staging_dir == Path(os.path.abspath(str(_DEFAULT_REPO_ROOT / "data" / "backups" / "staging")))
    assert prod.backup_restore_drill_dir == Path(
        os.path.abspath(str(_DEFAULT_REPO_ROOT / "data" / "backups" / "restore-drills"))
    )
    assert prod.backup_helper_image == "busybox:1.36"
    assert prod.backup_hook_timeout_max_s == 120
    assert prod.backup_hook_output_max_bytes == 65_536
    assert prod.backup_scheduler_enabled is False
    assert prod.backup_scheduler_poll_s == 30
    assert prod.backup_cmd_timeout_s == 1800
    assert prod.backup_min_free_bytes == 1_073_741_824

    dev = Settings.from_env({"HUB_ENV": "development", "HUB_COOKIE_SECURE": "false"})
    assert dev.restic_password_file == Path(os.path.abspath(str(Path("~/.lovshik-hub/restic/password").expanduser())))


def test_m5_settings_from_env_and_symlink_preservation(tmp_path: Path) -> None:
    target = tmp_path / "real-repo"
    target.mkdir()
    link = tmp_path / "link-repo"
    link.symlink_to(target)
    pw_file = tmp_path / "custody" / "password"
    staging = tmp_path / "staging"
    drill = tmp_path / "drill"

    settings = Settings.from_env(
        {
            "HUB_ENV": "development",
            "HUB_COOKIE_SECURE": "false",
            "HUB_BACKUP_BACKEND": "local",
            "HUB_RESTIC_REPOSITORY": str(link),
            "HUB_RESTIC_PASSWORD_FILE": str(pw_file),
            "HUB_BACKUP_STAGING_DIR": str(staging),
            "HUB_BACKUP_RESTORE_DRILL_DIR": str(drill),
            "HUB_BACKUP_HELPER_IMAGE": "alpine:3.20",
            "HUB_BACKUP_HOOK_TIMEOUT_MAX_S": "90",
            "HUB_BACKUP_HOOK_OUTPUT_MAX_BYTES": "16384",
            "HUB_BACKUP_SCHEDULER_ENABLED": "true",
            "HUB_BACKUP_SCHEDULER_POLL_S": "15",
            "HUB_BACKUP_CMD_TIMEOUT_S": "600",
            "HUB_BACKUP_MIN_FREE_BYTES": "268435456",
        }
    )
    assert settings.restic_repository == Path(os.path.abspath(str(link)))
    assert settings.restic_repository != target
    assert settings.backup_scheduler_enabled is True
    assert settings.backup_hook_timeout_max_s == 90
    assert settings.backup_min_free_bytes == 268_435_456


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"backup_backend": "s3"},
        {"backup_backend": "rclone"},
        {"restic_repository": "s3://bucket/prefix"},
        {"restic_repository": "s3:https://example.com/b"},
        {"restic_repository": "rclone:remote:path"},
        {"restic_repository": "sftp:user@host:/repo"},
        {"restic_repository": "rest:https://host/"},
        {"restic_repository": "gs:bucket:/path"},
        {"restic_repository": "azure:container:/path"},
        {"restic_repository": ""},
        {"restic_repository": "/tmp/repo\x00"},
        {"restic_password_file": str(_DEFAULT_REPO_ROOT / "config" / "password")},
        {"restic_password_file": str(_DEFAULT_REPO_ROOT / "data" / "password")},
        {"restic_password_file": str(_DEFAULT_REPO_ROOT / "password")},
        {"restic_password_file": "https://example.com/pw"},
        {"backup_helper_image": ""},
        {"backup_helper_image": "-badimage"},
        {"backup_helper_image": "busybox 1.36"},
        {"backup_helper_image": "busybox:1.36;rm"},
        {"backup_hook_timeout_max_s": True},
        {"backup_hook_timeout_max_s": 5},
        {"backup_hook_timeout_max_s": 301},
        {"backup_hook_output_max_bytes": True},
        {"backup_hook_output_max_bytes": 1024},
        {"backup_scheduler_poll_s": True},
        {"backup_scheduler_poll_s": 4},
        {"backup_cmd_timeout_s": True},
        {"backup_cmd_timeout_s": 59},
        {"backup_min_free_bytes": True},
        {"backup_min_free_bytes": 1024},
    ],
)
def test_m5_settings_rejects_invalid_values(bad_kwargs: dict[str, object]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        Settings(**bad_kwargs)  # type: ignore[arg-type]


def test_m5_settings_rejects_overlapping_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    staging = tmp_path / "staging"
    drill = tmp_path / "drill"
    pw = tmp_path / "pw"

    with pytest.raises(ValueError, match="overlap"):
        Settings(
            restic_repository=repo,
            backup_staging_dir=repo / "sub",
            backup_restore_drill_dir=drill,
            restic_password_file=pw,
        )
    with pytest.raises(ValueError, match="overlap"):
        Settings(
            restic_repository=repo,
            backup_staging_dir=staging,
            backup_restore_drill_dir=staging / "nested",
            restic_password_file=pw,
        )
    with pytest.raises(ValueError, match="overlap"):
        Settings(
            restic_repository=repo,
            backup_staging_dir=staging,
            backup_restore_drill_dir=drill,
            restic_password_file=repo / "password",
        )
