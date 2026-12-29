"""Agent-exclusive Restic backup engine, hook runner, retention, check, and restore manager.

Plane-separation rule:
- Must NEVER import FastAPI, Starlette, SQLAlchemy, ``sqlite3``, ``hub.api.*``, or ``hub.db``.
- ``docker`` SDK is imported lazily inside ``_default_docker_client_factory`` only.
- Password file contents are NEVER read into Python memory, passed in argv, logged, or returned.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import posixpath
import re
import shutil
import socket
import stat
import subprocess
import tarfile
import threading
import time
from typing import Any, Protocol
from urllib.parse import urlsplit

from hub.agent.backup_hooks import HookValidationError, validate_pre_backup_hook
from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_COMPOSE_SERVICE,
    LABEL_MANAGED,
    _default_docker_client_factory,
    _is_docker_not_found,
    _is_docker_sdk_error,
    _safe_close,
)
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.protocol import AgentErrorCode
from hub.agent.secrets_provider import SopsOperationError, SopsUnavailableError

logger = logging.getLogger(__name__)

_REMOTE_RESTIC_PREFIXES = ("s3:", "rclone:", "sftp:", "rest:", "gs:", "azure:")
_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_TAG_RE = re.compile(r"^[a-zA-Z0-9:_./-]{1,64}$")
_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{8,64}$")
_VERSION_RE = re.compile(r"restic\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_MAX_TAR_ENTRIES = 200_000
_MAX_TAR_TOTAL_BYTES = 100 * 1024 * 1024 * 1024  # 100 GiB sanity ceiling
_MAX_BACKUP_TAGS = 16
_MAX_RESTIC_STDOUT_BYTES = 2 * 1024 * 1024  # 2 MiB
_MAX_RESTIC_STDERR_BYTES = 65_536  # 64 KiB
_STREAM_CHUNK_BYTES = 65_536
_VERSION_TIMEOUT_S = 5
_STATUS_TIMEOUT_S = 10
_MAX_S3_CREDS_FILE_BYTES = 4096
_MAX_SYNC_SNAPSHOTS = 100
_S3_ALLOWED_CRED_KEYS = frozenset(
    {
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_DEFAULT_REGION",
        "AWS_SESSION_TOKEN",
    }
)
_S3_SECRET_CRED_KEYS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
)

_LAYER1_EXCLUDES: tuple[str, ...] = (
    "keys.txt",
    "*.agekey",
    "*.key",
    "*.pem",
    ".env",
    "**/git-keys/**",
    "**/restic-repo/**",
    "**/backups/staging/**",
    "**/caddy/staging/**",
    "*.sock",
)


class BackupError(RuntimeError):
    """Sanitized backup/hook/restore execution error mapped to existing AgentErrorCode."""

    def __init__(
        self,
        message: str,
        *,
        code: AgentErrorCode = AgentErrorCode.INTERNAL_ERROR,
        phase: str = "backup",
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.phase = phase
        self.retryable = retryable
        self.details = {} if details is None else dict(details)


class BackupRepositoryBackend(Protocol):
    """M5/M7 Restic repository backend seam (local only implemented in M5)."""

    backend_name: str
    repository_target: str

    def env_overrides(self) -> dict[str, str]:
        ...

    def validate_target_for_init(self) -> None:
        ...

    def validate_target_exists(self) -> None:
        ...


def _check_no_symlink_components(path: Path) -> None:
    """Walk existing path components from root down and reject any symlink."""
    abs_path = Path(os.path.abspath(str(path)))
    cur = Path(abs_path.anchor or "/")
    for part in abs_path.parts[1:]:
        cur = cur / part
        if not os.path.lexists(cur):
            break
        st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode):
            raise BackupError(
                "Symlink component is forbidden in backup repository path.",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )


class LocalResticRepository:
    """Local filesystem Restic repository backend (M5)."""

    backend_name = "local"

    def __init__(self, repository_path: Path) -> None:
        raw = str(repository_path).strip()
        if not raw or "\x00" in raw:
            raise BackupError(
                "Restic repository path is invalid.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        lower = raw.lower()
        if "://" in lower or any(lower.startswith(p) for p in _REMOTE_RESTIC_PREFIXES):
            raise BackupError(
                "Remote Restic backends are not supported in M5.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        self._path = Path(os.path.abspath(raw))
        self.repository_target = str(self._path)

    @property
    def path(self) -> Path:
        return self._path

    def env_overrides(self) -> dict[str, str]:
        return {}

    def validate_target_for_init(self) -> None:
        _check_no_symlink_components(self._path)
        if os.path.lexists(self._path):
            st = os.lstat(self._path)
            if not stat.S_ISDIR(st.st_mode):
                raise BackupError(
                    "Restic repository target must be a real directory.",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )

    def validate_target_exists(self) -> None:
        _check_no_symlink_components(self._path)
        if not os.path.lexists(self._path):
            raise BackupError(
                "Restic repository directory does not exist.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        st = os.lstat(self._path)
        if not stat.S_ISDIR(st.st_mode):
            raise BackupError(
                "Restic repository target must be a real directory.",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )


def _scrub_secret_values(raw: bytes | str, secret_values: Sequence[str]) -> str:
    """Replace transient exact secret values (len >= 4, longest-first) with ``[REDACTED]``."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    candidates = sorted(
        {v for v in secret_values if isinstance(v, str) and len(v) >= 4},
        key=len,
        reverse=True,
    )
    for val in candidates:
        text = text.replace(val, "[REDACTED]")
    return text


def _match_snapshot_id(original_id: str, candidate_id: str) -> bool:
    """Return True if two lowercase hex snapshot IDs match exactly or by 8+ char prefix."""
    orig = original_id.strip().lower()
    cand = candidate_id.strip().lower()
    if len(orig) < 8 or len(cand) < 8:
        return False
    return orig == cand or orig.startswith(cand) or cand.startswith(orig)


