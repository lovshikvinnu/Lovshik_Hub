"""Containerized hub-caddy snippet staging, validation, atomic swap, and reload manager.

Plane-separation rule:
- Must NEVER import FastAPI, Starlette, ``hub.api.*``, or ``hub.db.engine``.
- ``docker`` SDK is imported lazily only inside ``_default_docker_client_factory``.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import logging
import os
from pathlib import Path
import re
import stat
import threading
from typing import Any

from hub.agent.protocol import SyncCaddyRouteParams, _sanitize_error_message

logger = logging.getLogger(__name__)

_APP_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
_CADDYFILE_UNSAFE_CHARS = ("\r", "\n", "{", "}", "\x00")


class CaddyUnreachableError(RuntimeError):
    """Raised when the ``hub-caddy`` container is absent, stopped, or unreachable."""


class CaddyValidateError(RuntimeError):
    """Raised when staged Caddyfile configuration fails in-container ``caddy validate``."""


class CaddyReloadError(RuntimeError):
    """Raised when ``caddy reload`` fails after swapping or removing a route snippet."""


def _is_docker_sdk_error(exc: BaseException) -> bool:
    return any(
        (cls.__module__ or "").startswith("docker.errors")
        for cls in type(exc).__mro__
    )


def _default_docker_client_factory() -> Any:
    try:
        import docker
        from docker.errors import DockerException
    except ImportError as exc:
        raise CaddyUnreachableError("docker Python SDK is not installed.") from exc
    try:
        return docker.from_env(timeout=15)
    except (DockerException, OSError) as exc:
        raise CaddyUnreachableError("Unable to connect to Docker daemon.") from exc


def render_caddy_snippet(params: SyncCaddyRouteParams) -> str:
    """Render a strict, injection-free Caddyfile route snippet for ``params``."""
    if params.action != "upsert" or params.subdomain is None or params.internal_port is None:
        raise ValueError("render_caddy_snippet requires action='upsert', subdomain, and internal_port.")

    hostname = f"{params.subdomain}.{params.domain_suffix}"
    upstream_host = f"hub-{params.app_id}"
    port_str = str(params.internal_port)
    for val in (hostname, upstream_host, port_str, params.health_path):
        if any(ch in val for ch in _CADDYFILE_UNSAFE_CHARS):
            raise ValueError("Rendered Caddy snippet field contains forbidden characters.")

    site_addr = f"http://{hostname}" if params.tls_mode == "http_only" else hostname
    dep_label = params.deployment_id or "none"

    lines = [
        "# Managed by Lovshik Hub (DO NOT EDIT)",
        f"# app_id: {params.app_id} | deployment_id: {dep_label}",
        f"{site_addr} {{",
    ]
    if params.tls_mode == "internal":
        lines.append("\ttls internal")
    lines.extend(
        [
            "\timport /etc/caddy/snippets/_defaults.caddy",
            f"\treverse_proxy {upstream_host}:{port_str} {{",
            f"\t\thealth_uri {params.health_path}",
            "\t\thealth_interval 15s",
            "\t\thealth_timeout 5s",
            "\t\theader_up X-Forwarded-Proto {scheme}",
            "\t\theader_up X-Real-IP {remote_host}",
            "\t}",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def _ensure_dir_no_symlink(path: Path, *, mode: int = 0o755) -> None:
    if not os.path.lexists(path):
        os.makedirs(path, mode=mode, exist_ok=True)
        os.chmod(path, mode)
        return
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise CaddyValidateError(
            f"Caddy directory path must be a real directory (not a symlink): {path}"
        )


def _write_snippet_file(path: Path, content: bytes, *, mode: int = 0o644) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
        # Explicit fchmod ignores hub-agent's UMask=0077 so hub-caddy (cap_drop: ALL) can read.
        os.fchmod(handle.fileno(), mode)
    os.replace(tmp_path, path)


def _assert_regular_or_absent(path: Path) -> bool:
    """Return True if ``path`` exists as a regular file, False if absent; reject symlinks/others."""
    if not os.path.lexists(path):
        return False
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise CaddyValidateError(
            f"Caddy snippet path must be a regular file (not a symlink): {path}"
        )
    return True


def _safe_unlink(path: Path) -> None:
    try:
        if os.path.lexists(path):
            os.unlink(path)
    except OSError:
        logger.warning("Failed to remove temporary Caddy file: %s", path.name)


class CaddyManager:
    """Serialized manager for atomic Caddyfile staging, validation, swap, and reload."""

    def __init__(
        self,
        *,
        caddy_snippets_dir: Path,
        caddy_base_config_path: Path | None = None,
        caddy_container_name: str = "hub-caddy",
        use_local_certs: bool = True,
        docker_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._snippets_root = Path(os.path.abspath(str(caddy_snippets_dir)))
        self._base_config_path = (
            self._snippets_root / "Caddyfile"
            if caddy_base_config_path is None
            else Path(os.path.abspath(str(caddy_base_config_path)))
        )
        self._sites_enabled_dir = self._snippets_root / "sites-enabled"
        self._staging_dir = self._snippets_root / "staging"
        self._container_name = caddy_container_name
        self._use_local_certs = bool(use_local_certs)
        self._client_factory = (
            _default_docker_client_factory if docker_client_factory is None else docker_client_factory
        )
        self._lock = threading.Lock()

    def _exec_in_caddy(self, argv: list[str]) -> tuple[int, str]:
        client: Any = None
        try:
            client = self._client_factory()
            container = client.containers.get(self._container_name)
            status_val = str(getattr(container, "status", "") or "").strip().lower()
            if status_val != "running":
                raise CaddyUnreachableError(
                    f"Caddy container '{self._container_name}' is not running (status={status_val or 'unknown'})."
                )
            exec_res = container.exec_run(cmd=argv, stdout=True, stderr=True, demux=False)
            exit_code = int(getattr(exec_res, "exit_code", 1))
            raw_out = getattr(exec_res, "output", b"")
            if isinstance(raw_out, bytes):
                out_text = raw_out.decode("utf-8", errors="ignore")
            else:
                out_text = str(raw_out or "")
            return exit_code, _sanitize_error_message(out_text) if out_text.strip() else ""
        except CaddyUnreachableError:
            raise
        except Exception as exc:
            if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                raise CaddyUnreachableError("Caddy container is unreachable.") from exc
            raise
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _validate_staged(self, app_id: str) -> None:
        argv = [
            "caddy",
            "validate",
            "--config",
            f"/etc/caddy/staging/{app_id}.validate.Caddyfile",
            "--adapter",
            "caddyfile",
        ]
        exit_code, output = self._exec_in_caddy(argv)
        if exit_code != 0:
            raise CaddyValidateError(output or "Caddy configuration validation failed.")

    def _reload_caddy(self) -> tuple[int, str]:
        argv = [
            "caddy",
            "reload",
            "--config",
            "/etc/caddy/Caddyfile",
            "--adapter",
            "caddyfile",
            "--address",
            "unix//tmp/caddy-admin.sock",
        ]
        return self._exec_in_caddy(argv)

    def _build_validate_wrapper(self, app_id: str) -> str:
        lines = [
            "{",
            "\tadmin off",
        ]
        if self._use_local_certs:
            lines.append("\tlocal_certs")
        lines.extend(["}", ""])
        target_name = f"{app_id}.caddy"
        for entry in sorted(os.listdir(self._sites_enabled_dir)):
            if entry.endswith(".caddy") and entry != target_name:
                if any(ch in entry for ch in _CADDYFILE_UNSAFE_CHARS):
                    continue
                lines.append(f"import /etc/caddy/sites-enabled/{entry}")
        lines.append(f"import /etc/caddy/staging/{app_id}.caddy")
        lines.append("")
        return "\n".join(lines)

    def sync_route(self, params: SyncCaddyRouteParams) -> dict[str, Any]:
        """Atomically stage, validate, swap, and reload a route snippet (with rollback)."""
        if params.action == "remove":
            return self.remove_route(params.app_id)

        assert params.subdomain is not None and params.internal_port is not None
        hostname = f"{params.subdomain}.{params.domain_suffix}"

        with self._lock:
            _ensure_dir_no_symlink(self._sites_enabled_dir)
            _ensure_dir_no_symlink(self._staging_dir)

            snippet_text = render_caddy_snippet(params)
            snippet_bytes = snippet_text.encode("utf-8")
            snippet_sha256 = hashlib.sha256(snippet_bytes).hexdigest()

            staged_snippet = self._staging_dir / f"{params.app_id}.caddy"
            staged_wrapper = self._staging_dir / f"{params.app_id}.validate.Caddyfile"
            target_snippet = self._sites_enabled_dir / f"{params.app_id}.caddy"

            try:
                _write_snippet_file(staged_snippet, snippet_bytes, mode=0o644)
                wrapper_text = self._build_validate_wrapper(params.app_id)
                _write_snippet_file(staged_wrapper, wrapper_text.encode("utf-8"), mode=0o644)

                # Validate BEFORE touching sites-enabled/.
                self._validate_staged(params.app_id)

                # Verify target snippet is a regular file (not a symlink) before snapshotting.
                previous_bytes: bytes | None = None
                if _assert_regular_or_absent(target_snippet):
                    previous_bytes = target_snippet.read_bytes()

                os.replace(staged_snippet, target_snippet)

                try:
                    exit_code, output = self._reload_caddy()
                except CaddyUnreachableError:
                    if previous_bytes is None:
                        _safe_unlink(target_snippet)
                    else:
                        _write_snippet_file(target_snippet, previous_bytes, mode=0o644)
                    raise
                if exit_code != 0:
                    # Rollback snapshot and attempt best-effort reload.
                    if previous_bytes is None:
                        _safe_unlink(target_snippet)
                    else:
                        _write_snippet_file(target_snippet, previous_bytes, mode=0o644)
                    try:
                        self._reload_caddy()
                    except Exception:
                        logger.warning("Best-effort rollback caddy reload failed for app=%s.", params.app_id)
                    raise CaddyReloadError(output or "Caddy reload failed; previous route restored.")

                return {
                    "app_id": params.app_id,
                    "action": "upsert",
                    "hostname": hostname,
                    "snippet_sha256": snippet_sha256,
                    "synced": True,
                }
            finally:
                _safe_unlink(staged_snippet)
                _safe_unlink(staged_wrapper)

    def remove_route(self, app_id: str) -> dict[str, Any]:
        """Idempotently remove a route snippet and reload Caddy (rolling back on failure)."""
        if not isinstance(app_id, str) or not _APP_ID_RE.fullmatch(app_id):
            raise CaddyValidateError("Invalid app_id for Caddy route removal.")

        with self._lock:
            _ensure_dir_no_symlink(self._sites_enabled_dir)
            target_snippet = self._sites_enabled_dir / f"{app_id}.caddy"
            if not _assert_regular_or_absent(target_snippet):
                return {
                    "app_id": app_id,
                    "action": "remove",
                    "removed": False,
                    "synced": True,
                }

            previous_bytes = target_snippet.read_bytes()
            os.unlink(target_snippet)
            try:
                exit_code, output = self._reload_caddy()
            except CaddyUnreachableError:
                _write_snippet_file(target_snippet, previous_bytes, mode=0o644)
                raise

            if exit_code != 0:
                _write_snippet_file(target_snippet, previous_bytes, mode=0o644)
                try:
                    self._reload_caddy()
                except Exception:
                    logger.warning("Best-effort rollback caddy reload failed after remove for app=%s.", app_id)
                raise CaddyReloadError(output or "Caddy reload failed after route removal; restored.")

            return {
                "app_id": app_id,
                "action": "remove",
                "removed": True,
                "synced": True,
            }
