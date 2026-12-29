"""Unit tests for HUB_S3_* Settings validation and 0600 S3 credentials file custody."""

from __future__ import annotations

import os
from pathlib import Path
import re

import pytest
from pydantic import ValidationError

from hub.agent.backup import BackupError, S3ResticRepository, load_s3_credentials_file
from hub.agent.protocol import AgentErrorCode
from hub.config.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write_creds(path: Path, content: str, *, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)
    return path


def _base_s3_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    creds = tmp_path / "custody" / "s3.env"
    env: dict[str, str] = {
        "HUB_ENV": "production",
        "HUB_RESTIC_PASSWORD_FILE": str(tmp_path / "custody" / "restic_pw"),
        "HUB_S3_OFFSITE_ENABLED": "true",
        "HUB_S3_ENDPOINT_URL": "https://s3.example.invalid/",
        "HUB_S3_BUCKET": "lovshik-backups-01",
        "HUB_S3_PREFIX": "prod/hub",
        "HUB_S3_REGION": "auto",
        "HUB_S3_CREDENTIALS_FILE": str(creds),
    }
    env.update(overrides)
    return env


def test_s3_settings_defaults_https_enforcement_and_env_examples(tmp_path: Path) -> None:
    s_default = Settings.from_env(
        {
            "HUB_ENV": "production",
            "HUB_RESTIC_PASSWORD_FILE": str(tmp_path / "pw"),
        }
    )
    assert s_default.s3_offsite_enabled is False
    assert s_default.s3_auto_copy is False
    assert s_default.s3_allow_insecure_http is False
    assert s_default.s3_region == "us-east-1"

    # Valid production HTTPS config normalizes trailing slash cleanly.
    s_prod = Settings.from_env(_base_s3_env(tmp_path))
    assert s_prod.s3_offsite_enabled is True
    assert s_prod.s3_endpoint_url == "https://s3.example.invalid"
    assert s_prod.s3_region == "auto"

    # Prod hard-rejects HUB_S3_ALLOW_INSECURE_HTTP=true even when S3 is disabled!
    with pytest.raises(ValidationError, match="HUB_S3_ALLOW_INSECURE_HTTP"):
        Settings.from_env(
            {
                "HUB_ENV": "production",
                "HUB_RESTIC_PASSWORD_FILE": str(tmp_path / "pw"),
                "HUB_S3_OFFSITE_ENABLED": "false",
                "HUB_S3_ALLOW_INSECURE_HTTP": "true",
            }
        )

    # Prod rejects http:// endpoint even with HUB_S3_ALLOW_INSECURE_HTTP=true.
    with pytest.raises(ValidationError):
        Settings.from_env(
            _base_s3_env(
                tmp_path,
                HUB_S3_ENDPOINT_URL="http://minio.local:9000",
                HUB_S3_ALLOW_INSECURE_HTTP="true",
            )
        )

    # Dev rejects http:// unless opt-in flag is explicitly true.
    with pytest.raises(ValidationError, match="HTTP S3 endpoint"):
        Settings.from_env(
            _base_s3_env(
                tmp_path,
                HUB_ENV="development",
                HUB_S3_ENDPOINT_URL="http://127.0.0.1:9000",
                HUB_S3_ALLOW_INSECURE_HTTP="false",
            )
        )
    s_dev = Settings.from_env(
        _base_s3_env(
            tmp_path,
            HUB_ENV="development",
            HUB_S3_ENDPOINT_URL="http://127.0.0.1:9000/",
            HUB_S3_ALLOW_INSECURE_HTTP="true",
        )
    )
    assert s_dev.s3_endpoint_url == "http://127.0.0.1:9000"

    # Missing required fields when enabled rejected.
    for missing_key in ("HUB_S3_ENDPOINT_URL", "HUB_S3_BUCKET", "HUB_S3_CREDENTIALS_FILE"):
        env = _base_s3_env(tmp_path)
        env.pop(missing_key)
        with pytest.raises(ValidationError, match=missing_key):
            Settings.from_env(env)

    # Ensure commented HUB_S3_* vars in *.env.example match Settings fields.
    settings_src = (REPO_ROOT / "hub" / "config" / "settings.py").read_text(encoding="utf-8")
    known = set(re.findall(r"HUB_S3_[A-Z0-9_]+", settings_src))
    for example in ("hub-api.env.example", "hub-agent.env.example"):
        text = (REPO_ROOT / "deploy" / "systemd" / example).read_text(encoding="utf-8")
        found = set(re.findall(r"HUB_S3_[A-Z0-9_]+", text))
        assert found == known, f"Mismatch in {example}: {found ^ known}"


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("HUB_S3_ENDPOINT_URL", "https://user:pass@s3.example.invalid"),
        ("HUB_S3_ENDPOINT_URL", "https://s3.example.invalid?foo=bar"),
        ("HUB_S3_ENDPOINT_URL", "https://s3.example.invalid#frag"),
        ("HUB_S3_ENDPOINT_URL", "https://s3.example.invalid/bad path"),
        ("HUB_S3_ENDPOINT_URL", "ftp://s3.example.invalid"),
        ("HUB_S3_BUCKET", "ab"),
        ("HUB_S3_BUCKET", "Bad_Upper"),
        ("HUB_S3_BUCKET", "my..bucket"),
        ("HUB_S3_BUCKET", "192.168.1.10"),
        ("HUB_S3_PREFIX", "/leading"),
        ("HUB_S3_PREFIX", "trailing/"),
        ("HUB_S3_PREFIX", "a/../b"),
        ("HUB_S3_PREFIX", "a\\b"),
        ("HUB_S3_REGION", "INVALID REGION!"),
    ],
)
def test_s3_settings_reject_invalid_urls_buckets_prefixes_and_regions(
    tmp_path: Path,
    field: str,
    bad_value: str,
) -> None:
    with pytest.raises(ValidationError):
        Settings.from_env(_base_s3_env(tmp_path, **{field: bad_value}))


