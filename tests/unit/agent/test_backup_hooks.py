"""Unit tests for hardcoded Tier-1 pre_backup_hook allowlist, arg checks, and plane separation."""

from __future__ import annotations

import subprocess
import sys

import pytest

from hub.agent.backup_hooks import (
    ALLOWED_HOOK_EXECUTABLES,
    HookValidationError,
    canonicalize_hook_spec,
    compute_hook_spec_sha256,
    extract_backup_manifest_spec,
    validate_pre_backup_hook,
)

MOUNTS = ["/var/lib/app/backup"]


def test_valid_specs_for_all_7_allowlisted_executables_and_hashing() -> None:
    cases = [
        ("pg_dump", ["-h", "127.0.0.1", "-p", "5432", "-U", "app", "-f", "/var/lib/app/backup/db.sql", "mydb"]),
        ("/usr/bin/pg_dumpall", ["--clean", "--file=/var/lib/app/backup/all.sql"]),
        ("mysqldump", ["--single-transaction", "-P", "3306", "-u", "app", "-r", "/var/lib/app/backup/my.sql", "mydb"]),
        ("mariadb-dump", ["--single-transaction", "--result-file=/var/lib/app/backup/m.sql", "mydb"]),
        ("sqlite3", ["/data/app.db", ".backup /var/lib/app/backup/app.db.bak"]),
        ("mongodump", ["--host", "127.0.0.1", "--port", "27017", "--archive=/var/lib/app/backup/mongo.archive", "--gzip"]),
        ("redis-cli", ["-h", "127.0.0.1", "-p", "6379", "BGSAVE"]),
        ("/usr/bin/redis-cli", ["SAVE"]),
    ]
    hashes: list[str] = []
    for exe, args in cases:
        assert exe in ALLOWED_HOOK_EXECUTABLES
        hook = validate_pre_backup_hook(
            service="db",
            executable=exe,
            args=args,
            timeout_s=60,
            backup_volume_mount_paths=MOUNTS,
        )
        c1 = canonicalize_hook_spec(hook)
        c2 = canonicalize_hook_spec(hook)
        assert c1 == c2
        h = compute_hook_spec_sha256(hook)
        assert len(h) == 64 and h == h.lower()
        hashes.append(h)
    assert len(set(hashes)) == len(hashes)

    # Any single field edit changes the canonical digest.
    h_a = compute_hook_spec_sha256(
        validate_pre_backup_hook(service="db", executable="redis-cli", args=["SAVE"], timeout_s=60)
    )
    h_b = compute_hook_spec_sha256(
        validate_pre_backup_hook(service="db", executable="redis-cli", args=["SAVE"], timeout_s=61)
    )
    assert h_a != h_b


