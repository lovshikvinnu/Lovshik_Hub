"""Hardcoded Tier-1 pre_backup_hook allowlist, arg validator, and manifest extractor.

Plane-separation rule: stdlib ONLY. Must NEVER import ``docker``, FastAPI,
Starlette, SQLAlchemy, or ``hub.db``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import posixpath
import re
from typing import Any

# Hardcoded, immutable Tier-1 allowlist (NOT extensible via config or API).
ALLOWED_HOOK_EXECUTABLES: frozenset[str] = frozenset(
    {
        "pg_dump",
        "/usr/bin/pg_dump",
        "pg_dumpall",
        "/usr/bin/pg_dumpall",
        "mysqldump",
        "/usr/bin/mysqldump",
        "mariadb-dump",
        "/usr/bin/mariadb-dump",
        "sqlite3",
        "/usr/bin/sqlite3",
        "mongodump",
        "/usr/bin/mongodump",
        "redis-cli",
        "/usr/bin/redis-cli",
    }
)

_SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_SHELL_META_TOKENS = (";", "|", "&", "`", "$(", ">", "<")
_CRED_URI_RE = re.compile(r"(?i)://[^/\s]*:[^/\s]*@")
_PASSWORD_DSN_RE = re.compile(r"(?i)\bpassword\s*=")
_SQLITE_FORBIDDEN_DIRECTIVES = (".shell", ".system", ".load", ".read", ".output", ".once", ".open", "attach", ";")
_REDIS_FORBIDDEN_COMMANDS = frozenset(
    {"EVAL", "EVALSHA", "CONFIG", "MODULE", "SCRIPT", "FLUSHALL", "FLUSHDB", "SLAVEOF", "REPLICAOF"}
)
_REDIS_ALLOWED_COMMANDS = frozenset({"SAVE", "BGSAVE"})

# Explicit tight allowed-flag sets per executable family.
_PG_FLAGS_WITH_VALUE = frozenset({"-h", "--host", "-p", "--port", "-U", "--username", "-d", "--dbname", "-f", "--file", "-F", "--format", "-n", "--schema", "-t", "--table", "-Z", "--compress"})
_PG_FLAGS_BOOL = frozenset({"-c", "--clean", "--if-exists", "-C", "--create", "--no-owner", "--no-acl", "--no-privileges", "-a", "--data-only", "-s", "--schema-only", "--inserts", "--column-inserts", "-w", "--no-password", "-v", "--verbose"})
_PG_FILE_FLAGS = frozenset({"-f", "--file"})

_MYSQL_FLAGS_WITH_VALUE = frozenset({"-h", "--host", "-P", "--port", "-u", "--user", "-S", "--socket", "-r", "--result-file", "--default-character-set", "--databases", "--ignore-table"})
_MYSQL_FLAGS_BOOL = frozenset({"--single-transaction", "--quick", "--routines", "--triggers", "--events", "--all-databases", "--no-data", "--skip-lock-tables", "--lock-tables", "--hex-blob", "--set-gtid-purged=OFF", "--column-statistics=0", "--no-tablespaces", "--add-drop-table", "--add-drop-database"})
_MYSQL_FILE_FLAGS = frozenset({"-r", "--result-file"})

_MONGO_FLAGS_WITH_VALUE = frozenset({"-h", "--host", "--port", "-u", "--username", "--authenticationDatabase", "-d", "--db", "-c", "--collection", "-o", "--out", "--archive", "--uri"})
_MONGO_FLAGS_BOOL = frozenset({"--gzip", "--oplog", "--quiet", "--verbose"})
_MONGO_FILE_FLAGS = frozenset({"-o", "--out", "--archive"})


class HookValidationError(ValueError):
    """Sanitized validation error raised when a pre_backup_hook fails Tier-1 policy."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class ValidatedPreBackupHook:
    """Validated, immutable Tier-1 pre-backup hook specification."""

    service: str
    executable: str
    args: tuple[str, ...]
    timeout_s: int
    working_dir: str | None


@dataclass(frozen=True)
class BackupVolumeSpec:
    """Declared persistent named volume marked with ``storage[].backup: true``."""

    volume: str
    mount_path: str


