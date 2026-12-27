"""Hardened Git source checkout manager for the restricted execution agent.

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
``hub.api.*``, ``hub.db.engine``, or ``docker``.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
from urllib.parse import urlsplit

_APP_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")
_SSH_KEY_NAME_RE = re.compile(r"[a-z0-9-]+_ed25519")
_GIT_TIMEOUT_S = 120


class GitSourceError(RuntimeError):
    """Raised when Git URL validation, SSH key checks, or checkout fails."""


def _validate_git_url(source_url: str) -> str:
    if not isinstance(source_url, str) or not source_url or "\x00" in source_url:
        raise GitSourceError("Git repository URL is invalid.")
    if any(ch.isspace() or ord(ch) < 32 for ch in source_url):
        raise GitSourceError("Git repository URL must not contain whitespace or control characters.")
    if source_url.startswith("/") or source_url.startswith("."):
        raise GitSourceError("Local filesystem Git paths are forbidden.")
    parsed = urlsplit(source_url)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "ssh"):
        raise GitSourceError("Only https:// and ssh:// Git URLs are permitted.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise GitSourceError("Embedded credentials in Git URLs are forbidden.")
    if not parsed.hostname or not parsed.path or parsed.path == "/":
        raise GitSourceError("Git repository URL must include host and repository path.")
    return scheme


def _validate_git_ref(source_ref: str) -> None:
    if not isinstance(source_ref, str) or not source_ref or "\x00" in source_ref:
        raise GitSourceError("Git ref is invalid.")
    if any(ch.isspace() or ord(ch) < 32 for ch in source_ref):
        raise GitSourceError("Git ref must not contain whitespace or control characters.")
    if source_ref.startswith("-"):
        raise GitSourceError("Git ref must not start with '-'.")


def _assert_no_escaping_symlinks(root_dir: Path) -> None:
    canonical_root = Path(os.path.realpath(root_dir))
    for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
        current = Path(dirpath)
        for name in list(dirnames) + list(filenames):
            entry = current / name
            if entry.is_symlink():
                resolved = Path(os.path.realpath(entry))
                if not resolved.is_relative_to(canonical_root):
                    raise GitSourceError("Repository contains a symlink escaping the project directory.")


class GitSourceManager:
    """Safely clone/fetch detached Git checkouts strictly under ``projects_root``."""

    def __init__(self, projects_root: Path, git_keys_dir: Path) -> None:
        self._projects_root = Path(os.path.abspath(str(projects_root)))
        self._git_keys_dir = Path(os.path.abspath(str(git_keys_dir)))

    def _build_git_env(self, app_id: str, scheme: str) -> dict[str, str]:
        env: dict[str, str] = {"GIT_TERMINAL_PROMPT": "0"}
        for key in ("PATH", "HOME"):
            val = os.environ.get(key)
            if val is not None:
                env[key] = val

        if scheme == "ssh":
            key_name = f"{app_id}_ed25519"
            if not _SSH_KEY_NAME_RE.fullmatch(key_name):
                raise GitSourceError("Invalid SSH key identifier for application.")

            key_path = self._git_keys_dir / key_name
            known_hosts_path = self._git_keys_dir / "known_hosts"

            try:
                key_st = os.lstat(key_path)
            except OSError as exc:
                raise GitSourceError("Required SSH deploy key is missing.") from exc
            if not stat.S_ISREG(key_st.st_mode):
                raise GitSourceError("SSH deploy key must be a regular file (not a symlink).")
            if (stat.S_IMODE(key_st.st_mode) & 0o077) != 0:
                raise GitSourceError("SSH deploy key permissions are too permissive.")

            try:
                kh_st = os.lstat(known_hosts_path)
            except OSError as exc:
                raise GitSourceError("SSH known_hosts file is missing.") from exc
            if not stat.S_ISREG(kh_st.st_mode):
                raise GitSourceError("SSH known_hosts must be a regular file.")

            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {shlex.quote(str(key_path))} "
                f"-o IdentitiesOnly=yes "
                f"-o StrictHostKeyChecking=yes "
                f"-o UserKnownHostsFile={shlex.quote(str(known_hosts_path))} "
                f"-o BatchMode=yes"
            )
        return env

    def _run_git(
        self,
        args: list[str],
        *,
        env: dict[str, str],
        cwd: Path | None = None,
    ) -> str:
        cmd = ["git", "-c", "core.hooksPath=/dev/null", *args]
        try:
            proc = subprocess.run(
                cmd,
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT_S,
                env=env,
                cwd=str(cwd) if cwd is not None else None,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitSourceError("Git operation timed out.") from exc
        except OSError as exc:
            raise GitSourceError("Unable to execute git binary.") from exc

        if proc.returncode != 0:
            raise GitSourceError("Git operation failed.")
        return proc.stdout.strip()

    def _resolve_trusted_target_dir(self, app_id: str) -> Path:
        if not _APP_ID_RE.fullmatch(app_id):
            raise GitSourceError("Invalid app_id for Git checkout.")
        if not os.path.lexists(self._projects_root):
            os.makedirs(self._projects_root, mode=0o750, exist_ok=True)
        root_st = os.lstat(self._projects_root)
        if not stat.S_ISDIR(root_st.st_mode):
            raise GitSourceError("Configured projects_root must be a real directory (not a symlink).")
        canonical_root = Path(os.path.realpath(self._projects_root))
        target = canonical_root / app_id
        if os.path.lexists(target):
            target_st = os.lstat(target)
            if not stat.S_ISDIR(target_st.st_mode):
                raise GitSourceError("Target project path must be a real directory (not a symlink).")
        return target

    def checkout(self, *, app_id: str, source_url: str, source_ref: str) -> tuple[Path, str]:
        """Clone or update ``<projects_root>/<app_id>`` at detached ``source_ref``.

        Returns ``(canonical_project_dir, resolved_40_hex_commit_sha)``.
        """
        scheme = _validate_git_url(source_url)
        _validate_git_ref(source_ref)
        target_dir = self._resolve_trusted_target_dir(app_id)
        env = self._build_git_env(app_id, scheme)
        is_sha = bool(_GIT_SHA_RE.fullmatch(source_ref))

        git_dir = target_dir / ".git"
        if not os.path.lexists(target_dir):
            clone_args = ["clone", "--no-recurse-submodules"]
            if not is_sha:
                clone_args.extend(["--depth=50", "--branch", source_ref])
            clone_args.extend(["--", source_url, str(target_dir)])
            self._run_git(clone_args, env=env)
        else:
            if not git_dir.is_dir():
                raise GitSourceError("Existing project directory is not a valid Git checkout.")
            current_origin = self._run_git(
                ["remote", "get-url", "origin"],
                env=env,
                cwd=target_dir,
            )
            if current_origin != source_url:
                raise GitSourceError("Existing checkout origin URL does not match configured source.")
            if is_sha:
                self._run_git(["fetch", "--no-tags", "origin"], env=env, cwd=target_dir)
            else:
                self._run_git(
                    ["fetch", "--no-tags", "--depth=50", "origin", "--", source_ref],
                    env=env,
                    cwd=target_dir,
                )

        if is_sha:
            self._run_git(
                ["checkout", "--detach", "--force", "--", source_ref],
                env=env,
                cwd=target_dir,
            )
        else:
            # Prefer FETCH_HEAD after explicit fetch, fallback to origin/<ref> or ref.
            try:
                self._run_git(
                    ["checkout", "--detach", "--force", "FETCH_HEAD"],
                    env=env,
                    cwd=target_dir,
                )
            except GitSourceError:
                self._run_git(
                    ["checkout", "--detach", "--force", "--", source_ref],
                    env=env,
                    cwd=target_dir,
                )

        commit_sha = self._run_git(["rev-parse", "HEAD"], env=env, cwd=target_dir)
        if not _GIT_SHA_RE.fullmatch(commit_sha):
            raise GitSourceError("Unable to resolve valid 40-hex commit SHA after checkout.")

        _assert_no_escaping_symlinks(target_dir)

        compose_file = target_dir / "compose.yaml"
        try:
            compose_st = os.lstat(compose_file)
        except OSError as exc:
            raise GitSourceError("Checked-out repository is missing compose.yaml.") from exc
        if not stat.S_ISREG(compose_st.st_mode):
            raise GitSourceError("Repository compose.yaml must be a regular file (not a symlink).")

        return target_dir, commit_sha