def load_s3_credentials_file(
    path: Path,
    *,
    forbidden_roots: Sequence[Path] = (),
) -> dict[str, str]:
    """Validate 0600 custody and strictly parse AWS S3 credentials without shell evaluation."""
    cred_path = Path(os.path.abspath(str(path)))
    try:
        st = os.lstat(cred_path)
    except OSError as exc:
        raise BackupError(
            "S3_CREDENTIALS_MISSING",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        ) from exc
    if not stat.S_ISREG(st.st_mode):
        raise BackupError(
            "S3_CREDENTIALS_NOT_REGULAR",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    if st.st_uid != os.getuid():
        raise BackupError(
            "S3_CREDENTIALS_WRONG_OWNER",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    if (stat.S_IMODE(st.st_mode) & 0o077) != 0:
        raise BackupError(
            "S3_CREDENTIALS_UNSAFE_MODE",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    if st.st_size <= 0:
        raise BackupError(
            "S3_CREDENTIALS_EMPTY",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    if st.st_size > _MAX_S3_CREDS_FILE_BYTES:
        raise BackupError(
            "S3_CREDENTIALS_TOO_LARGE",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )

    cred_real = Path(os.path.realpath(str(cred_path)))
    for forbidden in forbidden_roots:
        forb_real = Path(os.path.realpath(str(forbidden)))
        if _is_within_or_equal(cred_real, forb_real):
            raise BackupError(
                "S3_CREDENTIALS_FORBIDDEN_LOCATION",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(cred_path, flags)
    except OSError as exc:
        raise BackupError(
            "S3_CREDENTIALS_UNREADABLE",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        ) from exc
    try:
        fst = os.fstat(fd)
        if (
            not stat.S_ISREG(fst.st_mode)
            or fst.st_dev != st.st_dev
            or fst.st_ino != st.st_ino
            or fst.st_uid != os.getuid()
            or (stat.S_IMODE(fst.st_mode) & 0o077) != 0
            or fst.st_size <= 0
            or fst.st_size > _MAX_S3_CREDS_FILE_BYTES
        ):
            raise BackupError(
                "S3_CREDENTIALS_CUSTODY_CHANGED",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        raw_bytes = os.read(fd, _MAX_S3_CREDS_FILE_BYTES + 1)
    finally:
        os.close(fd)

    if len(raw_bytes) > _MAX_S3_CREDS_FILE_BYTES or b"\x00" in raw_bytes:
        raise BackupError(
            "S3_CREDENTIALS_INVALID_FORMAT",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BackupError(
            "S3_CREDENTIALS_INVALID_FORMAT",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        ) from exc

    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or line.startswith("export\t") or "=" not in line:
            raise BackupError(
                "S3_CREDENTIALS_INVALID_FORMAT",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        key, raw_val = line.split("=", 1)
        if key != key.strip() or not key or key not in _S3_ALLOWED_CRED_KEYS:
            raise BackupError(
                "S3_CREDENTIALS_INVALID_KEY",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        if key in parsed:
            raise BackupError(
                "S3_CREDENTIALS_DUPLICATE_KEY",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if "\r" in val or "\n" in val or "\x00" in val or "$" in val:
            raise BackupError(
                "S3_CREDENTIALS_INVALID_FORMAT",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        parsed[key] = val

    if not parsed.get("AWS_ACCESS_KEY_ID") or not parsed.get("AWS_SECRET_ACCESS_KEY"):
        raise BackupError(
            "S3_CREDENTIALS_MISSING_REQUIRED_KEYS",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="preflight",
        )
    return parsed


class S3ResticRepository:
    """S3-compatible offsite Restic repository backend (never caches secret values)."""

    backend_name = "s3"

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        prefix: str = "",
        region: str = "us-east-1",
        credentials_file: Path,
        forbidden_key_roots: Sequence[Path] = (),
    ) -> None:
        norm_endpoint = endpoint_url.strip().rstrip("/")
        parsed = urlsplit(norm_endpoint)
        if parsed.scheme.lower() not in ("https", "http") or not parsed.hostname:
            raise BackupError(
                "S3 endpoint URL is invalid.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        self._endpoint_host = parsed.hostname
        self._region = region.strip().lower() or "us-east-1"
        self._credentials_file = Path(os.path.abspath(str(credentials_file)))
        self._forbidden_key_roots = tuple(
            Path(os.path.realpath(str(r))) for r in forbidden_key_roots
        )
        norm_prefix = prefix.strip().strip("/")
        base_uri = f"s3:{norm_endpoint}/{bucket.strip()}"
        self.repository_target = f"{base_uri}/{norm_prefix}" if norm_prefix else base_uri

    @property
    def endpoint_host(self) -> str:
        """Safe hostname-only representation for status views."""
        return self._endpoint_host

    @property
    def region(self) -> str:
        return self._region

    @property
    def credentials_file(self) -> Path:
        return self._credentials_file

    def env_overrides(self) -> dict[str, str]:
        # Credentials are loaded transiently per subprocess call and cleared in finally:.
        return {}

    def load_credentials(self) -> dict[str, str]:
        """Load and validate transient S3 credentials from the 0600 file."""
        return load_s3_credentials_file(
            self._credentials_file,
            forbidden_roots=self._forbidden_key_roots,
        )

    def validate_target_for_init(self) -> None:
        creds = self.load_credentials()
        creds.clear()

    def validate_target_exists(self) -> None:
        creds = self.load_credentials()
        creds.clear()


def _is_within_or_equal(candidate: Path, root: Path) -> bool:
    return candidate == root or candidate.is_relative_to(root)


def _nearest_existing_parent(path: Path) -> Path:
    cur = path
    while not os.path.exists(cur) and cur != cur.parent:
        cur = cur.parent
    return cur


def _default_subprocess_runner(
    argv: list[str],
    *,
    env: dict[str, str],
    timeout_s: int,
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        input=stdin_bytes,
        stdin=subprocess.DEVNULL if stdin_bytes is None else None,
        shell=False,
        capture_output=True,
        timeout=timeout_s,
        env=env,
        check=False,
    )


def _parse_json_lines(raw_stdout: bytes | str) -> list[dict[str, Any]]:
    text = raw_stdout.decode("utf-8", errors="replace") if isinstance(raw_stdout, (bytes, bytearray)) else raw_stdout
    items: list[dict[str, Any]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def validate_tar_stream(
    fileobj: Any,
    *,
    allowed_top_levels: frozenset[str],
) -> tuple[int, int]:
    """Stream-validate a tar archive against tar-slip, symlinks, devices, and undeclared roots.

    Returns ``(files_count, total_bytes)``.
    """
    if not allowed_top_levels:
        raise BackupError(
            "No allowed top-level volume names provided for tar validation.",
            code=AgentErrorCode.VALIDATION_ERROR,
            phase="restore",
        )

    files_count = 0
    total_bytes = 0
    entry_count = 0

    try:
        with tarfile.open(fileobj=fileobj, mode="r|") as tf:
            for member in tf:
                entry_count += 1
                if entry_count > _MAX_TAR_ENTRIES:
                    raise BackupError(
                        "Backup archive exceeds maximum permitted entry count.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )

                raw_name = member.name
                if "\x00" in raw_name or "\\" in raw_name:
                    raise BackupError(
                        "Backup archive contains unsafe path characters.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                if raw_name.startswith("/"):
                    raise BackupError(
                        "Backup archive contains an absolute path entry.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                parts = raw_name.split("/")
                if ".." in parts:
                    raise BackupError(
                        "Backup archive contains parent-directory traversal.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )

                norm_name = posixpath.normpath(raw_name)
                if norm_name in (".", ""):
                    continue
                if norm_name.startswith("/") or norm_name == ".." or norm_name.startswith("../"):
                    raise BackupError(
                        "Backup archive entry escapes root directory.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )

                top_level = norm_name.split("/", 1)[0]
                if top_level not in allowed_top_levels:
                    raise BackupError(
                        f"Backup archive entry targets undeclared volume '{top_level}'.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )

                if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                    raise BackupError(
                        "Backup archive contains forbidden device or FIFO node.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )

                if member.issym() or member.islnk():
                    linkname = member.linkname or ""
                    if "\x00" in linkname or "\\" in linkname or linkname.startswith("/"):
                        raise BackupError(
                            "Backup archive contains unsafe absolute or invalid link target.",
                            code=AgentErrorCode.SECURITY_VIOLATION,
                            phase="restore",
                        )
                    if member.issym():
                        base_dir = posixpath.dirname(norm_name)
                        resolved_target = posixpath.normpath(posixpath.join(base_dir, linkname))
                    else:
                        resolved_target = posixpath.normpath(linkname)
                    if (
                        resolved_target == ".."
                        or resolved_target.startswith("../")
                        or not (
                            resolved_target == top_level
                            or resolved_target.startswith(top_level + "/")
                        )
                    ):
                        raise BackupError(
                            "Backup archive link escapes declared volume boundary.",
                            code=AgentErrorCode.SECURITY_VIOLATION,
                            phase="restore",
                        )

                if member.size < 0:
                    raise BackupError(
                        "Backup archive contains negative entry size.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                if member.isreg():
                    files_count += 1
                    total_bytes += int(member.size)
                    if total_bytes > _MAX_TAR_TOTAL_BYTES:
                        raise BackupError(
                            "Backup archive exceeds maximum permitted uncompressed size.",
                            code=AgentErrorCode.SECURITY_VIOLATION,
                            phase="restore",
                        )
    except BackupError:
        raise
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise BackupError(
            "Backup archive stream is invalid or corrupted.",
            code=AgentErrorCode.SECURITY_VIOLATION,
            phase="restore",
        ) from exc

    return files_count, total_bytes


def _docker_socket_raw_stream(sock_obj: Any) -> Any:
    """Unwrap docker-py attach socket wrapper to obtain a readable binary stream."""
    return getattr(sock_obj, "_sock", sock_obj)


def _safe_shutdown_write(raw_sock: Any) -> None:
    """Send TCP/Unix write-half EOF so ``tar -xf -`` terminates cleanly."""
    shutdown_fn = getattr(raw_sock, "shutdown", None)
    if callable(shutdown_fn):
        try:
            shutdown_fn(socket.SHUT_WR)
        except (OSError, AttributeError):
            pass


def _read_stream_chunk(raw_stream: Any, chunk_size: int) -> bytes:
    chunk = raw_stream.recv(chunk_size) if hasattr(raw_stream, "recv") else raw_stream.read(chunk_size)
    if not chunk:
        return b""
    return bytes(chunk)


def _read_exact_bytes(raw_stream: Any, count: int, pending: bytearray) -> bytes:
    while len(pending) < count:
        chunk = _read_stream_chunk(raw_stream, max(count - len(pending), 1))
        if not chunk:
            break
        pending.extend(chunk)
    take = min(count, len(pending))
    out = bytes(pending[:take])
    del pending[:take]
    return out


def iter_demuxed_docker_stream(raw_stream: Any, *, chunk_size: int = _STREAM_CHUNK_BYTES) -> Iterator[bytes]:
    """Yield stdout payload bytes from either a multiplexed Docker stream or a raw stream.

    Docker non-TTY attach streams frame each packet with an 8-byte header:
    ``[stream_type, 0, 0, 0, size_be32]``. When the first 8 bytes match a valid
    frame header (``stream_type`` in ``{0, 1, 2}``), every frame is demuxed across
    arbitrary chunk boundaries until EOF: ``stream_type == 1`` bytes are yielded and
    ``stream_type`` ``0``/``2`` bytes are safely drained and discarded.
    Otherwise, the peeked bytes and the rest of the stream are yielded untouched.
    """
    pending = bytearray()
    header = _read_exact_bytes(raw_stream, 8, pending)
    if not header:
        return

    is_multiplexed = (
        len(header) == 8
        and header[0] in (0, 1, 2)
        and header[1:4] == b"\x00\x00\x00"
    )
    if not is_multiplexed:
        yield header
        if pending:
            yield bytes(pending)
            pending.clear()
        while True:
            chunk = _read_stream_chunk(raw_stream, chunk_size)
            if not chunk:
                break
            yield chunk
        return

    cur_header = header
    while True:
        stype = cur_header[0]
        if stype not in (0, 1, 2) or cur_header[1:4] != b"\x00\x00\x00":
            raise BackupError(
                "Invalid Docker multiplexed stream frame header.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="backup",
            )
        remaining = int.from_bytes(cur_header[4:8], "big")
        while remaining > 0:
            to_read = min(remaining, chunk_size)
            if pending:
                take = min(to_read, len(pending))
                chunk = bytes(pending[:take])
                del pending[:take]
            else:
                chunk = _read_stream_chunk(raw_stream, to_read)
            if not chunk:
                raise BackupError(
                    "Truncated Docker multiplexed stream frame payload.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="backup",
                )
            remaining -= len(chunk)
            if stype == 1:
                yield chunk

        next_header = _read_exact_bytes(raw_stream, 8, pending)
        if not next_header:
            break
        if len(next_header) < 8:
            raise BackupError(
                "Truncated Docker multiplexed stream frame header.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="backup",
            )
        cur_header = next_header


def _drain_pipe_bounded(pipe: Any, dest: bytearray, max_bytes: int) -> None:
    """Drain a subprocess binary pipe to EOF while capping retained bytes."""
    if pipe is None:
        return
    try:
        while True:
            chunk = pipe.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            remaining = max_bytes - len(dest)
            if remaining > 0:
                dest.extend(chunk[:remaining])
    except (OSError, ValueError):
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def _stream_into_subprocess_popen(
    argv: list[str],
    *,
    env: dict[str, str],
    raw_stream: Any,
    timeout_s: int,
    stdout_cap: int = _MAX_RESTIC_STDOUT_BYTES,
    stderr_cap: int = _MAX_RESTIC_STDERR_BYTES,
    close_stream: Callable[[], None] | None = None,
    phase: str = "backup",
) -> tuple[int, bytes, bytes]:
    """Stream demuxed Docker stdout into ``argv`` stdin with concurrent stdout/stderr draining."""
    proc_obj = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        env=env,
    )
    out_buf = bytearray()
    err_buf = bytearray()
    stdout_thread = threading.Thread(
        target=_drain_pipe_bounded,
        args=(proc_obj.stdout, out_buf, stdout_cap),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_drain_pipe_bounded,
        args=(proc_obj.stderr, err_buf, stderr_cap),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    stream_failed = False
    try:
        assert proc_obj.stdin is not None
        for data in iter_demuxed_docker_stream(raw_stream):
            if not data:
                continue
            try:
                proc_obj.stdin.write(data)
            except (BrokenPipeError, OSError):
                break
    except BaseException:
        stream_failed = True
        raise
    finally:
        if proc_obj.stdin is not None:
            try:
                proc_obj.stdin.close()
            except OSError:
                pass
        if close_stream is not None:
            try:
                close_stream()
            except Exception:
                pass
        if stream_failed:
            try:
                proc_obj.kill()
            except OSError:
                pass
            try:
                proc_obj.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            stdout_thread.join(timeout=2.0)
            stderr_thread.join(timeout=2.0)

    try:
        rc = proc_obj.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        try:
            proc_obj.kill()
        except OSError:
            pass
        try:
            proc_obj.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        stdout_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)
        raise BackupError(
            "Streaming restic subprocess timed out.",
            code=AgentErrorCode.INTERNAL_ERROR,
            phase=phase,
            retryable=True,
        ) from exc

    stdout_thread.join(timeout=5.0)
    stderr_thread.join(timeout=5.0)
    return rc, bytes(out_buf), bytes(err_buf)


def _kill_and_wait(proc_obj: subprocess.Popen[bytes], stderr_thread: threading.Thread | None = None) -> None:
    try:
        proc_obj.kill()
    except OSError:
        pass
    try:
        proc_obj.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc_obj.stdout is not None:
        try:
            proc_obj.stdout.close()
        except Exception:
            pass
    if stderr_thread is not None:
        stderr_thread.join(timeout=2.0)


@dataclass(frozen=True)
class _HookExecResult:
    exit_code: int | None
    timed_out: bool
    output: bytes
    truncated: bool


def _create_extract_helper_container(
    client: Any,
    *,
    image: str,
    command: list[str],
    verified_vols: list[str],
    hardened_kwargs: dict[str, Any],
) -> Any:
    """Create the hardened restore extract helper with ``StdinOnce=True`` on real Docker.

    ``docker-py``'s ``containers.create(stdin_open=True)`` leaves ``StdinOnce: false``,
    causing Docker Engine to keep stdin open after client socket half-close and hanging
    ``tar -xf -`` indefinitely. Setting ``StdinOnce=True`` guarantees clean EOF delivery.
    """
    api = getattr(client, "api", None)
    if (
        api is not None
        and callable(getattr(api, "create_host_config", None))
        and callable(getattr(api, "create_container_config", None))
        and callable(getattr(api, "create_container_from_config", None))
    ):
        host_cfg = api.create_host_config(
            network_mode=hardened_kwargs["network_mode"],
            read_only=hardened_kwargs["read_only"],
            cap_drop=hardened_kwargs["cap_drop"],
            security_opt=hardened_kwargs["security_opt"],
            mem_limit=hardened_kwargs["mem_limit"],
            memswap_limit=hardened_kwargs["memswap_limit"],
            nano_cpus=hardened_kwargs["nano_cpus"],
            pids_limit=hardened_kwargs["pids_limit"],
            tmpfs=hardened_kwargs["tmpfs"],
            binds=[f"{v}:/restore-dst/{v}:rw" for v in verified_vols],
        )
        cfg = api.create_container_config(
            image=image,
            command=command,
            stdin_open=True,
            volumes=[f"/restore-dst/{v}" for v in verified_vols],
            labels=hardened_kwargs["labels"],
            host_config=host_cfg,
        )
        cfg["StdinOnce"] = True
        created = api.create_container_from_config(cfg)
        return client.containers.get(created["Id"])

    return client.containers.create(
        command=command,
        stdin_open=True,
        detach=True,
        **hardened_kwargs,
    )


class BackupManager:
    """Boot-resilient execution-plane Restic backup, hook, retention, and restore manager."""

    def __init__(
        self,
        *,
        backend: BackupRepositoryBackend,
        password_file: Path,
        staging_dir: Path,
        restore_drill_dir: Path,
        config_dir: Path,
        agent_runtime_dir: Path,
        restic_binary: str = "restic",
        helper_image: str = "busybox:1.36",
        hook_timeout_max_s: int = 120,
        hook_output_max_bytes: int = 65_536,
        cmd_timeout_s: int = 1800,
        min_free_bytes: int = 1_073_741_824,
        forbidden_key_roots: Sequence[Path] = (),
        env: str = "production",
        dir_mode: int | None = None,
        file_mode: int | None = None,
        secret_provider: Any | None = None,
        log_redactor: LineLogRedactor | None = None,
        docker_client_factory: Callable[[], Any] | None = None,
        subprocess_runner: Callable[..., Any] | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        disk_usage_fn: Callable[[str], Any] = shutil.disk_usage,
        clock: Callable[[], float] = time.monotonic,
        s3_backend: S3ResticRepository | None = None,
        s3_password_file: Path | None = None,
    ) -> None:
        self._backend = backend
        self._password_file = Path(os.path.abspath(str(password_file)))
        self._s3_backend = s3_backend
        self._s3_password_file = (
            self._password_file
            if s3_password_file is None
            else Path(os.path.abspath(str(s3_password_file)))
        )
        self._staging_dir = Path(os.path.abspath(str(staging_dir)))
        self._restore_drill_dir = Path(os.path.abspath(str(restore_drill_dir)))
        self._config_dir = Path(os.path.abspath(str(config_dir)))
        self._runtime_dir = Path(os.path.abspath(str(agent_runtime_dir)))
        self._restic_binary = restic_binary
        self._helper_image = helper_image
        self._hook_timeout_max_s = hook_timeout_max_s
        self._hook_output_max_bytes = hook_output_max_bytes
        self._cmd_timeout_s = cmd_timeout_s
        self._min_free_bytes = min_free_bytes
        self._forbidden_key_roots = tuple(
            Path(os.path.realpath(str(r))) for r in forbidden_key_roots
        )
        self._env = env
        self._dir_mode = (0o750 if env == "production" else 0o700) if dir_mode is None else dir_mode
        self._file_mode = (0o640 if env == "production" else 0o600) if file_mode is None else file_mode
        self._secret_provider = secret_provider
        self._log_redactor = LineLogRedactor() if log_redactor is None else log_redactor
        self._docker_client_factory = (
            _default_docker_client_factory if docker_client_factory is None else docker_client_factory
        )
        self._runner = _default_subprocess_runner if subprocess_runner is None else subprocess_runner
        self._which_fn = which_fn
        self._disk_usage_fn = disk_usage_fn
        self._clock = clock

    # --- Custody & Environment Helpers ---

    def _probe_restic_binary(self) -> tuple[bool, str | None]:
        resolved = self._which_fn(self._restic_binary)
        if not resolved:
            return False, None
        try:
            proc = self._runner(
                [self._restic_binary, "version"],
                env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")},
                timeout_s=_VERSION_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False, None
        if getattr(proc, "returncode", 1) != 0:
            return False, None
        out = getattr(proc, "stdout", b"")
        text = out.decode("utf-8", errors="replace") if isinstance(out, (bytes, bytearray)) else str(out)
        match = _VERSION_RE.search(text)
        return True, (match.group(1) if match else text.strip()[:32] or None)

    def _verify_password_file_path(self, pw_path: Path) -> Path:
        try:
            st = os.lstat(pw_path)
        except OSError as exc:
            raise BackupError(
                "PASSWORD_FILE_MISSING",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            ) from exc
        if not stat.S_ISREG(st.st_mode):
            raise BackupError(
                "PASSWORD_FILE_NOT_REGULAR",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        if st.st_uid != os.getuid():
            raise BackupError(
                "PASSWORD_FILE_WRONG_OWNER",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        if (stat.S_IMODE(st.st_mode) & 0o077) != 0:
            raise BackupError(
                "PASSWORD_FILE_UNSAFE_MODE",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        if st.st_size <= 0:
            raise BackupError(
                "PASSWORD_FILE_EMPTY",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )

        pw_real = Path(os.path.realpath(str(pw_path)))
        for forbidden in self._forbidden_key_roots:
            if _is_within_or_equal(pw_real, forbidden):
                raise BackupError(
                    "PASSWORD_FILE_FORBIDDEN_LOCATION",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
        return pw_path

    def _verify_password_file(self) -> Path:
        return self._verify_password_file_path(self._password_file)

    def _select_backend(self, repo_backend: str) -> tuple[BackupRepositoryBackend, Path]:
        if repo_backend == "local":
            return self._backend, self._password_file
        if repo_backend == "s3":
            if self._s3_backend is None:
                raise BackupError(
                    "S3 offsite backup backend is not enabled.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="preflight",
                )
            return self._s3_backend, self._s3_password_file
        raise BackupError(
            f"Unsupported repo_backend: {repo_backend!r}.",
            code=AgentErrorCode.VALIDATION_ERROR,
            phase="validation",
        )

    def _build_repo_env(
        self,
        repo_backend: str,
        *,
        include_from_local: bool = False,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Return ``(subprocess_env, transient_creds)``; caller must clear ``transient_creds``."""
        backend, pw_path = self._select_backend(repo_backend)
        verified_pw = self._verify_password_file_path(pw_path)
        cache_dir = self._runtime_dir / "restic-cache"
        env: dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "RESTIC_REPOSITORY": backend.repository_target,
            "RESTIC_PASSWORD_FILE": str(verified_pw),
            "RESTIC_CACHE_DIR": str(cache_dir),
        }
        transient_creds: dict[str, str] = {}
        if repo_backend == "s3":
            assert self._s3_backend is not None
            transient_creds = self._s3_backend.load_credentials()
            env["AWS_ACCESS_KEY_ID"] = transient_creds["AWS_ACCESS_KEY_ID"]
            env["AWS_SECRET_ACCESS_KEY"] = transient_creds["AWS_SECRET_ACCESS_KEY"]
            env["AWS_DEFAULT_REGION"] = (
                transient_creds.get("AWS_DEFAULT_REGION") or self._s3_backend.region
            )
            if transient_creds.get("AWS_SESSION_TOKEN"):
                env["AWS_SESSION_TOKEN"] = transient_creds["AWS_SESSION_TOKEN"]
        else:
            env.update(backend.env_overrides())

        if include_from_local:
            local_pw = self._verify_password_file()
            env["RESTIC_FROM_REPOSITORY"] = self._backend.repository_target
            env["RESTIC_FROM_PASSWORD_FILE"] = str(local_pw)
        return env, transient_creds

    @staticmethod
    def _transient_secret_values(transient_creds: dict[str, str]) -> list[str]:
        return [
            transient_creds[k]
            for k in _S3_SECRET_CRED_KEYS
            if transient_creds.get(k)
        ]

    def _scrub_with_creds(
        self,
        raw: bytes | str,
        transient_creds: dict[str, str],
        *,
        max_bytes: int | None = None,
    ) -> str:
        secrets = self._transient_secret_values(transient_creds)
        pre_scrubbed = _scrub_secret_values(raw, secrets) if secrets else raw
        return self._scrub_excerpt(pre_scrubbed, max_bytes=max_bytes)

    def _restic_env(self) -> dict[str, str]:
        env, _creds = self._build_repo_env("local")
        return env

    def _scrub_excerpt(self, raw: bytes | str, *, max_bytes: int | None = None, exact_pattern: re.Pattern[str] | None = None) -> str:
        limit = self._hook_output_max_bytes if max_bytes is None else max_bytes
        return self._log_redactor.redact_text(
            raw,
            max_bytes=limit,
            exact_pattern=exact_pattern,
            keep_tail=True,
        )

    def _check_free_space(self) -> tuple[bool, int]:
        probe = _nearest_existing_parent(Path(self._backend.repository_target))
        try:
            usage = self._disk_usage_fn(str(probe))
            free_b = int(usage.free)
            return free_b >= self._min_free_bytes, free_b
        except OSError:
            return False, 0

    def _is_repo_initialized(
        self,
        *,
        env: dict[str, str],
        backend: BackupRepositoryBackend | None = None,
    ) -> bool:
        target_backend = self._backend if backend is None else backend
        try:
            target_backend.validate_target_exists()
        except BackupError:
            return False
        try:
            proc = self._runner(
                [self._restic_binary, "cat", "config"],
                env=env,
                timeout_s=_STATUS_TIMEOUT_S,
            )
            return getattr(proc, "returncode", 1) == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _list_repo_snapshots(
        self,
        *,
        env: dict[str, str],
        transient_creds: dict[str, str],
        phase: str = "sync",
    ) -> list[dict[str, Any]]:
        try:
            proc = self._runner(
                [self._restic_binary, "snapshots", "--json"],
                env=env,
                timeout_s=min(self._cmd_timeout_s, 120),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError(
                "Restic snapshots query failed or timed out.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase=phase,
                retryable=True,
            ) from exc
        if getattr(proc, "returncode", 1) != 0:
            err_excerpt = self._scrub_with_creds(
                getattr(proc, "stderr", b""),
                transient_creds,
                max_bytes=4096,
            )
            raise BackupError(
                f"Restic snapshots query failed: {err_excerpt}" if err_excerpt else "Restic snapshots query failed.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase=phase,
            )
        raw_out = getattr(proc, "stdout", b"")
        text = raw_out.decode("utf-8", errors="replace") if isinstance(raw_out, (bytes, bytearray)) else str(raw_out)
        if not text.strip():
            return []
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise BackupError(
                "Restic snapshots query returned invalid JSON.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase=phase,
            ) from exc
        if not isinstance(parsed, list):
            raise BackupError(
                "Restic snapshots query returned invalid JSON.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase=phase,
            )
        return [item for item in parsed if isinstance(item, dict)]

    def _validate_tags(self, tags: Sequence[str]) -> list[str]:
        if len(tags) > _MAX_BACKUP_TAGS:
            raise BackupError(
                f"At most {_MAX_BACKUP_TAGS} backup tags are allowed.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        clean: list[str] = []
        for raw_tag in tags:
            if not isinstance(raw_tag, str) or raw_tag.startswith("-") or not _TAG_RE.fullmatch(raw_tag):
                raise BackupError(
                    "Invalid backup tag format.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )
            clean.append(raw_tag)
        return clean

    # --- Operations ---

    def get_repo_status(self, *, repo_busy: bool = False) -> dict[str, Any]:
        """Probe restic binary, password custody, repo init status, and free disk space."""
        restic_ok, restic_ver = self._probe_restic_binary()
        custody_ok = False
        custody_err: str | None = None
        repo_init = False
        try:
            env = self._restic_env()
            custody_ok = True
        except BackupError as exc:
            custody_err = str(exc)
            env = {}

        if restic_ok and custody_ok:
            repo_init = self._is_repo_initialized(env=env)

        free_ok, free_bytes = self._check_free_space()
        offsite_status: dict[str, Any] = {
            "enabled": False,
            "credentials_custody_ok": False,
            "credentials_custody_error": None,
            "repo_initialized": False,
            "endpoint_host": None,
        }
        if self._s3_backend is not None:
            offsite_status["enabled"] = True
            offsite_status["endpoint_host"] = self._s3_backend.endpoint_host
            s3_creds: dict[str, str] = {}
            try:
                s3_env, s3_creds = self._build_repo_env("s3")
                offsite_status["credentials_custody_ok"] = True
                if restic_ok:
                    offsite_status["repo_initialized"] = self._is_repo_initialized(
                        env=s3_env,
                        backend=self._s3_backend,
                    )
            except BackupError as exc:
                offsite_status["credentials_custody_error"] = self._scrub_with_creds(
                    str(exc),
                    s3_creds,
                    max_bytes=256,
                )
            finally:
                s3_creds.clear()

        return {
            "backend": self._backend.backend_name,
            "restic_available": restic_ok,
            "restic_version": restic_ver,
            "password_custody_ok": custody_ok,
            "password_custody_error": custody_err,
            "repo_initialized": repo_init,
            "repo_busy": bool(repo_busy),
            "free_bytes_ok": free_ok,
            "free_bytes": free_bytes,
            "offsite": offsite_status,
        }

    def init_repo(
        self,
        *,
        confirm_init: bool,
        repo_backend: str = "local",
    ) -> dict[str, Any]:
        """Initialize the local or S3 Restic repository idempotently under strict custody checks."""
        if confirm_init is not True:
            raise BackupError(
                "Repository initialization requires confirm_init=True.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        restic_ok, restic_ver = self._probe_restic_binary()
        if not restic_ok:
            raise BackupError(
                "Restic binary is unavailable on this host.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="preflight",
                retryable=True,
            )

        if repo_backend == "s3":
            target_backend, _pw = self._select_backend("s3")
            local_env = self._restic_env()
            if not self._is_repo_initialized(env=local_env, backend=self._backend):
                raise BackupError(
                    "Local Restic repository must be initialized before initializing S3 offsite repo.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="preflight",
                )
            s3_creds: dict[str, str] = {}
            try:
                env, s3_creds = self._build_repo_env("s3", include_from_local=True)
                target_backend.validate_target_for_init()
                if self._is_repo_initialized(env=env, backend=target_backend):
                    return {
                        "backend": "s3",
                        "initialized": True,
                        "already_initialized": True,
                        "restic_version": restic_ver,
                    }
                try:
                    proc = self._runner(
                        [
                            self._restic_binary,
                            "init",
                            "--from-repo",
                            self._backend.repository_target,
                            "--from-password-file",
                            str(self._verify_password_file()),
                            "--copy-chunker-params",
                        ],
                        env=env,
                        timeout_s=60,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise BackupError(
                        "S3 Restic repository initialization failed or timed out.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="init",
                        retryable=True,
                    ) from exc
                if getattr(proc, "returncode", 1) != 0:
                    err_excerpt = self._scrub_with_creds(
                        getattr(proc, "stderr", b"") or getattr(proc, "stdout", b""),
                        s3_creds,
                        max_bytes=4096,
                    )
                    raise BackupError(
                        f"S3 Restic repository initialization failed: {err_excerpt}"
                        if err_excerpt
                        else "S3 Restic repository initialization failed.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="init",
                    )
                return {
                    "backend": "s3",
                    "initialized": True,
                    "already_initialized": False,
                    "restic_version": restic_ver,
                }
            finally:
                s3_creds.clear()

        if repo_backend != "local":
            raise BackupError(
                f"Unsupported repo_backend: {repo_backend!r}.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )

        env = self._restic_env()
        self._backend.validate_target_for_init()

        repo_path = Path(self._backend.repository_target)
        if os.path.lexists(repo_path):
            entries = list(os.scandir(repo_path))
            if entries:
                if self._is_repo_initialized(env=env):
                    return {
                        "backend": self._backend.backend_name,
                        "initialized": True,
                        "already_initialized": True,
                        "restic_version": restic_ver,
                    }
                raise BackupError(
                    "Refusing to initialize Restic over a non-empty unknown directory.",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
        else:
            os.makedirs(repo_path, mode=0o700, exist_ok=True)
            os.chmod(repo_path, 0o700)

        try:
            proc = self._runner(
                [self._restic_binary, "init"],
                env=env,
                timeout_s=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError(
                "Restic repository initialization failed or timed out.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="init",
                retryable=True,
            ) from exc

        if getattr(proc, "returncode", 1) != 0:
            raise BackupError(
                "Restic repository initialization failed.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="init",
            )
        os.chmod(repo_path, 0o700)
        return {
            "backend": self._backend.backend_name,
            "initialized": True,
            "already_initialized": False,
            "restic_version": restic_ver,
        }

    def sync_backup_offsite(
        self,
        *,
        snapshot_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Copy local Restic snapshots to S3 via ``restic copy`` with exact secret redaction."""
        started = self._clock()
        clean_ids: list[str] | None = None
        if snapshot_ids is not None:
            if len(snapshot_ids) > _MAX_SYNC_SNAPSHOTS:
                raise BackupError(
                    f"At most {_MAX_SYNC_SNAPSHOTS} snapshot IDs may be copied per sync.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )
            clean_ids = []
            for raw_id in snapshot_ids:
                if (
                    not isinstance(raw_id, str)
                    or raw_id.startswith("-")
                    or not _SNAPSHOT_ID_RE.fullmatch(raw_id)
                ):
                    raise BackupError(
                        "Invalid snapshot_id format for offsite copy.",
                        code=AgentErrorCode.VALIDATION_ERROR,
                        phase="validation",
                    )
                if raw_id not in clean_ids:
                    clean_ids.append(raw_id)

        restic_ok, _ver = self._probe_restic_binary()
        if not restic_ok:
            raise BackupError(
                "Restic binary is unavailable on this host.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="preflight",
                retryable=True,
            )
        target_backend, _pw = self._select_backend("s3")
        local_env = self._restic_env()
        if not self._is_repo_initialized(env=local_env, backend=self._backend):
            raise BackupError(
                "Local Restic repository is not initialized.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )

        s3_creds: dict[str, str] = {}
        try:
            s3_env, s3_creds = self._build_repo_env("s3", include_from_local=True)
            target_backend.validate_target_exists()
            if not self._is_repo_initialized(env=s3_env, backend=target_backend):
                raise BackupError(
                    "S3 offsite Restic repository is not initialized.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="preflight",
                )

            candidate_local_ids = clean_ids
            if candidate_local_ids is None:
                local_snaps = self._list_repo_snapshots(
                    env=local_env,
                    transient_creds={},
                    phase="sync",
                )
                candidate_local_ids = [
                    str(s.get("id") or "")
                    for s in local_snaps
                    if isinstance(s.get("id"), str) and s.get("id")
                ]

            before_snaps = self._list_repo_snapshots(
                env=s3_env,
                transient_creds=s3_creds,
                phase="sync",
            )
            before_ids = {
                str(s.get("id") or s.get("short_id"))
                for s in before_snaps
                if s.get("id") or s.get("short_id")
            }
            before_originals = [
                str(s.get("original"))
                for s in before_snaps
                if isinstance(s.get("original"), str) and s.get("original")
            ]

            copy_argv = [
                self._restic_binary,
                "copy",
                "--from-repo",
                self._backend.repository_target,
                "--from-password-file",
                str(self._verify_password_file()),
            ]
            if clean_ids:
                copy_argv.extend(clean_ids)

            try:
                proc = self._runner(
                    copy_argv,
                    env=s3_env,
                    timeout_s=self._cmd_timeout_s,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BackupError(
                    "Offsite restic copy failed or timed out.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="sync",
                    retryable=True,
                ) from exc

            raw_out = getattr(proc, "stdout", b"")
            raw_err = getattr(proc, "stderr", b"")
            scrubbed_out = self._scrub_with_creds(raw_out, s3_creds, max_bytes=16_384)
            scrubbed_err = self._scrub_with_creds(raw_err, s3_creds, max_bytes=4096)

            if getattr(proc, "returncode", 1) != 0:
                detail = scrubbed_err or scrubbed_out
                raise BackupError(
                    f"Offsite restic copy failed: {detail}" if detail else "Offsite restic copy failed.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="sync",
                )

            after_snaps = self._list_repo_snapshots(
                env=s3_env,
                transient_creds=s3_creds,
                phase="sync",
            )
            copied: list[dict[str, str]] = []
            for snap in after_snaps:
                tgt_id = str(snap.get("id") or snap.get("short_id") or "")
                if not tgt_id or tgt_id in before_ids:
                    continue
                orig_raw = str(snap.get("original") or "")
                matched_src = orig_raw
                if candidate_local_ids and orig_raw:
                    for cid in candidate_local_ids:
                        if _match_snapshot_id(orig_raw, cid):
                            matched_src = cid
                            break
                if matched_src:
                    copied.append(
                        {
                            "source_snapshot_id": matched_src,
                            "target_snapshot_id": tgt_id,
                        }
                    )

            copied_sources = [pair["source_snapshot_id"] for pair in copied]
            skipped_count = 0
            for cid in candidate_local_ids:
                already_present = any(_match_snapshot_id(orig, cid) for orig in before_originals)
                just_copied = any(_match_snapshot_id(cs, cid) for cs in copied_sources)
                if already_present and not just_copied:
                    skipped_count += 1

            return {
                "copied": copied,
                "copied_count": len(copied),
                "skipped_count": skipped_count,
                "duration_ms": int((self._clock() - started) * 1000),
                "output_excerpt": scrubbed_out,
            }
        finally:
            s3_creds.clear()

    def run_pre_backup_hook(
        self,
        *,
        app_id: str,
        service: str,
        executable: str,
        args: Sequence[str],
        timeout_s: int,
        working_dir: str | None = None,
        backup_volume_mount_paths: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Execute a re-validated Tier-1 pre_backup_hook inside the single target container."""
        try:
            hook = validate_pre_backup_hook(
                service=service,
                executable=executable,
                args=args,
                timeout_s=timeout_s,
                working_dir=working_dir,
                backup_volume_mount_paths=backup_volume_mount_paths,
                max_timeout_s=self._hook_timeout_max_s,
            )
        except HookValidationError as exc:
            raise BackupError(
                str(exc),
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="hook",
            ) from exc

        exact_pattern: re.Pattern[str] | None = None
        if self._secret_provider is not None:
            getter = getattr(self._secret_provider, "get_secret_redaction_pattern", None)
            if callable(getter):
                try:
                    exact_pattern = getter(app_id)
                except (SopsUnavailableError, SopsOperationError) as exc:
                    raise BackupError(
                        str(exc),
                        code=AgentErrorCode.SOPS_UNAVAILABLE,
                        phase="secrets",
                        retryable=isinstance(exc, SopsUnavailableError),
                    ) from exc

        client: Any = None
        started = self._clock()
        try:
            client = self._docker_client_factory()
            matches = list(
                client.containers.list(
                    all=False,
                    filters={
                        "label": [
                            f"{LABEL_MANAGED}=true",
                            f"{LABEL_APP_ID}={app_id}",
                            f"{LABEL_COMPOSE_SERVICE}={hook.service}",
                        ]
                    },
                )
                or []
            )
            if len(matches) != 1:
                raise BackupError(
                    f"Expected exactly 1 running container for '{app_id}/{hook.service}', found {len(matches)}.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="hook",
                )
            container = matches[0]
            api = client.api
            exec_obj = api.exec_create(
                container.id,
                cmd=[hook.executable, *hook.args],
                workdir=hook.working_dir,
                stdout=True,
                stderr=True,
                tty=False,
            )
            exec_id = exec_obj["Id"]

            buf = bytearray()
            truncated = [False]
            done_ev = threading.Event()
            stream_holder: list[Any] = []
            stream_lock = threading.Lock()
            exec_exc: list[BaseException] = []

            def _run_exec() -> None:
                stream: Any = None
                try:
                    stream = api.exec_start(exec_id, stream=True, demux=True)
                    with stream_lock:
                        stream_holder.append(stream)
                    for item in stream:
                        if done_ev.is_set():
                            break
                        chunks = item if isinstance(item, tuple) else (item,)
                        for chunk in chunks:
                            if not chunk:
                                continue
                            remaining = self._hook_output_max_bytes - len(buf)
                            if remaining <= 0:
                                truncated[0] = True
                                continue
                            if len(chunk) > remaining:
                                buf.extend(chunk[:remaining])
                                truncated[0] = True
                            else:
                                buf.extend(chunk)
                except BaseException as exc:
                    exec_exc.append(exc)
                finally:
                    if stream is not None:
                        close_fn = getattr(stream, "close", None)
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass
                    done_ev.set()

            worker = threading.Thread(target=_run_exec, name=f"hook-exec-{app_id}", daemon=True)
            worker.start()
            finished = done_ev.wait(timeout=hook.timeout_s)
            timed_out = not finished
            if timed_out:
                done_ev.set()
                with stream_lock:
                    for s in stream_holder:
                        close_fn = getattr(s, "close", None)
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass
                worker.join(timeout=1.0)
                exit_code = None
            else:
                worker.join(timeout=1.0)
                if exec_exc:
                    raise BackupError(
                        "Pre-backup hook execution failed.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="hook",
                    ) from exec_exc[0]
                insp = api.exec_inspect(exec_id)
                raw_ec = insp.get("ExitCode") if isinstance(insp, dict) else None
                exit_code = raw_ec if isinstance(raw_ec, int) and not isinstance(raw_ec, bool) else None

            duration_ms = int((self._clock() - started) * 1000)
            excerpt = self._scrub_excerpt(
                bytes(buf),
                max_bytes=self._hook_output_max_bytes,
                exact_pattern=exact_pattern,
            )
            return {
                "executed": True,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "duration_ms": duration_ms,
                "output_excerpt": excerpt,
                "output_truncated": truncated[0],
            }
        except BackupError:
            raise
        except Exception as exc:
            if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                raise BackupError(
                    "Docker daemon is unavailable for pre-backup hook execution.",
                    code=AgentErrorCode.DOCKER_UNAVAILABLE,
                    phase="hook",
                    retryable=True,
                ) from exc
            raise
        finally:
            if client is not None:
                _safe_close(client)

    def _collect_layer1_targets(self, staging_subdir: str) -> tuple[list[str], list[str]]:
        if not _SAFE_SEGMENT_RE.fullmatch(staging_subdir):
            raise BackupError(
                "Invalid staging_subdir identifier.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        if not os.path.lexists(self._staging_dir):
            raise BackupError(
                "Backup staging directory does not exist.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        staging_st = os.lstat(self._staging_dir)
        if not stat.S_ISDIR(staging_st.st_mode):
            raise BackupError(
                "Backup staging directory must not be a symlink.",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        staging_real = Path(os.path.realpath(str(self._staging_dir)))
        staged_dir = self._staging_dir / staging_subdir
        if not os.path.lexists(staged_dir):
            raise BackupError(
                "Staged Layer 1 backup directory does not exist.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="preflight",
            )
        staged_st = os.lstat(staged_dir)
        if not stat.S_ISDIR(staged_st.st_mode):
            raise BackupError(
                "Staged Layer 1 directory must be a regular directory (not a symlink).",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )
        staged_real = Path(os.path.realpath(str(staged_dir)))
        if not staged_real.is_relative_to(staging_real):
            raise BackupError(
                "Staged Layer 1 directory escapes staging root.",
                code=AgentErrorCode.SECURITY_VIOLATION,
                phase="preflight",
            )

        targets: list[str] = []
        labels: list[str] = []
        for req_name in ("hub.db", "manifest.json"):
            fpath = staged_dir / req_name
            if not os.path.lexists(fpath):
                raise BackupError(
                    f"Missing required staged Layer 1 file: {req_name}.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="preflight",
                )
            fst = os.lstat(fpath)
            if not stat.S_ISREG(fst.st_mode):
                raise BackupError(
                    f"Staged Layer 1 file '{req_name}' must be a regular file (not a symlink).",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
            freal = Path(os.path.realpath(str(fpath)))
            if not freal.is_relative_to(staged_real):
                raise BackupError(
                    f"Staged Layer 1 file '{req_name}' escapes staging directory.",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
            targets.append(str(fpath))
            labels.append(f"staged/{req_name}")

        # Allowlisted config/ targets: config/caddy/ (excluding staging/) + config/secrets/*.enc.yaml.
        if os.path.lexists(self._config_dir):
            _check_no_symlink_components(self._config_dir)
        caddy_dir = self._config_dir / "caddy"
        if os.path.lexists(caddy_dir) and stat.S_ISDIR(os.lstat(caddy_dir).st_mode):
            caddy_staging = caddy_dir / "staging"
            for root, dirs, files in os.walk(caddy_dir, followlinks=False):
                root_path = Path(root)
                dirs[:] = [
                    d
                    for d in sorted(dirs)
                    if (root_path / d) != caddy_staging
                    and not stat.S_ISLNK(os.lstat(root_path / d).st_mode)
                ]
                for fname in sorted(files):
                    fp = root_path / fname
                    st = os.lstat(fp)
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        continue
                    targets.append(str(fp))
                    labels.append(f"config/{fp.relative_to(self._config_dir).as_posix()}")

        secrets_dir = self._config_dir / "secrets"
        if os.path.lexists(secrets_dir) and stat.S_ISDIR(os.lstat(secrets_dir).st_mode):
            for fname in sorted(os.listdir(secrets_dir)):
                if not fname.endswith(".enc.yaml"):
                    continue
                fp = secrets_dir / fname
                st = os.lstat(fp)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                targets.append(str(fp))
                labels.append(f"config/secrets/{fname}")

        return targets, labels

    def _verify_app_volumes(self, client: Any, app_id: str, volume_names: Sequence[str]) -> list[str]:
        if not volume_names:
            raise BackupError(
                "At least one managed volume is required.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        verified: list[str] = []
        for vol_name in sorted(set(volume_names)):
            candidates = (vol_name,) if vol_name.startswith(f"hub-{app_id}_") else (vol_name, f"hub-{app_id}_{vol_name}")
            vol: Any = None
            resolved_name = vol_name
            for cand in candidates:
                try:
                    vol = client.volumes.get(cand)
                    resolved_name = cand
                    break
                except Exception as exc:
                    if _is_docker_not_found(exc):
                        continue
                    raise
            if vol is None:
                raise BackupError(
                    f"Declared Docker volume '{vol_name}' does not exist.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="preflight",
                )
            attrs = getattr(vol, "attrs", None) if isinstance(getattr(vol, "attrs", None), dict) else {}
            driver = str(attrs.get("Driver") or "").lower()
            labels = attrs.get("Labels") if isinstance(attrs.get("Labels"), dict) else {}
            if driver != "local":
                raise BackupError(
                    f"Volume '{resolved_name}' uses unsupported driver '{driver}'.",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
            if labels.get(LABEL_MANAGED) != "true" or labels.get(LABEL_APP_ID) != app_id:
                raise BackupError(
                    f"Volume '{resolved_name}' is not labeled for app '{app_id}'.",
                    code=AgentErrorCode.SECURITY_VIOLATION,
                    phase="preflight",
                )
            if resolved_name != vol_name:
                compose_vol = labels.get("com.docker.compose.volume")
                if compose_vol is not None and compose_vol != vol_name:
                    raise BackupError(
                        f"Volume '{resolved_name}' compose volume label does not match '{vol_name}'.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="preflight",
                    )
            verified.append(resolved_name)
        return verified

    def _extract_backup_summary(self, raw_stdout: bytes | str) -> tuple[str, int, int]:
        for obj in _parse_json_lines(raw_stdout):
            if obj.get("message_type") == "summary":
                snap = str(obj.get("snapshot_id") or "")
                size_b = int(obj.get("total_bytes_processed") or 0)
                files_n = int(obj.get("total_files_processed") or 0)
                if snap:
                    return snap, max(0, size_b), max(0, files_n)
        raise BackupError(
            "Restic backup completed without returning a snapshot summary.",
            code=AgentErrorCode.INTERNAL_ERROR,
            phase="backup",
        )

    def run_backup(
        self,
        *,
        backup_id: str,
        layer: str,
        app_id: str | None = None,
        staging_subdir: str | None = None,
        volumes: Sequence[str] = (),
        tags: Sequence[str] = (),
        consistency_mode: str = "volume_only",
    ) -> dict[str, Any]:
        """Execute a Layer 1 or Layer 2 backup into the configured local Restic repository."""
        started = self._clock()
        restic_ok, _ver = self._probe_restic_binary()
        if not restic_ok:
            raise BackupError(
                "Restic binary is unavailable on this host.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="preflight",
                retryable=True,
            )
        env = self._restic_env()
        self._backend.validate_target_exists()
        free_ok, _free_b = self._check_free_space()
        if not free_ok:
            raise BackupError(
                "Insufficient free disk space for backup operation.",
                code=AgentErrorCode.INTERNAL_ERROR,
                phase="preflight",
                retryable=True,
            )
        clean_tags = self._validate_tags(tags)
        tag_args: list[str] = []
        for t in clean_tags:
            tag_args.extend(["--tag", t])

        if layer == "layer1":
            if not staging_subdir:
                raise BackupError(
                    "staging_subdir is required for Layer 1 backups.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )
            targets, included_labels = self._collect_layer1_targets(staging_subdir)
            argv = [self._restic_binary, "backup", "--json", *tag_args]
            for pat in _LAYER1_EXCLUDES:
                argv.extend(["--exclude", pat])
            argv.extend(targets)
            try:
                proc = self._runner(argv, env=env, timeout_s=self._cmd_timeout_s)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BackupError(
                    "Layer 1 restic backup failed or timed out.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="backup",
                    retryable=True,
                ) from exc
            if getattr(proc, "returncode", 1) != 0:
                raise BackupError(
                    "Layer 1 restic backup failed.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="backup",
                )
            snap_id, size_b, files_n = self._extract_backup_summary(getattr(proc, "stdout", b""))
            return {
                "snapshot_id": snap_id,
                "repo_backend": self._backend.backend_name,
                "size_bytes": size_b,
                "files_count": files_n,
                "duration_ms": int((self._clock() - started) * 1000),
                "included_targets": included_labels,
                "consistency_mode": consistency_mode,
            }

        if layer == "layer2":
            if not app_id:
                raise BackupError(
                    "app_id is required for Layer 2 backups.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )
            client: Any = None
            helper: Any = None
            try:
                client = self._docker_client_factory()
                verified_vols = self._verify_app_volumes(client, app_id, volumes)
                binds = {v: {"bind": f"/backup-src/{v}", "mode": "ro"} for v in verified_vols}
                helper = client.containers.create(
                    image=self._helper_image,
                    command=["tar", "-cf", "-", "-C", "/backup-src", *verified_vols],
                    network_mode="none",
                    read_only=True,
                    cap_drop=["ALL"],
                    security_opt=["no-new-privileges:true"],
                    mem_limit="128m",
                    memswap_limit="128m",
                    nano_cpus=1_000_000_000,
                    pids_limit=64,
                    tmpfs={"/backup-src": "ro,size=1m,noexec,nosuid,nodev"},
                    volumes=binds,
                    labels={
                        "lovshik.hub.ephemeral_backup": "true",
                        LABEL_APP_ID: app_id,
                        "lovshik.hub.backup_id": backup_id,
                    },
                    detach=True,
                )
                restic_argv = [
                    self._restic_binary,
                    "backup",
                    "--json",
                    "--stdin",
                    "--stdin-filename",
                    f"volumes/{app_id}.tar",
                    *tag_args,
                ]
                sock = helper.attach_socket(params={"stdout": 1, "stderr": 0, "stream": 1})
                helper.start()
                raw_stream = _docker_socket_raw_stream(sock)
                if self._runner is _default_subprocess_runner:
                    # Stream directly from Docker helper stdout into restic stdin with concurrent
                    # stdout/stderr pipe draining to prevent deadlocks (zero disk/RAM copy).
                    restic_rc, r_stdout, _r_stderr = _stream_into_subprocess_popen(
                        restic_argv,
                        env=env,
                        raw_stream=raw_stream,
                        timeout_s=self._cmd_timeout_s,
                        close_stream=lambda: sock.close(),
                        phase="backup",
                    )
                    wait_res = helper.wait(timeout=min(self._cmd_timeout_s, 300))
                    helper_rc = wait_res.get("StatusCode", 1) if isinstance(wait_res, dict) else 1
                    if helper_rc != 0:
                        raise BackupError(
                            "Ephemeral backup helper exited with non-zero status.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="backup",
                        )
                    if restic_rc != 0:
                        raise BackupError(
                            "Layer 2 restic stdin backup failed.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="backup",
                        )
                    restic_stdout: bytes | str = r_stdout
                else:
                    tar_buf = io.BytesIO()
                    try:
                        for chunk in iter_demuxed_docker_stream(raw_stream):
                            tar_buf.write(chunk)
                    finally:
                        try:
                            sock.close()
                        except Exception:
                            pass
                    wait_res = helper.wait(timeout=min(self._cmd_timeout_s, 300))
                    helper_rc = wait_res.get("StatusCode", 1) if isinstance(wait_res, dict) else 1
                    if helper_rc != 0:
                        raise BackupError(
                            "Ephemeral backup helper exited with non-zero status.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="backup",
                        )
                    tar_bytes = tar_buf.getvalue()
                    proc = self._runner(
                        restic_argv,
                        env=env,
                        timeout_s=self._cmd_timeout_s,
                        stdin_bytes=tar_bytes,
                    )
                    if getattr(proc, "returncode", 1) != 0:
                        raise BackupError(
                            "Layer 2 restic stdin backup failed.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="backup",
                        )
                    restic_stdout = getattr(proc, "stdout", b"")

                snap_id, size_b, files_n = self._extract_backup_summary(restic_stdout)
                return {
                    "snapshot_id": snap_id,
                    "repo_backend": self._backend.backend_name,
                    "size_bytes": size_b,
                    "files_count": files_n,
                    "duration_ms": int((self._clock() - started) * 1000),
                    "included_targets": [f"volume:{v}" for v in verified_vols],
                    "consistency_mode": consistency_mode,
                }
            except BackupError:
                raise
            except Exception as exc:
                if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                    raise BackupError(
                        "Docker daemon is unavailable for Layer 2 backup.",
                        code=AgentErrorCode.DOCKER_UNAVAILABLE,
                        phase="backup",
                        retryable=True,
                    ) from exc
                raise
            finally:
                if helper is not None:
                    try:
                        helper.remove(force=True)
                    except Exception:
                        pass
                if client is not None:
                    _safe_close(client)

        raise BackupError(
            f"Unsupported backup layer: {layer!r}.",
            code=AgentErrorCode.VALIDATION_ERROR,
            phase="validation",
        )

    def prune_backups(
        self,
        *,
        keep_last: int,
        keep_daily: int,
        keep_weekly: int,
        keep_monthly: int,
        dry_run: bool = True,
        confirm_prune: bool = False,
        tags: Sequence[str] = (),
        repo_backend: str = "local",
    ) -> dict[str, Any]:
        """Run ``restic forget`` retention with optional ``--prune``."""
        if not dry_run and confirm_prune is not True:
            raise BackupError(
                "Destructive prune requires confirm_prune=True.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        if keep_last < 1 or keep_daily < 0 or keep_weekly < 0 or keep_monthly < 0:
            raise BackupError(
                "Invalid retention policy counts.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        backend, _pw = self._select_backend(repo_backend)
        transient_creds: dict[str, str] = {}
        try:
            env, transient_creds = self._build_repo_env(repo_backend)
            backend.validate_target_exists()
            argv = [
                self._restic_binary,
                "forget",
                "--json",
                "--group-by",
                "tags",
                "--keep-last",
                str(keep_last),
                "--keep-daily",
                str(keep_daily),
                "--keep-weekly",
                str(keep_weekly),
                "--keep-monthly",
                str(keep_monthly),
                "--dry-run" if dry_run else "--prune",
            ]
            for t in self._validate_tags(tags):
                argv.extend(["--tag", t])
            try:
                proc = self._runner(argv, env=env, timeout_s=min(self._cmd_timeout_s, 600))
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BackupError(
                    "Restic forget/prune failed or timed out.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="prune",
                ) from exc
            raw_out = getattr(proc, "stdout", b"")
            raw_err = getattr(proc, "stderr", b"")
            if getattr(proc, "returncode", 1) != 0:
                detail = self._scrub_with_creds(raw_err or raw_out, transient_creds, max_bytes=4096)
                raise BackupError(
                    f"Restic forget/prune command failed: {detail}"
                    if (repo_backend == "s3" and detail)
                    else "Restic forget/prune command failed.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="prune",
                )
            pruned_ids: list[str] = []
            kept_count = 0
            try:
                parsed = json.loads(
                    raw_out.decode("utf-8", errors="replace")
                    if isinstance(raw_out, (bytes, bytearray))
                    else str(raw_out)
                )
                groups = parsed if isinstance(parsed, list) else []
                for grp in groups:
                    if not isinstance(grp, dict):
                        continue
                    kept_count += len(grp.get("keep") or [])
                    for rem in grp.get("remove") or []:
                        if isinstance(rem, dict) and rem.get("id"):
                            pruned_ids.append(str(rem["id"]))
            except ValueError:
                pass
            return {
                "dry_run": bool(dry_run),
                "pruned_snapshot_ids": pruned_ids,
                "kept_count": kept_count,
                "removed_count": len(pruned_ids),
                "output_excerpt": self._scrub_with_creds(raw_out, transient_creds, max_bytes=16_384),
            }
        finally:
            transient_creds.clear()

    def check_repo(
        self,
        *,
        read_data_subset: str = "none",
        repo_backend: str = "local",
    ) -> dict[str, Any]:
        """Run ``restic check --json`` with optional data subset verification."""
        if read_data_subset not in ("none", "5%", "10%", "all"):
            raise BackupError(
                "read_data_subset must be one of 'none', '5%', '10%', or 'all'.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        backend, _pw = self._select_backend(repo_backend)
        transient_creds: dict[str, str] = {}
        try:
            env, transient_creds = self._build_repo_env(repo_backend)
            backend.validate_target_exists()
            argv = [self._restic_binary, "check", "--json"]
            if read_data_subset == "all":
                argv.append("--read-data")
            elif read_data_subset in ("5%", "10%"):
                argv.append(f"--read-data-subset={read_data_subset}")
            try:
                proc = self._runner(argv, env=env, timeout_s=min(self._cmd_timeout_s, 600))
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BackupError(
                    "Restic check failed or timed out.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="check",
                ) from exc
            raw_out = getattr(proc, "stdout", b"")
            raw_err = getattr(proc, "stderr", b"")
            errors_found = getattr(proc, "returncode", 1) != 0
            excerpt_src = raw_out if raw_out else raw_err
            return {
                "ok": not errors_found,
                "read_data_subset": read_data_subset,
                "errors_found": errors_found,
                "summary_excerpt": self._scrub_with_creds(excerpt_src, transient_creds, max_bytes=16_384),
            }
        finally:
            transient_creds.clear()

    def _apply_safe_restore_modes(
        self,
        target_dir: Path,
        *,
        dir_mode: int | None = None,
        file_mode: int | None = None,
    ) -> tuple[bool, bool, int, int, int, dict[str, str]]:
        effective_dir_mode = self._dir_mode if dir_mode is None else dir_mode
        effective_file_mode = self._file_mode if file_mode is None else file_mode
        target_real = Path(os.path.realpath(str(target_dir)))
        hub_db_present = False
        manifest_present = False
        enc_yaml_count = 0
        total_files = 0
        total_bytes = 0
        checksums: dict[str, str] = {}

        os.chmod(target_dir, effective_dir_mode)
        for root, dirs, files in os.walk(target_dir, followlinks=False):
            root_path = Path(root)
            for d in dirs:
                dp = root_path / d
                dst = os.lstat(dp)
                if stat.S_ISLNK(dst.st_mode):
                    raise BackupError(
                        "Restored archive contains unexpected symlink directory.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                os.chmod(dp, effective_dir_mode)
            for f in files:
                fp = root_path / f
                fst = os.lstat(fp)
                if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
                    raise BackupError(
                        "Restored archive contains unsafe non-regular file.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                freal = Path(os.path.realpath(str(fp)))
                if not freal.is_relative_to(target_real):
                    raise BackupError(
                        "Restored file escapes target directory.",
                        code=AgentErrorCode.SECURITY_VIOLATION,
                        phase="restore",
                    )
                os.chmod(fp, effective_file_mode)
                rel = fp.relative_to(target_dir).as_posix()
                total_files += 1
                total_bytes += int(fst.st_size)
                if f == "hub.db":
                    hub_db_present = True
                elif f == "manifest.json":
                    manifest_present = True
                elif f.endswith(".enc.yaml"):
                    enc_yaml_count += 1
                h = hashlib.sha256()
                with open(fp, "rb") as handle:
                    while True:
                        chunk = handle.read(65_536)
                        if not chunk:
                            break
                        h.update(chunk)
                checksums[rel] = h.hexdigest()

        return hub_db_present, manifest_present, enc_yaml_count, total_files, total_bytes, checksums

    def restore_backup(
        self,
        *,
        restore_job_id: str,
        snapshot_id: str,
        target_layer: str,
        mode: str,
        app_id: str | None = None,
        target_volumes: Sequence[str] = (),
        repo_backend: str = "local",
    ) -> dict[str, Any]:
        """Restore a Layer 1/2 snapshot in drill, stage, or live mode with strict safety checks."""
        if not _SAFE_SEGMENT_RE.fullmatch(restore_job_id):
            raise BackupError(
                "Invalid restore_job_id identifier.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise BackupError(
                "Invalid restic snapshot_id format.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )
        if (target_layer == "layer1" and mode == "live") or (target_layer == "layer2" and mode == "stage"):
            raise BackupError(
                f"Restore combination ({target_layer}, {mode}) is forbidden.",
                code=AgentErrorCode.VALIDATION_ERROR,
                phase="validation",
            )

        backend, _pw = self._select_backend(repo_backend)
        transient_creds: dict[str, str] = {}
        try:
            env, transient_creds = self._build_repo_env(repo_backend)
            backend.validate_target_exists()
            return self._restore_backup_with_env(
                env=env,
                transient_creds=transient_creds,
                repo_backend=repo_backend,
                restore_job_id=restore_job_id,
                snapshot_id=snapshot_id,
                target_layer=target_layer,
                mode=mode,
                app_id=app_id,
                target_volumes=target_volumes,
            )
        finally:
            transient_creds.clear()

    def _restore_backup_with_env(
        self,
        *,
        env: dict[str, str],
        transient_creds: dict[str, str],
        repo_backend: str,
        restore_job_id: str,
        snapshot_id: str,
        target_layer: str,
        mode: str,
        app_id: str | None = None,
        target_volumes: Sequence[str] = (),
    ) -> dict[str, Any]:

        if target_layer == "layer1":
            _check_no_symlink_components(self._restore_drill_dir)
            if not os.path.lexists(self._restore_drill_dir):
                drill_root_mode = 0o2770 if self._env == "production" else self._dir_mode
                os.makedirs(self._restore_drill_dir, mode=drill_root_mode, exist_ok=True)
                os.chmod(self._restore_drill_dir, drill_root_mode)
            else:
                existing_root_mode = stat.S_IMODE(os.lstat(self._restore_drill_dir).st_mode)
                if self._env == "production":
                    desired_root_mode = (
                        0o2770 if (existing_root_mode & stat.S_ISGID) else 0o770
                    )
                else:
                    desired_root_mode = self._dir_mode
                if existing_root_mode != desired_root_mode:
                    os.chmod(self._restore_drill_dir, desired_root_mode)

            # In production, drill subtrees must remain group-writable by hub-ipc so
            # hub-api can remove them in finally:; stage-* stays 0750/0640.
            if self._env == "production" and mode == "drill":
                target_dir_mode, target_file_mode = 0o770, 0o660
            else:
                target_dir_mode, target_file_mode = self._dir_mode, self._file_mode

            rel_name = restore_job_id if mode == "drill" else f"stage-{restore_job_id}"
            target_dir = self._restore_drill_dir / rel_name
            os.makedirs(target_dir, mode=target_dir_mode, exist_ok=False)
            try:
                proc = self._runner(
                    [self._restic_binary, "restore", snapshot_id, "--target", str(target_dir)],
                    env=env,
                    timeout_s=self._cmd_timeout_s,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BackupError(
                    "Layer 1 restic restore failed or timed out.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="restore",
                ) from exc
            if getattr(proc, "returncode", 1) != 0:
                detail = self._scrub_with_creds(
                    getattr(proc, "stderr", b"") or getattr(proc, "stdout", b""),
                    transient_creds,
                    max_bytes=4096,
                )
                raise BackupError(
                    f"Layer 1 restic restore command failed: {detail}"
                    if (repo_backend == "s3" and detail)
                    else "Layer 1 restic restore command failed.",
                    code=AgentErrorCode.INTERNAL_ERROR,
                    phase="restore",
                )
            db_ok, mf_ok, enc_count, n_files, n_bytes, checksums = self._apply_safe_restore_modes(
                target_dir,
                dir_mode=target_dir_mode,
                file_mode=target_file_mode,
            )
            return {
                "mode": mode,
                "target_layer": "layer1",
                "restored_rel_dir": rel_name,
                "hub_db_present": db_ok,
                "manifest_present": mf_ok,
                "enc_yaml_count": enc_count,
                "total_files": n_files,
                "total_bytes": n_bytes,
                "checksums": checksums if mode == "stage" else {},
            }

        if target_layer == "layer2":
            if not app_id:
                raise BackupError(
                    "app_id is required for Layer 2 restore.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )
            allowed_vols = frozenset(target_volumes)
            if not allowed_vols:
                raise BackupError(
                    "At least one target volume is required for Layer 2 restore.",
                    code=AgentErrorCode.VALIDATION_ERROR,
                    phase="validation",
                )

            dump_argv = [self._restic_binary, "dump", snapshot_id, f"volumes/{app_id}.tar"]
            use_streaming_dump = self._runner is _default_subprocess_runner
            tar_bytes = b""

            # Pass 1: validate entire archive stream BEFORE mutating any volume!
            if use_streaming_dump:
                try:
                    dump_proc = subprocess.Popen(
                        dump_argv,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        stdin=subprocess.DEVNULL,
                        shell=False,
                        env=env,
                    )
                except OSError as exc:
                    raise BackupError(
                        "Layer 2 restic dump failed to start.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="restore",
                    ) from exc
                err_buf = bytearray()
                err_thread = threading.Thread(
                    target=_drain_pipe_bounded,
                    args=(dump_proc.stderr, err_buf, _MAX_RESTIC_STDERR_BYTES),
                    daemon=True,
                )
                err_thread.start()
                try:
                    files_count, total_bytes = validate_tar_stream(
                        dump_proc.stdout,
                        allowed_top_levels=allowed_vols,
                    )
                except BaseException:
                    _kill_and_wait(dump_proc, err_thread)
                    raise
                if dump_proc.stdout is not None:
                    try:
                        dump_proc.stdout.close()
                    except Exception:
                        pass
                try:
                    dump_rc = dump_proc.wait(timeout=self._cmd_timeout_s)
                except subprocess.TimeoutExpired as exc:
                    _kill_and_wait(dump_proc, err_thread)
                    raise BackupError(
                        "Layer 2 restic dump timed out during validation.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="restore",
                    ) from exc
                err_thread.join(timeout=5.0)
                if dump_rc != 0:
                    detail = self._scrub_with_creds(bytes(err_buf), transient_creds, max_bytes=4096)
                    raise BackupError(
                        f"Layer 2 restic dump command failed: {detail}"
                        if (repo_backend == "s3" and detail)
                        else "Layer 2 restic dump command failed.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="restore",
                    )
            else:
                try:
                    dump_proc_res = self._runner(dump_argv, env=env, timeout_s=self._cmd_timeout_s)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise BackupError(
                        "Layer 2 restic dump failed or timed out.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="restore",
                    ) from exc
                if getattr(dump_proc_res, "returncode", 1) != 0:
                    detail = self._scrub_with_creds(
                        getattr(dump_proc_res, "stderr", b""),
                        transient_creds,
                        max_bytes=4096,
                    )
                    raise BackupError(
                        f"Layer 2 restic dump command failed: {detail}"
                        if (repo_backend == "s3" and detail)
                        else "Layer 2 restic dump command failed.",
                        code=AgentErrorCode.INTERNAL_ERROR,
                        phase="restore",
                    )
                raw_out = getattr(dump_proc_res, "stdout", b"")
                tar_bytes = bytes(raw_out) if isinstance(raw_out, (bytes, bytearray)) else b""
                files_count, total_bytes = validate_tar_stream(
                    io.BytesIO(tar_bytes),
                    allowed_top_levels=allowed_vols,
                )

            sorted_vols = sorted(allowed_vols)
            if mode == "drill":
                return {
                    "mode": "drill",
                    "target_layer": "layer2",
                    "tar_validated": True,
                    "volumes_validated": sorted_vols,
                    "files_count": files_count,
                    "total_bytes": total_bytes,
                }

            # Live Layer 2 restore: verify volumes & ZERO running containers for app_id.
            client: Any = None
            clear_helper: Any = None
            extract_helper: Any = None
            try:
                client = self._docker_client_factory()
                verified_vols = self._verify_app_volumes(client, app_id, sorted_vols)
                running = list(
                    client.containers.list(
                        all=False,
                        filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}={app_id}"]},
                    )
                    or []
                )
                if running:
                    raise BackupError(
                        f"Cannot perform live restore while {len(running)} container(s) for '{app_id}' are running.",
                        code=AgentErrorCode.LOCK_HELD,
                        phase="preflight",
                        retryable=True,
                    )

                rw_binds = {v: {"bind": f"/restore-dst/{v}", "mode": "rw"} for v in verified_vols}
                hardened_kwargs: dict[str, Any] = {
                    "image": self._helper_image,
                    "network_mode": "none",
                    "read_only": True,
                    "cap_drop": ["ALL"],
                    "security_opt": ["no-new-privileges:true"],
                    "mem_limit": "128m",
                    "memswap_limit": "128m",
                    "nano_cpus": 1_000_000_000,
                    "pids_limit": 64,
                    "tmpfs": {"/restore-dst": "rw,size=1m,noexec,nosuid,nodev"},
                    "volumes": rw_binds,
                    "labels": {
                        "lovshik.hub.ephemeral_backup": "true",
                        LABEL_APP_ID: app_id,
                        "lovshik.hub.restore_job_id": restore_job_id,
                    },
                }

                # Pass 2a: clear stale files in each target volume (no shell).
                for vol_name in verified_vols:
                    clear_helper = client.containers.create(
                        command=["find", f"/restore-dst/{vol_name}", "-mindepth", "1", "-delete"],
                        detach=True,
                        **hardened_kwargs,
                    )
                    clear_helper.start()
                    w_clear = clear_helper.wait(timeout=120)
                    clear_rc = w_clear.get("StatusCode", 1) if isinstance(w_clear, dict) else 1
                    clear_helper.remove(force=True)
                    clear_helper = None
                    if clear_rc != 0:
                        raise BackupError(
                            f"Failed to clear target volume '{vol_name}' prior to restore.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="restore",
                        )

                # Pass 2b: extract validated tar stream into rw target volumes.
                extract_helper = _create_extract_helper_container(
                    client,
                    image=self._helper_image,
                    command=["tar", "-xf", "-", "-C", "/restore-dst", "--no-same-owner"],
                    verified_vols=verified_vols,
                    hardened_kwargs=hardened_kwargs,
                )
                sock = extract_helper.attach_socket(params={"stdin": 1, "stream": 1})
                extract_helper.start()
                raw_sock = _docker_socket_raw_stream(sock)
                if use_streaming_dump:
                    dump_proc2: subprocess.Popen[bytes] | None = None
                    err_thread2: threading.Thread | None = None
                    dump2_rc = 1
                    try:
                        dump_proc2 = subprocess.Popen(
                            dump_argv,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL,
                            shell=False,
                            env=env,
                        )
                        err_buf2 = bytearray()
                        err_thread2 = threading.Thread(
                            target=_drain_pipe_bounded,
                            args=(dump_proc2.stderr, err_buf2, _MAX_RESTIC_STDERR_BYTES),
                            daemon=True,
                        )
                        err_thread2.start()
                        assert dump_proc2.stdout is not None
                        while True:
                            chunk = dump_proc2.stdout.read(_STREAM_CHUNK_BYTES)
                            if not chunk:
                                break
                            try:
                                if hasattr(raw_sock, "sendall"):
                                    raw_sock.sendall(chunk)
                                else:
                                    raw_sock.write(chunk)
                            except BrokenPipeError:
                                break
                    except BaseException:
                        _safe_shutdown_write(raw_sock)
                        try:
                            sock.close()
                        except Exception:
                            pass
                        if dump_proc2 is not None:
                            _kill_and_wait(dump_proc2, err_thread2)
                        raise
                    finally:
                        _safe_shutdown_write(raw_sock)
                        try:
                            sock.close()
                        except Exception:
                            pass
                    if dump_proc2.stdout is not None:
                        try:
                            dump_proc2.stdout.close()
                        except Exception:
                            pass
                    try:
                        dump2_rc = dump_proc2.wait(timeout=self._cmd_timeout_s)
                    except subprocess.TimeoutExpired as exc:
                        _kill_and_wait(dump_proc2, err_thread2)
                        raise BackupError(
                            "Layer 2 restic dump timed out during live restore.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="restore",
                        ) from exc
                    if err_thread2 is not None:
                        err_thread2.join(timeout=5.0)
                    w_ext = extract_helper.wait(timeout=min(self._cmd_timeout_s, 300))
                    ext_rc = w_ext.get("StatusCode", 1) if isinstance(w_ext, dict) else 1
                    if dump2_rc != 0:
                        detail2 = self._scrub_with_creds(bytes(err_buf2), transient_creds, max_bytes=4096)
                        raise BackupError(
                            f"Layer 2 restic dump command failed during live restore: {detail2}"
                            if (repo_backend == "s3" and detail2)
                            else "Layer 2 restic dump command failed during live restore.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="restore",
                        )
                    if ext_rc != 0:
                        raise BackupError(
                            "Ephemeral restore helper failed during archive extraction.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="restore",
                        )
                else:
                    try:
                        if hasattr(raw_sock, "sendall"):
                            raw_sock.sendall(tar_bytes)
                        else:
                            raw_sock.write(tar_bytes)
                    finally:
                        _safe_shutdown_write(raw_sock)
                        try:
                            sock.close()
                        except Exception:
                            pass
                    w_ext = extract_helper.wait(timeout=min(self._cmd_timeout_s, 300))
                    ext_rc = w_ext.get("StatusCode", 1) if isinstance(w_ext, dict) else 1
                    if ext_rc != 0:
                        raise BackupError(
                            "Ephemeral restore helper failed during archive extraction.",
                            code=AgentErrorCode.INTERNAL_ERROR,
                            phase="restore",
                        )

                return {
                    "mode": "live",
                    "target_layer": "layer2",
                    "tar_validated": True,
                    "restored_volumes": verified_vols,
                    "files_count": files_count,
                    "total_bytes": total_bytes,
                }
            except BackupError:
                raise
            except Exception as exc:
                if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                    raise BackupError(
                        "Docker daemon is unavailable for Layer 2 live restore.",
                        code=AgentErrorCode.DOCKER_UNAVAILABLE,
                        phase="restore",
                        retryable=True,
                    ) from exc
                raise
            finally:
                if clear_helper is not None:
                    try:
                        clear_helper.remove(force=True)
                    except Exception:
                        pass
                if extract_helper is not None:
                    try:
                        extract_helper.remove(force=True)
                    except Exception:
                        pass
                if client is not None:
                    _safe_close(client)

        raise BackupError(
            f"Unsupported restore target_layer: {target_layer!r}.",
            code=AgentErrorCode.VALIDATION_ERROR,
            phase="validation",
        )