@dataclass(frozen=True)
class AppBackupManifestSpec:
    """Backup volumes and optional validated pre_backup_hook extracted from hub-app.yaml."""

    backup_volumes: tuple[BackupVolumeSpec, ...]
    strategy: str | None
    pre_backup_hook: ValidatedPreBackupHook | None


def _base_exec_name(executable: str) -> str:
    return posixpath.basename(executable)


def _normalize_abs_posix(raw_path: str, *, field_label: str) -> str:
    if not raw_path or "\x00" in raw_path or "\r" in raw_path or "\n" in raw_path:
        raise HookValidationError("HOOK_INVALID_PATH", f"{field_label} must be a valid absolute path.")
    if not raw_path.startswith("/"):
        raise HookValidationError("HOOK_INVALID_PATH", f"{field_label} must be an absolute path.")
    if ".." in raw_path.split("/"):
        raise HookValidationError("HOOK_PATH_TRAVERSAL", f"{field_label} must not contain '..'.")
    norm = posixpath.normpath(raw_path)
    if norm == "/":
        raise HookValidationError("HOOK_INVALID_PATH", f"{field_label} must not target '/'.")
    return norm


def _is_within_backup_volumes(raw_path: str, backup_mounts: tuple[str, ...]) -> None:
    if not backup_mounts:
        raise HookValidationError(
            "HOOK_OUTPUT_OUTSIDE_BACKUP_VOLUME",
            "Hook writes an output file, but no storage[].backup=true volumes are declared.",
        )
    target = _normalize_abs_posix(raw_path, field_label="Hook output path")
    for mount in backup_mounts:
        if target == mount or target.startswith(mount + "/"):
            return
    raise HookValidationError(
        "HOOK_OUTPUT_OUTSIDE_BACKUP_VOLUME",
        "Hook output path must reside strictly inside a storage[].backup=true mount path.",
    )


def _validate_port_str(value: str, *, flag: str) -> None:
    if not value.isdigit():
        raise HookValidationError("HOOK_INVALID_PORT", f"Flag {flag} requires a numeric port (1..65535).")
    port = int(value)
    if port < 1 or port > 65535:
        raise HookValidationError("HOOK_INVALID_PORT", f"Flag {flag} port must be between 1 and 65535.")


def _check_arg_common_safety(arg: Any) -> str:
    if not isinstance(arg, str):
        raise HookValidationError("HOOK_INVALID_ARG", "Hook arguments must be strings.")
    if not arg or len(arg) > 256:
        raise HookValidationError("HOOK_INVALID_ARG", "Each hook argument must be 1..256 characters.")
    if any(ch in arg for ch in ("\x00", "\r", "\n")):
        raise HookValidationError("HOOK_INVALID_ARG", "Hook arguments must not contain control newlines or NUL.")
    if "\\" in arg or ".." in arg.split("/"):
        raise HookValidationError("HOOK_PATH_TRAVERSAL", "Hook arguments must not contain backslashes or '..'.")
    for tok in _SHELL_META_TOKENS:
        if tok in arg:
            raise HookValidationError("HOOK_SHELL_METACHAR", "Shell metacharacters are forbidden in hook arguments.")
    if _CRED_URI_RE.search(arg) or _PASSWORD_DSN_RE.search(arg):
        raise HookValidationError("HOOK_CREDENTIAL_IN_ARG", "Inline credentials are forbidden in hook arguments.")
    return arg


