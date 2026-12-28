"""Agent-exclusive SOPS + age SecretProvider, per-app lock, and M2 fallback seam.

Plane-separation rule: must NEVER import FastAPI, Starlette, ``hub.api.*``,
``hub.db.engine``, or ``docker``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
from typing import Any, Protocol
import uuid

import yaml

from hub.agent.log_redactor import SecretValueCache, compile_exact_secrets_pattern

MAX_SECRET_KEYS_PER_APP = 64
MAX_SECRET_VALUE_BYTES = 16_384

_APP_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
_SECRET_KEY_RE = re.compile(r"[A-Z_][A-Z0-9_]*")

RESERVED_SECRET_KEYS = frozenset({"PATH", "HOME", "SHELL", "USER", "LOGNAME", "TMPDIR"})
RESERVED_SECRET_PREFIXES = ("LD_", "DOCKER_", "GIT_", "SOPS_", "HUB_")

_SOPS_VERSION_TIMEOUT_S = 5
_SOPS_CRYPTO_TIMEOUT_S = 15


class MissingRequiredSecretsError(RuntimeError):
    """Raised when an application declares required secrets that cannot be resolved."""

    def __init__(self, missing_keys: Sequence[str]) -> None:
        self.missing_keys: tuple[str, ...] = tuple(sorted(set(missing_keys)))
        joined = ", ".join(self.missing_keys)
        super().__init__(f"Missing required secret(s): {joined}.")


class SopsUnavailableError(RuntimeError):
    """Raised when sops binary, age key custody, recipients, or secrets_dir are not ready."""


class SopsOperationError(RuntimeError):
    """Raised when sops encrypt/decrypt or encrypted file parsing fails (never leaks values)."""


def validate_secret_app_id(app_id: Any) -> str:
    """Validate an application slug safe for ``<app_id>.enc.yaml`` path construction."""
    if not isinstance(app_id, str) or "\x00" in app_id or not _APP_ID_RE.fullmatch(app_id):
        raise ValueError("app_id must match ^[a-z][a-z0-9-]{1,30}[a-z0-9]$.")
    return app_id


def validate_secret_key_name(key_name: Any) -> str:
    """Validate a secret environment variable name and reject Hub-reserved names/prefixes."""
    if not isinstance(key_name, str) or "\x00" in key_name or not _SECRET_KEY_RE.fullmatch(key_name):
        raise ValueError("Secret key name must match ^[A-Z_][A-Z0-9_]*$.")
    if key_name in RESERVED_SECRET_KEYS or any(
        key_name.startswith(prefix) for prefix in RESERVED_SECRET_PREFIXES
    ):
        raise ValueError(f"Secret key name '{key_name}' is reserved by Hub security policy.")
    return key_name


def validate_secret_value(value: Any, *, key_name: str = "secret") -> str:
    """Validate a plaintext secret string without echoing its value in errors."""
    if not isinstance(value, str):
        raise ValueError(f"Secret value for '{key_name}' must be a string.")
    if "\x00" in value or "\r" in value or "\n" in value:
        raise ValueError(f"Secret value for '{key_name}' must not contain newlines or NUL bytes.")
    if len(value.encode("utf-8")) > MAX_SECRET_VALUE_BYTES:
        raise ValueError(
            f"Secret value for '{key_name}' exceeds maximum size of {MAX_SECRET_VALUE_BYTES} bytes."
        )
    return value


def validate_secrets_map(secrets: Any, *, allow_empty: bool = False) -> dict[str, str]:
    """Validate a mapping of secret key -> plaintext string without echoing values."""
    if not isinstance(secrets, Mapping):
        raise ValueError("secrets must be a mapping of key name to string value.")
    if not allow_empty and not secrets:
        raise ValueError("secrets must contain at least one key/value entry.")
    if len(secrets) > MAX_SECRET_KEYS_PER_APP:
        raise ValueError(f"At most {MAX_SECRET_KEYS_PER_APP} secrets may be provided.")
    validated: dict[str, str] = {}
    for raw_key, raw_val in secrets.items():
        key = validate_secret_key_name(raw_key)
        val = validate_secret_value(raw_val, key_name=key)
        validated[key] = val
    return validated


class PerAppSecretLock:
    """Thread-safe per-app lock serializing secret reads/writes and purge file removal."""

    def __init__(self) -> None:
        self._meta_lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _lock_for(self, app_id: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._locks.get(app_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[app_id] = lock
            return lock

    @contextmanager
    def acquire(self, app_id: str) -> Iterator[None]:
        lock = self._lock_for(app_id)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()


class SecretProvider(Protocol):
    """Interface for resolving runtime secrets required by a deployed application."""

    def resolve_secrets(self, app_id: str, required_keys: Sequence[str]) -> dict[str, str]:
        """Return a mapping of secret key -> plaintext value, or raise if unavailable."""
        ...


class NullSecretProvider:
    """M2 placeholder secret provider that succeeds only when no secrets are required."""

    def resolve_secrets(self, app_id: str, required_keys: Sequence[str]) -> dict[str, str]:
        del app_id
        if required_keys:
            raise MissingRequiredSecretsError(required_keys)
        return {}


def _default_subprocess_runner(
    argv: list[str],
    *,
    input_bytes: bytes | None = None,
    env: dict[str, str],
    timeout_s: int,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        input=input_bytes,
        stdin=subprocess.DEVNULL if input_bytes is None else None,
        shell=False,
        capture_output=True,
        timeout=timeout_s,
        env=env,
        check=False,
    )


def _fsync_dir(dir_path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(dir_path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _format_mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _is_within_or_equal(candidate: Path, root: Path) -> bool:
    return candidate == root or candidate.is_relative_to(root)


def _minimal_sops_env(*, age_key_file: Path | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "HOME"):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    if age_key_file is not None:
        env["SOPS_AGE_KEY_FILE"] = str(age_key_file)
    return env


class SopsAgeSecretProvider:
    """Agent-exclusive SOPS + age encrypted secret store.

    Boot-resilient: ``__init__`` never fails when ``sops``, ``age``, ``keys.txt``,
    recipients, or ``secrets_dir`` are absent on disk. Every operation fails closed
    at runtime when its prerequisites are missing or violate custody rules.
    """

    def __init__(
        self,
        *,
        secrets_dir: Path,
        sops_binary: str = "sops",
        age_key_file: Path | None = None,
        age_recipients: tuple[str, ...] = (),
        forbidden_key_roots: tuple[Path, ...] = (),
        secret_lock: PerAppSecretLock | None = None,
        subprocess_runner: Callable[..., Any] | None = None,
        cache_ttl_s: float = 60.0,
    ) -> None:
        self._secrets_dir = Path(os.path.abspath(str(secrets_dir)))
        self._sops_binary = sops_binary
        self._age_key_file = (
            Path(os.path.abspath(str(age_key_file))) if age_key_file is not None else None
        )
        self._age_recipients = tuple(age_recipients)
        self._forbidden_key_roots = tuple(
            Path(os.path.realpath(str(root))) for root in forbidden_key_roots
        )
        self._lock = PerAppSecretLock() if secret_lock is None else secret_lock
        self._runner = _default_subprocess_runner if subprocess_runner is None else subprocess_runner
        self._redaction_cache = SecretValueCache(ttl_s=cache_ttl_s)

    def _enc_path(self, app_id: str) -> Path:
        return self._secrets_dir / f"{app_id}.enc.yaml"

    def _is_sops_available(self) -> bool:
        try:
            proc = self._runner(
                [self._sops_binary, "--version"],
                input_bytes=None,
                env=_minimal_sops_env(),
                timeout_s=_SOPS_VERSION_TIMEOUT_S,
            )
            return getattr(proc, "returncode", 1) == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _require_sops_available(self) -> None:
        if not self._is_sops_available():
            raise SopsUnavailableError("SOPS binary is unavailable on this host.")

    def _verify_age_key_file(self) -> Path:
        if self._age_key_file is None:
            raise SopsUnavailableError("HUB_SOPS_AGE_KEY_FILE is not configured.")
        try:
            st = os.lstat(self._age_key_file)
        except OSError as exc:
            raise SopsUnavailableError("Configured age key file is unavailable.") from exc

        if not stat.S_ISREG(st.st_mode):
            raise SopsUnavailableError("Configured age key file must be a regular file (not a symlink).")
        mode = stat.S_IMODE(st.st_mode)
        if (mode & 0o077) != 0:
            raise SopsUnavailableError("Configured age key file has unsafe permissions (expected 0600).")
        if st.st_uid != os.getuid():
            raise SopsUnavailableError("Configured age key file is not owned by the execution agent user.")

        resolved_key = Path(os.path.realpath(str(self._age_key_file)))
        for forbidden in self._forbidden_key_roots:
            if _is_within_or_equal(resolved_key, forbidden):
                raise SopsUnavailableError("Configured age key file resides inside a forbidden directory.")
        return self._age_key_file

    def _check_age_key_ready(self) -> bool:
        try:
            self._verify_age_key_file()
            return True
        except SopsUnavailableError:
            return False

    def _verify_or_create_secrets_dir(self, *, create: bool) -> bool:
        if not os.path.lexists(self._secrets_dir):
            if not create:
                return False
            parent = self._secrets_dir.parent
            if os.path.lexists(parent):
                parent_st = os.lstat(parent)
                if not stat.S_ISDIR(parent_st.st_mode):
                    raise SopsUnavailableError("Secrets directory parent must be a real directory (not a symlink).")
            try:
                os.makedirs(self._secrets_dir, mode=0o750, exist_ok=True)
                os.chmod(self._secrets_dir, 0o750)
            except OSError as exc:
                raise SopsUnavailableError("Unable to initialize encrypted secrets directory.") from exc
            return True

        st = os.lstat(self._secrets_dir)
        if not stat.S_ISDIR(st.st_mode):
            raise SopsUnavailableError("Secrets directory must be a real directory (not a symlink).")
        mode = stat.S_IMODE(st.st_mode)
        if (mode & 0o007) != 0:
            raise SopsUnavailableError("Secrets directory has unsafe world-accessible permissions.")
        return True

    def _read_enc_file_bytes(self, enc_path: Path) -> tuple[bytes, str]:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(enc_path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise SopsUnavailableError("Encrypted secrets file must not be a symlink.") from exc
            raise SopsOperationError("Unable to read encrypted secrets file.") from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise SopsUnavailableError("Encrypted secrets file must be a regular file.")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read()
            return raw, _format_mtime_iso(st.st_mtime)
        finally:
            os.close(fd)

    def _atomic_write_enc_file(self, enc_path: Path, content: bytes) -> str:
        tmp_name = f".{enc_path.name}.{uuid.uuid4().hex}.tmp"
        tmp_path = enc_path.parent / tmp_name
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, enc_path)
            _fsync_dir(enc_path.parent)
            st = os.lstat(enc_path)
            return _format_mtime_iso(st.st_mtime)
        except Exception:
            try:
                if os.path.lexists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _encrypt_map(self, data: dict[str, str], *, key_file: Path) -> bytes:
        if not self._age_recipients:
            raise SopsUnavailableError("HUB_SOPS_AGE_RECIPIENTS is not configured.")
        plaintext_json = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
        recipients_csv = ",".join(self._age_recipients)
        argv = [
            self._sops_binary,
            "--encrypt",
            "--input-type",
            "json",
            "--output-type",
            "yaml",
            "--age",
            recipients_csv,
            "/dev/stdin",
        ]
        try:
            proc = self._runner(
                argv,
                input_bytes=plaintext_json,
                env=_minimal_sops_env(age_key_file=key_file),
                timeout_s=_SOPS_CRYPTO_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SopsOperationError("SOPS encryption failed or timed out.") from exc

        if getattr(proc, "returncode", 1) != 0:
            raise SopsOperationError("SOPS encryption failed.")
        ciphertext = getattr(proc, "stdout", b"")
        if not isinstance(ciphertext, (bytes, bytearray)) or not ciphertext:
            raise SopsOperationError("SOPS encryption produced empty output.")
        return bytes(ciphertext)

    def _decrypt_bytes(self, ciphertext: bytes, *, key_file: Path) -> dict[str, str]:
        argv = [
            self._sops_binary,
            "--decrypt",
            "--input-type",
            "yaml",
            "--output-type",
            "json",
            "/dev/stdin",
        ]
        try:
            proc = self._runner(
                argv,
                input_bytes=ciphertext,
                env=_minimal_sops_env(age_key_file=key_file),
                timeout_s=_SOPS_CRYPTO_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SopsOperationError("SOPS decryption failed or timed out.") from exc

        if getattr(proc, "returncode", 1) != 0:
            raise SopsOperationError("SOPS decryption failed.")
        raw_out = getattr(proc, "stdout", b"")
        if not isinstance(raw_out, (bytes, bytearray)) or not raw_out:
            raise SopsOperationError("SOPS decryption produced empty output.")
        try:
            parsed = json.loads(raw_out.decode("utf-8", errors="strict"))
        except Exception as exc:
            raise SopsOperationError("Decrypted secret payload is not valid UTF-8 JSON.") from exc
        if not isinstance(parsed, dict):
            raise SopsOperationError("Decrypted secret payload must be a JSON object.")

        result: dict[str, str] = {}
        for k, v in parsed.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise SopsOperationError("Decrypted secret payload contains non-string entry.")
            result[k] = v
        return result

    def _parse_encrypted_keys_only(self, raw_yaml: bytes) -> list[str]:
        try:
            parsed = yaml.safe_load(raw_yaml.decode("utf-8", errors="strict"))
        except Exception as exc:
            raise SopsOperationError("Encrypted secrets file is not valid YAML.") from exc
        if not isinstance(parsed, dict) or not isinstance(parsed.get("sops"), dict):
            raise SopsOperationError("Encrypted secrets file is missing SOPS metadata.")
        return sorted(str(k) for k in parsed.keys() if k != "sops")

    def list_keys(self, app_id: str) -> dict[str, Any]:
        """Return encrypted secret key metadata WITHOUT decrypting secret values."""
        valid_app_id = validate_secret_app_id(app_id)
        with self._lock.acquire(valid_app_id):
            sops_available = self._is_sops_available()
            age_key_ready = self._check_age_key_ready()
            dir_exists = self._verify_or_create_secrets_dir(create=False)
            if not dir_exists:
                return {
                    "configured_keys": [],
                    "file_exists": False,
                    "last_modified_at": None,
                    "sops_available": sops_available,
                    "age_key_ready": age_key_ready,
                }
            enc_path = self._enc_path(valid_app_id)
            if not os.path.lexists(enc_path):
                return {
                    "configured_keys": [],
                    "file_exists": False,
                    "last_modified_at": None,
                    "sops_available": sops_available,
                    "age_key_ready": age_key_ready,
                }
            raw_bytes, mtime_iso = self._read_enc_file_bytes(enc_path)
            configured_keys = self._parse_encrypted_keys_only(raw_bytes)
            return {
                "configured_keys": configured_keys,
                "file_exists": True,
                "last_modified_at": mtime_iso,
                "sops_available": sops_available,
                "age_key_ready": age_key_ready,
            }

    def upsert_secrets(self, app_id: str, secrets: dict[str, str]) -> dict[str, Any]:
        """Merge-upsert encrypted secrets atomically using zero plaintext on disk."""
        valid_app_id = validate_secret_app_id(app_id)
        valid_secrets = validate_secrets_map(secrets, allow_empty=False)

        with self._lock.acquire(valid_app_id):
            self._require_sops_available()
            key_file = self._verify_age_key_file()
            if not self._age_recipients:
                raise SopsUnavailableError("HUB_SOPS_AGE_RECIPIENTS is not configured.")
            self._verify_or_create_secrets_dir(create=True)

            enc_path = self._enc_path(valid_app_id)
            existing: dict[str, str] = {}
            if os.path.lexists(enc_path):
                raw_bytes, _mtime = self._read_enc_file_bytes(enc_path)
                existing = self._decrypt_bytes(raw_bytes, key_file=key_file)

            merged = {**existing, **valid_secrets}
            if len(merged) > MAX_SECRET_KEYS_PER_APP:
                raise ValueError(
                    f"Application cannot exceed {MAX_SECRET_KEYS_PER_APP} encrypted secrets."
                )

            ciphertext = self._encrypt_map(merged, key_file=key_file)
            mtime_iso = self._atomic_write_enc_file(enc_path, ciphertext)
            self._redaction_cache.invalidate(valid_app_id)
            return {
                "configured_keys": sorted(merged.keys()),
                "file_exists": True,
                "last_modified_at": mtime_iso,
            }

    def delete_secret(self, app_id: str, key_name: str) -> dict[str, Any]:
        """Idempotently remove a single secret key; unlink file if it was the last key."""
        valid_app_id = validate_secret_app_id(app_id)
        valid_key = validate_secret_key_name(key_name)

        with self._lock.acquire(valid_app_id):
            dir_exists = self._verify_or_create_secrets_dir(create=False)
            enc_path = self._enc_path(valid_app_id)
            if not dir_exists or not os.path.lexists(enc_path):
                return {
                    "configured_keys": [],
                    "file_exists": False,
                    "last_modified_at": None,
                    "deleted": False,
                }

            self._require_sops_available()
            key_file = self._verify_age_key_file()
            raw_bytes, mtime_iso = self._read_enc_file_bytes(enc_path)
            existing = self._decrypt_bytes(raw_bytes, key_file=key_file)

            if valid_key not in existing:
                return {
                    "configured_keys": sorted(existing.keys()),
                    "file_exists": True,
                    "last_modified_at": mtime_iso,
                    "deleted": False,
                }

            del existing[valid_key]
            if not existing:
                st = os.lstat(enc_path)
                if not stat.S_ISREG(st.st_mode):
                    raise SopsUnavailableError("Encrypted secrets file must be a regular file.")
                os.unlink(enc_path)
                _fsync_dir(enc_path.parent)
                self._redaction_cache.invalidate(valid_app_id)
                return {
                    "configured_keys": [],
                    "file_exists": False,
                    "last_modified_at": None,
                    "deleted": True,
                }

            ciphertext = self._encrypt_map(existing, key_file=key_file)
            new_mtime = self._atomic_write_enc_file(enc_path, ciphertext)
            self._redaction_cache.invalidate(valid_app_id)
            return {
                "configured_keys": sorted(existing.keys()),
                "file_exists": True,
                "last_modified_at": new_mtime,
                "deleted": True,
            }

    def resolve_secrets(self, app_id: str, required_keys: Sequence[str]) -> dict[str, str]:
        """Decrypt and return all secrets for ``app_id``, asserting ``required_keys`` exist."""
        valid_app_id = validate_secret_app_id(app_id)
        with self._lock.acquire(valid_app_id):
            dir_exists = self._verify_or_create_secrets_dir(create=False)
            enc_path = self._enc_path(valid_app_id)
            if not dir_exists or not os.path.lexists(enc_path):
                if required_keys:
                    raise MissingRequiredSecretsError(required_keys)
                return {}

            self._require_sops_available()
            key_file = self._verify_age_key_file()
            raw_bytes, _mtime = self._read_enc_file_bytes(enc_path)
            decrypted = self._decrypt_bytes(raw_bytes, key_file=key_file)

            missing = [
                key
                for key in required_keys
                if not isinstance(decrypted.get(key), str) or not decrypted[key]
            ]
            if missing:
                raise MissingRequiredSecretsError(missing)
            return decrypted

    def get_secret_redaction_pattern(self, app_id: str) -> re.Pattern[str] | None:
        """Return a cached compiled regex matching exact secret values for ``app_id``.

        Fail-closed: returns ``None`` only when ``<app_id>.enc.yaml`` does not exist.
        If the encrypted file exists and decryption or key custody fails, raises
        ``SopsUnavailableError`` or ``SopsOperationError``.
        """
        valid_app_id = validate_secret_app_id(app_id)
        with self._lock.acquire(valid_app_id):
            dir_exists = self._verify_or_create_secrets_dir(create=False)
            enc_path = self._enc_path(valid_app_id)
            if not dir_exists or not os.path.lexists(enc_path):
                self._redaction_cache.invalidate(valid_app_id)
                return None

            try:
                st = os.lstat(enc_path)
            except OSError as exc:
                raise SopsOperationError("Unable to inspect encrypted secrets file.") from exc
            if not stat.S_ISREG(st.st_mode):
                raise SopsUnavailableError("Encrypted secrets file must be a regular file.")

            mtime_ns = st.st_mtime_ns
            hit, cached_pattern = self._redaction_cache.get_if_fresh(valid_app_id, mtime_ns)
            if hit:
                return cached_pattern

            self._require_sops_available()
            key_file = self._verify_age_key_file()
            raw_bytes, _mtime = self._read_enc_file_bytes(enc_path)
            decrypted = self._decrypt_bytes(raw_bytes, key_file=key_file)
            try:
                pattern = compile_exact_secrets_pattern(decrypted.values())
                self._redaction_cache.put(valid_app_id, mtime_ns, pattern)
                return pattern
            finally:
                decrypted.clear()

    def clear_redaction_cache(self) -> None:
        """Immediately purge all cached compiled secret redaction patterns from memory."""
        self._redaction_cache.clear()

    def remove_secrets_file(self, app_id: str) -> bool:
        """Safely unlink ``<app_id>.enc.yaml`` under the shared per-app lock."""
        valid_app_id = validate_secret_app_id(app_id)
        with self._lock.acquire(valid_app_id):
            dir_exists = self._verify_or_create_secrets_dir(create=False)
            if not dir_exists:
                self._redaction_cache.invalidate(valid_app_id)
                return False
            enc_path = self._enc_path(valid_app_id)
            if not os.path.lexists(enc_path):
                self._redaction_cache.invalidate(valid_app_id)
                return False
            st = os.lstat(enc_path)
            if not stat.S_ISREG(st.st_mode):
                raise SopsUnavailableError("Encrypted secrets file must be a regular file.")
            os.unlink(enc_path)
            _fsync_dir(enc_path.parent)
            self._redaction_cache.invalidate(valid_app_id)
            return True