@pytest.mark.parametrize(
    ("exe", "args"),
    [
        # Forbidden shells, interpreters, wrappers, arbitrary paths
        ("sh", ["-c", "echo hi"]),
        ("/bin/sh", ["-c", "echo hi"]),
        ("bash", ["-c", "echo hi"]),
        ("python3", ["-c", "print(1)"]),
        ("node", ["-e", "1"]),
        ("perl", ["-e", "1"]),
        ("ruby", ["-e", "1"]),
        ("awk", ["BEGIN{print}"]),
        ("env", ["pg_dump"]),
        ("eval", ["id"]),
        ("xargs", ["pg_dump"]),
        ("find", ["/"]),
        ("/tmp/pg_dump", ["mydb"]),
        ("./pg_dump", ["mydb"]),
        # Common injection & bounds
        ("pg_dump", ["db;rm -rf /"]),
        ("pg_dump", ["db|cat"]),
        ("pg_dump", ["db&&id"]),
        ("pg_dump", ["$(id)"]),
        ("pg_dump", ["`id`"]),
        ("pg_dump", [">", "/tmp/out"]),
        ("pg_dump", ["a\x00b"]),
        ("pg_dump", ["a\nb"]),
        ("pg_dump", ["../etc/passwd"]),
        ("pg_dump", ["x" * 257]),
        ("pg_dump", ["a"] * 17),
        # Tool-specific flags / credentials / directives
        ("pg_dump", ["-W", "mydb"]),
        ("pg_dump", ["--password=secret", "mydb"]),
        ("pg_dump", ["-p", "notaport", "mydb"]),
        ("pg_dump", ["-p", "70000", "mydb"]),
        ("pg_dump", ["-d", "postgres://user:pass@host/db"]),
        ("pg_dump", ["-d", "host=db password=secret"]),
        ("pg_dump", ["-f", "/tmp/outside.sql", "mydb"]),
        ("mysqldump", ["-p", "mydb"]),
        ("mysqldump", ["-psecret", "mydb"]),
        ("mysqldump", ["--password=secret", "mydb"]),
        ("mysqldump", ["--defaults-file=/etc/my.cnf", "mydb"]),
        ("mysqldump", ["--init-command=SELECT 1", "mydb"]),
        ("mysqldump", ["-r", "/etc/outside.sql", "mydb"]),
        ("sqlite3", ["-cmd", ".shell id", "/data/a.db", ".backup /var/lib/app/backup/a.bak"]),
        ("sqlite3", ["/data/a.db", ".shell id"]),
        ("sqlite3", ["/data/a.db", ".system id"]),
        ("sqlite3", ["/data/a.db", ".load /tmp/evil.so"]),
        ("sqlite3", ["/data/a.db", "ATTACH '/tmp/x' AS x"]),
        ("sqlite3", ["/data/a.db", ".backup /tmp/outside.bak"]),
        ("redis-cli", ["-a", "secret", "SAVE"]),
        ("redis-cli", ["--uri", "redis://:pass@host/0", "SAVE"]),
        ("redis-cli", ["EVAL", "return 1", "0"]),
        ("redis-cli", ["CONFIG", "GET", "*"]),
        ("redis-cli", ["FLUSHALL"]),
        ("mongodump", ["--config", "/etc/mongo.yml"]),
        ("mongodump", ["--uri", "mongodb://user:pass@host/db"]),
        ("mongodump", ["--archive=/tmp/outside.archive"]),
    ],
)
def test_rejects_disallowed_executables_flags_injections_and_escapes(
    exe: str,
    args: list[str],
) -> None:
    with pytest.raises(HookValidationError):
        validate_pre_backup_hook(
            service="db",
            executable=exe,
            args=args,
            timeout_s=60,
            backup_volume_mount_paths=MOUNTS,
        )


def test_extract_backup_manifest_spec_supports_existing_manifest_shape() -> None:
    manifest = {
        "storage": [
            {"volume": "app_data", "mount_path": "/var/lib/app/backup", "backup": True},
            {"volume": "app_cache", "mount_path": "/tmp/cache", "backup": False},
        ],
        "backup": {
            "strategy": "hook_plus_volume",
            "pre_backup_hook": {
                "service": "db",
                "command": ["pg_dump", "-f", "/var/lib/app/backup/dump.sql", "appdb"],
            },
        },
    }
    spec = extract_backup_manifest_spec(manifest)
    assert len(spec.backup_volumes) == 1
    assert spec.backup_volumes[0].volume == "app_data"
    assert spec.pre_backup_hook is not None
    assert spec.pre_backup_hook.executable == "pg_dump"

    # M5-T2 polish: non-string service (None) must fail cleanly instead of becoming "None".
    with pytest.raises(HookValidationError):
        extract_backup_manifest_spec(
            {
                "backup": {
                    "strategy": "hook_plus_volume",
                    "pre_backup_hook": {"service": None, "command": ["redis-cli", "SAVE"]},
                }
            }
        )


def test_sqlite3_attachments_path_allowed_quotes_and_prefix_collision_rejected() -> None:
    # Benign path containing "attach" substring must be allowed.
    ok_hook = validate_pre_backup_hook(
        service="db",
        executable="sqlite3",
        args=["/data/attachments.db", ".backup /var/lib/app/backup/attachments.bak"],
        backup_volume_mount_paths=MOUNTS,
    )
    assert ok_hook.args[0] == "/data/attachments.db"

    # Quotes inside sqlite3 target path rejected.
    with pytest.raises(HookValidationError):
        validate_pre_backup_hook(
            service="db",
            executable="sqlite3",
            args=["/data/app.db", ".backup '/var/lib/app/backup/a.bak'"],
            backup_volume_mount_paths=MOUNTS,
        )

    # Prefix collision /var/lib/app/backup-evil rejected.
    with pytest.raises(HookValidationError):
        validate_pre_backup_hook(
            service="db",
            executable="sqlite3",
            args=["/data/app.db", ".backup /var/lib/app/backup-evil/a.bak"],
            backup_volume_mount_paths=MOUNTS,
        )


def test_backup_hooks_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.agent.backup_hooks; "
        "bad=[m for m in ('docker','fastapi','starlette','sqlalchemy','hub.db.engine') if m in sys.modules]; "
        "assert not bad, f'Forbidden modules loaded: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