def _validate_sqlite3_args(args: tuple[str, ...], backup_mounts: tuple[str, ...]) -> None:
    if len(args) != 2:
        raise HookValidationError(
            "HOOK_INVALID_SQLITE_ARGS",
            "sqlite3 hook must use exact 2-arg form: [<abs_db_path>, '.backup <abs_target_path>'].",
        )
    for arg in args:
        if arg.startswith("-"):
            raise HookValidationError("HOOK_FORBIDDEN_FLAG", "sqlite3 option flags are forbidden.")
        if ";" in arg or "'" in arg or '"' in arg:
            raise HookValidationError("HOOK_FORBIDDEN_DIRECTIVE", "Quotes and semicolons are forbidden in sqlite3 hooks.")

    # Validate args[0] strictly as an absolute POSIX path (allows benign names like /data/attachments.db).
    _normalize_abs_posix(args[0], field_label="sqlite3 database path")

    backup_cmd = args[1]
    if not backup_cmd.startswith(".backup "):
        raise HookValidationError(
            "HOOK_INVALID_SQLITE_ARGS",
            "sqlite3 second argument must start with '.backup '.",
        )
    target_path = backup_cmd[len(".backup ") :].strip()
    target_lower = target_path.lower()
    if any(tok in target_lower for tok in _SQLITE_FORBIDDEN_DIRECTIVES if tok != "attach"):
        raise HookValidationError("HOOK_FORBIDDEN_DIRECTIVE", "Forbidden sqlite3 directive detected.")
    if not target_path or any(ch.isspace() for ch in target_path):
        raise HookValidationError(
            "HOOK_INVALID_SQLITE_ARGS",
            "sqlite3 .backup target path must be a single absolute path.",
        )
    _is_within_backup_volumes(target_path, backup_mounts)


def _validate_redis_cli_args(args: tuple[str, ...]) -> None:
    if not args:
        raise HookValidationError("HOOK_INVALID_REDIS_ARGS", "redis-cli hook requires SAVE or BGSAVE.")
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg in ("-a", "--pass", "-u", "--uri") or arg.startswith(("-a", "--pass=", "--uri=")):
            raise HookValidationError("HOOK_FORBIDDEN_FLAG", "Credential flags are forbidden for redis-cli.")
        if arg == "-h" or arg == "-s":
            if idx + 1 >= len(args):
                raise HookValidationError("HOOK_INVALID_REDIS_ARGS", f"Missing value for {arg}.")
            val = args[idx + 1]
            if arg == "-s":
                _normalize_abs_posix(val, field_label="redis socket path")
            idx += 2
            continue
        if arg == "-p":
            if idx + 1 >= len(args):
                raise HookValidationError("HOOK_INVALID_REDIS_ARGS", "Missing port value for -p.")
            _validate_port_str(args[idx + 1], flag="-p")
            idx += 2
            continue
        if arg.startswith("-"):
            raise HookValidationError("HOOK_FORBIDDEN_FLAG", f"Flag {arg!r} is not allowed for redis-cli.")
        break

    remaining = args[idx:]
    if len(remaining) != 1:
        raise HookValidationError(
            "HOOK_INVALID_REDIS_ARGS",
            "redis-cli hook must execute exactly one command: SAVE or BGSAVE.",
        )
    cmd = remaining[0].upper()
    if cmd in _REDIS_FORBIDDEN_COMMANDS or cmd not in _REDIS_ALLOWED_COMMANDS:
        raise HookValidationError(
            "HOOK_FORBIDDEN_COMMAND",
            "Only SAVE or BGSAVE is allowed for redis-cli hooks.",
        )


def _validate_flagged_tool_args(
    *,
    tool: str,
    args: tuple[str, ...],
    flags_with_value: frozenset[str],
    flags_bool: frozenset[str],
    file_flags: frozenset[str],
    backup_mounts: tuple[str, ...],
    forbidden_exact: frozenset[str],
    forbidden_prefixes: tuple[str, ...],
    port_flags: frozenset[str],
) -> None:
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg in forbidden_exact or any(arg.startswith(p) for p in forbidden_prefixes):
            raise HookValidationError("HOOK_FORBIDDEN_FLAG", f"Forbidden flag used with {tool}.")

        if arg in flags_bool:
            idx += 1
            continue

        if "=" in arg and arg.startswith("-"):
            flag, value = arg.split("=", 1)
            if flag in forbidden_exact or any(flag.startswith(p) for p in forbidden_prefixes):
                raise HookValidationError("HOOK_FORBIDDEN_FLAG", f"Forbidden flag used with {tool}.")
            if flag not in flags_with_value:
                raise HookValidationError("HOOK_FORBIDDEN_FLAG", f"Disallowed flag '{flag}' for {tool}.")
            if not value:
                raise HookValidationError("HOOK_INVALID_ARG", f"Empty value for flag '{flag}'.")
            if flag in port_flags:
                _validate_port_str(value, flag=flag)
            elif flag in file_flags:
                _is_within_backup_volumes(value, backup_mounts)
            elif flag in ("-S", "--socket"):
                _normalize_abs_posix(value, field_label=f"{tool} socket path")
            idx += 1
            continue

        if arg in flags_with_value:
            if idx + 1 >= len(args):
                raise HookValidationError("HOOK_INVALID_ARG", f"Missing value for flag '{arg}'.")
            value = args[idx + 1]
            if value.startswith("-"):
                raise HookValidationError("HOOK_INVALID_ARG", f"Invalid value for flag '{arg}'.")
            if arg in port_flags:
                _validate_port_str(value, flag=arg)
            elif arg in file_flags:
                _is_within_backup_volumes(value, backup_mounts)
            elif arg in ("-S", "--socket"):
                _normalize_abs_posix(value, field_label=f"{tool} socket path")
            idx += 2
            continue

        if arg.startswith("-"):
            raise HookValidationError("HOOK_FORBIDDEN_FLAG", f"Disallowed flag '{arg}' for {tool}.")

        # Positional argument (e.g., database name for pg_dump / mysqldump).
        idx += 1


