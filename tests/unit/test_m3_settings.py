"""Unit tests for M3 HUB_* settings (override ceilings, SOPS + age, UI flags)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from hub.config.settings import Settings

_VALID_AGE_RECIPIENT_1 = "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"
_VALID_AGE_RECIPIENT_2 = "age1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs3290f8"


def test_m3_settings_defaults_boot_without_sops_or_ui_on_disk() -> None:
    settings = Settings.from_env({})
    assert settings.max_memory_mb == 4096
    assert settings.max_cpus == 4.0
    assert settings.sops_binary == "sops"
    assert settings.sops_age_key_file is None
    assert settings.sops_age_recipients == ()
    assert settings.sops_secrets_dir.name == "secrets"
    assert settings.sops_secrets_dir.is_absolute()
    assert settings.serve_ui is False
    assert settings.ui_dist_dir.name == "dist"
    assert settings.ui_dist_dir.is_absolute()


def test_m3_settings_from_env_parses_all_fields(tmp_path: Path) -> None:
    nonexistent_key = tmp_path / "missing" / "keys.txt"
    nonexistent_secrets = tmp_path / "missing-secrets"
    nonexistent_ui = tmp_path / "missing-dist"

    settings = Settings.from_env(
        {
            "HUB_ENV": "development",
            "HUB_COOKIE_SECURE": "false",
            "HUB_MAX_MEMORY_MB": "2048",
            "HUB_MAX_CPUS": "2.5",
            "HUB_SOPS_BINARY": "/usr/local/bin/sops",
            "HUB_SOPS_AGE_KEY_FILE": str(nonexistent_key),
            "HUB_SOPS_AGE_RECIPIENTS": f" {_VALID_AGE_RECIPIENT_1} , {_VALID_AGE_RECIPIENT_2} ",
            "HUB_SOPS_SECRETS_DIR": str(nonexistent_secrets),
            "HUB_SERVE_UI": "true",
            "HUB_UI_DIST_DIR": str(nonexistent_ui),
        }
    )

    assert settings.max_memory_mb == 2048
    assert settings.max_cpus == 2.5
    assert settings.sops_binary == "/usr/local/bin/sops"
    assert settings.sops_age_key_file == Path(os.path.abspath(str(nonexistent_key)))
    assert settings.sops_age_recipients == (_VALID_AGE_RECIPIENT_1, _VALID_AGE_RECIPIENT_2)
    assert settings.sops_secrets_dir == Path(os.path.abspath(str(nonexistent_secrets)))
    assert settings.serve_ui is True
    assert settings.ui_dist_dir == Path(os.path.abspath(str(nonexistent_ui)))


def test_m3_settings_path_preserves_symlink_for_lstat(tmp_path: Path) -> None:
    target = tmp_path / "real_keys.txt"
    target.write_text("placeholder", encoding="utf-8")
    link = tmp_path / "link_keys.txt"
    link.symlink_to(target)

    settings = Settings(sops_age_key_file=link)
    assert settings.sops_age_key_file == Path(os.path.abspath(str(link)))
    assert settings.sops_age_key_file != target


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"max_memory_mb": True},
        {"max_memory_mb": 63},
        {"max_memory_mb": 131073},
        {"max_memory_mb": "512.5"},
        {"max_cpus": True},
        {"max_cpus": float("nan")},
        {"max_cpus": float("inf")},
        {"max_cpus": 0.05},
        {"max_cpus": 129.0},
        {"sops_binary": ""},
        {"sops_binary": "sops --decrypt"},
        {"sops_binary": "sops;rm"},
        {"sops_binary": "sops\x00"},
        {"sops_binary": "https://example.com/sops"},
        {"sops_age_key_file": ""},
        {"sops_age_key_file": "   "},
        {"sops_age_key_file": "/tmp/a\x00b"},
        {"sops_age_recipients": "not-an-age-key"},
        {"sops_age_recipients": f"{_VALID_AGE_RECIPIENT_1},{_VALID_AGE_RECIPIENT_1}"},
        {"sops_age_recipients": f"{_VALID_AGE_RECIPIENT_1},"},
        {"sops_secrets_dir": ""},
        {"ui_dist_dir": ""},
        {"serve_ui": "maybe"},
        {"serve_ui": 1},
    ],
)
def test_m3_settings_rejects_invalid_values(bad_kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(**bad_kwargs)