def test_load_s3_credentials_file_custody_and_strict_parser(tmp_path: Path) -> None:
    forbidden = tmp_path / "forbidden"
    forbidden.mkdir(mode=0o700)

    # Clean parse with comments, optional quotes, and session token.
    good = _write_creds(
        tmp_path / "custody" / "good.env",
        (
            "# comment\n"
            "AWS_ACCESS_KEY_ID=AKIAEXAMPLEKEY001\n"
            'AWS_SECRET_ACCESS_KEY="SuperSecretValue!999"\n'
            "AWS_DEFAULT_REGION='eu-central-1'\n"
            "AWS_SESSION_TOKEN=TempSessionToken12345\n"
        ),
        mode=0o600,
    )
    parsed = load_s3_credentials_file(good, forbidden_roots=(forbidden,))
    assert parsed == {
        "AWS_ACCESS_KEY_ID": "AKIAEXAMPLEKEY001",
        "AWS_SECRET_ACCESS_KEY": "SuperSecretValue!999",
        "AWS_DEFAULT_REGION": "eu-central-1",
        "AWS_SESSION_TOKEN": "TempSessionToken12345",
    }

    # Missing file
    with pytest.raises(BackupError, match="MISSING") as exc_m:
        load_s3_credentials_file(tmp_path / "custody" / "absent.env")
    assert exc_m.value.code is AgentErrorCode.SECURITY_VIOLATION

    # Symlink rejected
    sym = tmp_path / "custody" / "sym.env"
    sym.symlink_to(good)
    with pytest.raises(BackupError, match="NOT_REGULAR"):
        load_s3_credentials_file(sym)

    # Unsafe mode (0644 / 0640) rejected
    for mode in (0o644, 0o640):
        bad_mode = _write_creds(tmp_path / "custody" / f"m{oct(mode)}.env", "AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=BBBB\n", mode=mode)
        with pytest.raises(BackupError, match="UNSAFE_MODE"):
            load_s3_credentials_file(bad_mode)

    # Forbidden directory rejected
    inside = _write_creds(forbidden / "s3.env", "AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=BBBB\n")
    with pytest.raises(BackupError, match="FORBIDDEN_LOCATION"):
        load_s3_credentials_file(inside, forbidden_roots=(forbidden,))

    # Oversized > 4096 bytes rejected
    big = _write_creds(
        tmp_path / "custody" / "big.env",
        "AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=" + ("X" * 4200) + "\n",
    )
    with pytest.raises(BackupError, match="TOO_LARGE"):
        load_s3_credentials_file(big)

    # Parser rejections: export, unknown key, duplicate key, missing required key, $ interpolation.
    bad_bodies = [
        ("export AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=BBBB\n", "INVALID_FORMAT"),
        ("AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=BBBB\nFOO=BAR\n", "INVALID_KEY"),
        ("AWS_ACCESS_KEY_ID=AAAA\nAWS_ACCESS_KEY_ID=CCCC\nAWS_SECRET_ACCESS_KEY=BBBB\n", "DUPLICATE_KEY"),
        ("AWS_ACCESS_KEY_ID=AAAA\n", "MISSING_REQUIRED_KEYS"),
        ("AWS_ACCESS_KEY_ID=AAAA\nAWS_SECRET_ACCESS_KEY=$OTHER\n", "INVALID_FORMAT"),
        ("NO_EQUALS_LINE\n", "INVALID_FORMAT"),
    ]
    for idx, (body, expected_reason) in enumerate(bad_bodies):
        p = _write_creds(tmp_path / "custody" / f"bad_{idx}.env", body)
        with pytest.raises(BackupError, match=expected_reason):
            load_s3_credentials_file(p)

    # S3ResticRepository exposes safe endpoint_host & URI without caching credentials.
    repo = S3ResticRepository(
        endpoint_url="https://s3.example.invalid:9443/",
        bucket="lovshik-backups",
        prefix="prod/hub",
        region="auto",
        credentials_file=good,
        forbidden_key_roots=(forbidden,),
    )
    assert repo.repository_target == "s3:https://s3.example.invalid:9443/lovshik-backups/prod/hub"
    assert repo.endpoint_host == "s3.example.invalid"
    assert "AKIAEXAMPLEKEY001" not in repr(repo.__dict__)
    assert "SuperSecretValue!999" not in repr(repo.__dict__)
    assert repo.env_overrides() == {}