def validate_pre_backup_hook(
    *,
    service: str,
    executable: str,
    args: Sequence[str],
    timeout_s: int = 60,
    working_dir: str | None = None,
    backup_volume_mount_paths: Sequence[str] = (),
    max_timeout_s: int = 120,
) -> ValidatedPreBackupHook:
    """Strictly validate a Tier-1 ``pre_backup_hook`` against hardcoded allowlist rules."""
    if not isinstance(service, str) or "\x00" in service or not _SERVICE_NAME_RE.fullmatch(service):
        raise HookValidationError("HOOK_INVALID_SERVICE", "Hook service name is invalid.")

    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, int)
        or timeout_s < 1
        or timeout_s > max_timeout_s
    ):
        raise HookValidationError(
            "HOOK_INVALID_TIMEOUT",
            f"Hook timeout_s must be an integer between 1 and {max_timeout_s}.",
        )

    clean_workdir: str | None = None
    if working_dir is not None:
        if not isinstance(working_dir, str):
            raise HookValidationError("HOOK_INVALID_PATH", "working_dir must be a string path.")
        clean_workdir = _normalize_abs_posix(working_dir, field_label="working_dir")

    if not isinstance(executable, str) or "\x00" in executable or executable not in ALLOWED_HOOK_EXECUTABLES:
        raise HookValidationError(
            "HOOK_EXECUTABLE_NOT_ALLOWED",
            "Hook executable is not in the hardcoded Tier-1 allowlist.",
        )

    if isinstance(args, (str, bytes)) or not isinstance(args, Sequence):
        raise HookValidationError("HOOK_INVALID_ARGS", "Hook args must be a sequence of strings.")
    if len(args) > 16:
        raise HookValidationError("HOOK_TOO_MANY_ARGS", "Hook args must contain at most 16 entries.")
    checked_args = tuple(_check_arg_common_safety(a) for a in args)

    norm_mounts = tuple(
        _normalize_abs_posix(str(m), field_label="backup_volume_mount_path")
        for m in backup_volume_mount_paths
    )
    tool = _base_exec_name(executable)

    if tool == "sqlite3":
        _validate_sqlite3_args(checked_args, norm_mounts)
    elif tool == "redis-cli":
        _validate_redis_cli_args(checked_args)
    elif tool in ("pg_dump", "pg_dumpall"):
        _validate_flagged_tool_args(
            tool=tool,
            args=checked_args,
            flags_with_value=_PG_FLAGS_WITH_VALUE,
            flags_bool=_PG_FLAGS_BOOL,
            file_flags=_PG_FILE_FLAGS,
            backup_mounts=norm_mounts,
            forbidden_exact=frozenset({"-W", "--password"}),
            forbidden_prefixes=("--password=",),
            port_flags=frozenset({"-p", "--port"}),
        )
    elif tool in ("mysqldump", "mariadb-dump"):
        _validate_flagged_tool_args(
            tool=tool,
            args=checked_args,
            flags_with_value=_MYSQL_FLAGS_WITH_VALUE,
            flags_bool=_MYSQL_FLAGS_BOOL,
            file_flags=_MYSQL_FILE_FLAGS,
            backup_mounts=norm_mounts,
            forbidden_exact=frozenset({"-p", "--password", "--defaults-file", "--defaults-extra-file", "--init-command"}),
            forbidden_prefixes=("-p", "--password=", "--defaults-file=", "--defaults-extra-file=", "--init-command="),
            port_flags=frozenset({"-P", "--port"}),
        )
    elif tool == "mongodump":
        _validate_flagged_tool_args(
            tool=tool,
            args=checked_args,
            flags_with_value=_MONGO_FLAGS_WITH_VALUE,
            flags_bool=_MONGO_FLAGS_BOOL,
            file_flags=_MONGO_FILE_FLAGS,
            backup_mounts=norm_mounts,
            forbidden_exact=frozenset({"-p", "--password", "--config", "--sslPEMKeyFile"}),
            forbidden_prefixes=("-p", "--password=", "--config=", "--sslPEMKeyFile="),
            port_flags=frozenset({"--port"}),
        )

    return ValidatedPreBackupHook(
        service=service,
        executable=executable,
        args=checked_args,
        timeout_s=timeout_s,
        working_dir=clean_workdir,
    )


def canonicalize_hook_spec(hook: ValidatedPreBackupHook) -> str:
    """Serialize a validated hook into deterministic compact ASCII JSON."""
    payload = {
        "service": hook.service,
        "executable": hook.executable,
        "args": list(hook.args),
        "timeout_s": hook.timeout_s,
        "working_dir": hook.working_dir,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_hook_spec_sha256(hook: ValidatedPreBackupHook) -> str:
    """Compute the lowercase 64-hex SHA-256 digest of the canonical hook JSON."""
    return hashlib.sha256(canonicalize_hook_spec(hook).encode("utf-8")).hexdigest()


def extract_backup_manifest_spec(
    manifest_data: Mapping[str, Any],
    *,
    max_timeout_s: int = 120,
) -> AppBackupManifestSpec:
    """Extract ``storage[].backup: true`` volumes and optional validated ``pre_backup_hook``."""
    raw_storage = manifest_data.get("storage") or []
    backup_vols: list[BackupVolumeSpec] = []
    if isinstance(raw_storage, list):
        for entry in raw_storage:
            if not isinstance(entry, Mapping):
                continue
            if entry.get("backup") is True:
                vol = entry.get("volume")
                mount = entry.get("mount_path")
                if isinstance(vol, str) and isinstance(mount, str):
                    norm_mount = _normalize_abs_posix(mount, field_label="storage[].mount_path")
                    backup_vols.append(BackupVolumeSpec(volume=vol, mount_path=norm_mount))

    raw_backup = manifest_data.get("backup")
    strategy: str | None = None
    validated_hook: ValidatedPreBackupHook | None = None
    if isinstance(raw_backup, Mapping):
        raw_strat = raw_backup.get("strategy")
        if isinstance(raw_strat, str):
            strategy = raw_strat
        raw_hook = raw_backup.get("pre_backup_hook")
        if isinstance(raw_hook, Mapping):
            raw_service = raw_hook.get("service")
            if not isinstance(raw_service, str):
                raise HookValidationError("HOOK_INVALID_SERVICE", "Hook service name must be a string.")
            service = raw_service
            timeout_raw = raw_hook.get("timeout_s", 60)
            working_dir_raw = raw_hook.get("working_dir")
            if "command" in raw_hook and isinstance(raw_hook["command"], Sequence) and not isinstance(raw_hook["command"], (str, bytes)):
                cmd = list(raw_hook["command"])
                if not cmd:
                    raise HookValidationError("HOOK_INVALID_ARGS", "pre_backup_hook.command must not be empty.")
                executable = cmd[0]
                args = cmd[1:]
            else:
                executable = raw_hook.get("executable", "")
                args = raw_hook.get("args", ())
            validated_hook = validate_pre_backup_hook(
                service=service,
                executable=executable,
                args=args,
                timeout_s=timeout_raw,
                working_dir=working_dir_raw,
                backup_volume_mount_paths=[v.mount_path for v in backup_vols],
                max_timeout_s=max_timeout_s,
            )

    return AppBackupManifestSpec(
        backup_volumes=tuple(backup_vols),
        strategy=strategy,
        pre_backup_hook=validated_hook,
    )
