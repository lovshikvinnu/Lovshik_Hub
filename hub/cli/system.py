"""Read-only production pre-flight checker (``python -m hub.cli system check-prod``).

Plane-separation rule:
- Must NEVER import ``docker``.
- Queries Docker, Caddy, Restic, and S3 custody strictly via ``AgentClient``.
- Never reads key, password, or credential file contents (metadata-only ``os.lstat``).
- Never mutates files, databases, or system state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
import grp
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from typing import Any, TextIO
from urllib.parse import quote

from pydantic import ValidationError

from hub.agent.client import AgentClient, AgentClientError, AgentUnavailableError
from hub.config.settings import Settings
from hub.db.engine import resolve_sqlite_db_path
from hub.db.exceptions import DatabaseInitializationError

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_DIR = Path("/etc/lovshik-hub")
DEFAULT_API_SOCKET_PATH = Path("/run/lovshik-hub-web/hub-api.sock")
DEFAULT_ALEMBIC_HEAD = "0004_m5_backups_and_restore"
_MONITORED_TCP_PORTS = frozenset({8000, 2019})
_BACKUP_STALE_HOURS = 48
_ENV_FILENAMES = ("hub-api.env", "hub-agent.env", "hub-caddy.env")
_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        "dist",
    }
)
_QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


def _add_check(
    checks: list[dict[str, str]],
    check_id: str,
    group: str,
    status: str,
    message: str,
) -> None:
    checks.append(
        {
            "id": check_id,
            "group": group,
            "status": status,
            "message": message,
        }
    )


def _sanitize_settings_error(exc: BaseException) -> str:
    if isinstance(exc, ValidationError):
        fields: list[str] = []
        for err in exc.errors():
            loc = err.get("loc") or ()
            if loc:
                name = ".".join(str(p) for p in loc)
                if name not in fields:
                    fields.append(name)
        if fields:
            return f"Invalid production settings for fields: {', '.join(fields)}."
        return "Settings validation failed (check HUB_* environment variables)."
    cleaned = _QUOTED_RE.sub("<redacted>", str(exc))
    if "=" in cleaned or len(cleaned) > 160:
        return "Settings validation failed (check HUB_* environment variables)."
    return f"Settings validation failed: {cleaned}"


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _expected_alembic_head(repo_root: Path) -> str:
    ini_path = repo_root / "alembic.ini"
    if not ini_path.is_file():
        return DEFAULT_ALEMBIC_HEAD
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(ini_path))
        script = ScriptDirectory.from_config(cfg)
        head = script.get_current_head()
        return head if isinstance(head, str) and head else DEFAULT_ALEMBIC_HEAD
    except Exception:
        return DEFAULT_ALEMBIC_HEAD


def _is_inside_any(candidate: Path, roots: Sequence[Path]) -> bool:
    cand_real = Path(os.path.realpath(str(candidate)))
    for root in roots:
        root_real = Path(os.path.realpath(str(root)))
        if cand_real == root_real or cand_real.is_relative_to(root_real):
            return True
    return False


def _user_groups(username: str) -> set[str] | None:
    try:
        pw = pwd.getpwnam(username)
    except KeyError:
        return None
    groups: set[str] = set()
    try:
        primary_grp = grp.getgrgid(pw.pw_gid)
        groups.add(primary_grp.gr_name)
    except KeyError:
        pass
    for g in grp.getgrall():
        if username in g.gr_mem:
            groups.add(g.gr_name)
    return groups


def _check_socket_metadata(
    checks: list[dict[str, str]],
    *,
    check_id: str,
    sock_path: Path,
    missing_status: str,
    missing_msg: str,
) -> None:
    try:
        st = os.lstat(sock_path)
    except FileNotFoundError:
        _add_check(checks, check_id, "principals", missing_status, missing_msg)
        return
    except PermissionError:
        _add_check(
            checks,
            check_id,
            "principals",
            "SKIP",
            f"Permission denied inspecting socket {sock_path}; run as root.",
        )
        return
    if not stat.S_ISSOCK(st.st_mode):
        _add_check(checks, check_id, "principals", "FAIL", f"{sock_path} is not a Unix domain socket.")
        return
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o007) != 0:
        _add_check(
            checks,
            check_id,
            "principals",
            "FAIL",
            f"Socket {sock_path} is world-accessible (mode {oct(mode)}).",
        )
        return
    if mode == 0o660:
        _add_check(checks, check_id, "principals", "PASS", f"Socket {sock_path} has mode 0660.")
    else:
        _add_check(
            checks,
            check_id,
            "principals",
            "WARN",
            f"Socket {sock_path} has mode {oct(mode)} (expected 0o660).",
        )


def _scan_stray_secrets(repo_root: Path) -> list[str]:
    findings: list[str] = []
    scan_roots = [repo_root]
    config_root = repo_root / "config"
    if not config_root.is_relative_to(repo_root) and config_root.exists():
        scan_roots.append(config_root)

    seen_real: set[Path] = set()
    for scan_root in scan_roots:
        if not scan_root.exists():
            continue
        for root, dirs, files in os.walk(scan_root, followlinks=False):
            root_path = Path(root)
            rel_root = root_path.relative_to(scan_root)
            # Prune large/non-source trees (including frontend/dist).
            dirs[:] = [
                d
                for d in sorted(dirs)
                if d not in _SKIP_SCAN_DIRS
                and not (d == "dist" and rel_root.as_posix() == "frontend")
                and not stat.S_ISLNK(os.lstat(root_path / d).st_mode)
            ]
            if len(rel_root.parts) > 5:
                dirs[:] = []
                continue
            in_config = "config" in root_path.relative_to(repo_root).parts[:1] if root_path.is_relative_to(repo_root) else False
            for fname in sorted(files):
                fp = root_path / fname
                try:
                    real = Path(os.path.realpath(str(fp)))
                except OSError:
                    continue
                if real in seen_real:
                    continue
                seen_real.add(real)
                low = fname.lower()
                rel = fp.relative_to(repo_root).as_posix() if fp.is_relative_to(repo_root) else str(fp)
                if low == ".env" or (low.startswith(".env.") and not low.endswith(".example")):
                    findings.append(rel)
                elif low.endswith(".agekey") or low == "keys.txt":
                    findings.append(rel)
                elif in_config and (low.endswith(".pem") or low.endswith(".key")):
                    findings.append(rel)
    return sorted(set(findings))


def _decode_proc_net_addr(hex_addr: str, *, is_ipv6: bool) -> tuple[str, int] | None:
    if ":" not in hex_addr:
        return None
    ip_hex, port_hex = hex_addr.split(":", 1)
    try:
        port = int(port_hex, 16)
    except ValueError:
        return None
    ip_up = ip_hex.upper()
    if not is_ipv6:
        if ip_up == "00000000":
            return "wildcard", port
        if ip_up == "0100007F":
            return "loopback", port
        return "other", port
    if ip_up in ("00000000000000000000000000000000", "0000000000000000FFFF000000000000"):
        return "wildcard", port
    if ip_up in ("00000000000000000000000001000000", "0000000000000000FFFF00000100007F"):
        return "loopback", port
    return "other", port


def _check_proc_net_listeners(
    checks: list[dict[str, str]],
    *,
    proc_net_tcp: Path = Path("/proc/net/tcp"),
    proc_net_tcp6: Path = Path("/proc/net/tcp6"),
) -> None:
    readable_any = False
    found: list[tuple[str, int]] = []
    for path, is_ipv6 in ((proc_net_tcp, False), (proc_net_tcp6, True)):
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        readable_any = True
        for line in content.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4:
                continue
            local_addr, state = parts[1], parts[3].upper()
            if state != "0A":  # TCP_LISTEN
                continue
            decoded = _decode_proc_net_addr(local_addr, is_ipv6=is_ipv6)
            if decoded is None:
                continue
            kind, port = decoded
            if port in _MONITORED_TCP_PORTS and kind in ("wildcard", "loopback", "other"):
                found.append((kind, port))

    if not readable_any:
        _add_check(
            checks,
            "network.internal_tcp_ports",
            "network",
            "SKIP",
            "Unable to read /proc/net/tcp or /proc/net/tcp6.",
        )
        return

    wildcard_ports = sorted({p for k, p in found if k == "wildcard"})
    loopback_ports = sorted({p for k, p in found if k == "loopback"})
    other_ports = sorted({p for k, p in found if k == "other"})
    if wildcard_ports:
        _add_check(
            checks,
            "network.internal_tcp_ports",
            "network",
            "FAIL",
            f"Internal port(s) exposed on wildcard interface: {wildcard_ports}.",
        )
    elif loopback_ports or other_ports:
        details: list[str] = []
        if loopback_ports:
            details.append(f"loopback={loopback_ports}")
        if other_ports:
            details.append(f"non-loopback={other_ports}")
        _add_check(
            checks,
            "network.internal_tcp_ports",
            "network",
            "WARN",
            f"Internal TCP listener(s) detected on restricted port(s): {', '.join(details)}.",
        )
    else:
        _add_check(
            checks,
            "network.internal_tcp_ports",
            "network",
            "PASS",
            "No TCP listeners detected on internal ports 8000 or 2019.",
        )


def _check_firewall(
    checks: list[dict[str, str]],
    *,
    euid: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    effective_uid = os.geteuid() if euid is None else euid
    if effective_uid != 0:
        _add_check(
            checks,
            "network.firewall",
            "network",
            "SKIP",
            "Run as root to inspect ufw/nft firewall status.",
        )
        return

    ufw_active = False
    nft_active = False
    try:
        proc = runner(["ufw", "status"], shell=False, capture_output=True, text=True, timeout=5, check=False)
        if proc.returncode == 0 and "Status: active" in (proc.stdout or ""):
            ufw_active = True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc = runner(["nft", "list", "tables"], shell=False, capture_output=True, text=True, timeout=5, check=False)
        if proc.returncode == 0 and "lovshik_docker_guard" in (proc.stdout or ""):
            nft_active = True
    except (OSError, subprocess.TimeoutExpired):
        pass

    if ufw_active or nft_active:
        src = "ufw" if ufw_active else "nftables"
        _add_check(checks, "network.firewall", "network", "PASS", f"Host firewall active ({src}).")
    else:
        _add_check(
            checks,
            "network.firewall",
            "network",
            "WARN",
            "Neither active UFW nor lovshik_docker_guard nftables table was detected.",
        )


def _check_database(
    checks: list[dict[str, str]],
    *,
    settings: Settings,
    repo_root: Path,
    now_utc: datetime,
) -> None:
    try:
        db_path = resolve_sqlite_db_path(settings.database_url, repo_root=repo_root)
    except DatabaseInitializationError:
        _add_check(checks, "database.exists", "database", "FAIL", "Configured SQLite database path is invalid or parent missing.")
        return

    if not db_path.exists() or not db_path.is_file():
        _add_check(checks, "database.exists", "database", "FAIL", f"SQLite database file not found: {db_path}.")
        return
    _add_check(checks, "database.exists", "database", "PASS", "SQLite database file exists.")

    uri = f"file:{quote(str(db_path))}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.execute("PRAGMA query_only = ON;")

        jmode = conn.execute("PRAGMA journal_mode;").fetchone()
        jmode_val = str(jmode[0]).lower() if jmode and jmode[0] is not None else ""
        if jmode_val == "wal":
            _add_check(checks, "database.wal_mode", "database", "PASS", "SQLite journal_mode is WAL.")
        else:
            _add_check(
                checks,
                "database.wal_mode",
                "database",
                "FAIL",
                f"SQLite journal_mode is '{jmode_val or 'unknown'}' (expected 'wal').",
            )

        qc = conn.execute("PRAGMA quick_check;").fetchall()
        if qc == [("ok",)]:
            _add_check(checks, "database.quick_check", "database", "PASS", "SQLite PRAGMA quick_check returned ok.")
        else:
            _add_check(checks, "database.quick_check", "database", "FAIL", "SQLite PRAGMA quick_check failed.")

        expected_head = _expected_alembic_head(repo_root)
        try:
            rev_row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1;").fetchone()
            rev_val = str(rev_row[0]) if rev_row and rev_row[0] else ""
        except sqlite3.OperationalError:
            rev_val = ""
        if rev_val == expected_head:
            _add_check(checks, "database.alembic_head", "database", "PASS", f"Alembic revision matches head ({expected_head}).")
        else:
            _add_check(
                checks,
                "database.alembic_head",
                "database",
                "FAIL",
                f"Alembic revision mismatch: got '{rev_val or 'missing'}', expected '{expected_head}'.",
            )

        try:
            admin_row = conn.execute("SELECT COUNT(*) FROM users WHERE is_active = 1;").fetchone()
            active_admins = int(admin_row[0]) if admin_row else 0
        except sqlite3.OperationalError:
            active_admins = 0
        if active_admins >= 1:
            _add_check(checks, "database.active_admin", "database", "PASS", f"Found {active_admins} active administrator account(s).")
        else:
            _add_check(checks, "database.active_admin", "database", "FAIL", "No active administrator account found in users table.")

        try:
            bkp_row = conn.execute(
                "SELECT MAX(completed_at) FROM backups WHERE layer = 'layer1' AND status = 'succeeded';"
            ).fetchone()
            latest_raw = str(bkp_row[0]) if bkp_row and bkp_row[0] else None
        except sqlite3.OperationalError:
            latest_raw = None
        latest_dt = _parse_iso_utc(latest_raw)
        if latest_dt is not None and (now_utc - latest_dt) <= timedelta(hours=_BACKUP_STALE_HOURS):
            _add_check(checks, "database.recent_layer1_backup", "database", "PASS", "Latest succeeded Layer 1 backup is within 48h.")
        else:
            _add_check(
                checks,
                "database.recent_layer1_backup",
                "database",
                "WARN",
                "No succeeded Layer 1 backup recorded within the last 48 hours.",
            )
    except PermissionError:
        _add_check(checks, "database.open", "database", "SKIP", "Permission denied opening SQLite database read-only; run as root or hub-api.")
    except sqlite3.OperationalError:
        if not os.access(db_path, os.R_OK):
            _add_check(checks, "database.open", "database", "SKIP", "Permission denied opening SQLite database read-only; run as root or hub-api.")
        else:
            _add_check(checks, "database.open", "database", "FAIL", "Failed to read SQLite database in read-only mode.")
    except sqlite3.Error:
        _add_check(checks, "database.open", "database", "FAIL", "Failed to read SQLite database in read-only mode.")
    finally:
        if conn is not None:
            conn.close()


def _check_agent_live(
    checks: list[dict[str, str]],
    *,
    settings: Settings,
    agent_client: Any | None,
    skip_caddy: bool,
    skip_s3: bool,
) -> None:
    client = AgentClient.from_settings(settings) if agent_client is None else agent_client
    try:
        ping_res = client.ping(request_id="chk-prod-ping")
    except (AgentClientError, AgentUnavailableError, TimeoutError, OSError):
        _add_check(checks, "agent.ping", "agent", "FAIL", "Execution agent is unreachable via IPC socket.")
        return

    _add_check(checks, "agent.ping", "agent", "PASS", "Execution agent responded to ping.")
    if bool(ping_res.get("docker_reachable", False)):
        _add_check(checks, "agent.docker", "agent", "PASS", "Docker daemon is reachable via hub-agent.")
    else:
        _add_check(checks, "agent.docker", "agent", "FAIL", "Docker daemon is unreachable via hub-agent.")

    if skip_caddy:
        _add_check(checks, "agent.caddy", "agent", "SKIP", "Caddy reachability check skipped (--skip-caddy).")
    elif bool(ping_res.get("caddy_reachable", False)):
        _add_check(checks, "agent.caddy", "agent", "PASS", "hub-caddy is reachable via hub-agent.")
    else:
        _add_check(checks, "agent.caddy", "agent", "FAIL", "hub-caddy is unreachable via hub-agent.")

    try:
        bkp_st = client.get_backup_repo_status(request_id="chk-prod-bkp")
    except (AgentClientError, AgentUnavailableError, TimeoutError, OSError):
        _add_check(checks, "agent.backup_status", "agent", "FAIL", "Failed to query backup repository status from hub-agent.")
        return

    _add_check(
        checks,
        "agent.restic_available",
        "agent",
        "PASS" if bool(bkp_st.get("restic_available", False)) else "FAIL",
        "restic binary available." if bool(bkp_st.get("restic_available", False)) else "restic binary unavailable on host.",
    )
    _add_check(
        checks,
        "agent.password_custody",
        "agent",
        "PASS" if bool(bkp_st.get("password_custody_ok", False)) else "FAIL",
        "Restic password custody verified by hub-agent."
        if bool(bkp_st.get("password_custody_ok", False))
        else "Restic password custody check failed.",
    )
    _add_check(
        checks,
        "agent.repo_initialized",
        "agent",
        "PASS" if bool(bkp_st.get("repo_initialized", False)) else "WARN",
        "Local Restic repository is initialized."
        if bool(bkp_st.get("repo_initialized", False))
        else "Local Restic repository is not yet initialized.",
    )
    _add_check(
        checks,
        "agent.free_space",
        "agent",
        "PASS" if bool(bkp_st.get("free_bytes_ok", False)) else "WARN",
        "Sufficient free disk space for backups."
        if bool(bkp_st.get("free_bytes_ok", False))
        else "Free disk space below backup minimum threshold.",
    )

    offsite = bkp_st.get("offsite") if isinstance(bkp_st.get("offsite"), dict) else {}
    if skip_s3:
        _add_check(checks, "agent.s3_offsite", "agent", "SKIP", "S3 offsite checks skipped (--skip-s3).")
    elif settings.s3_offsite_enabled or bool(offsite.get("enabled", False)):
        if bool(offsite.get("credentials_custody_ok", False)):
            _add_check(checks, "agent.s3_credentials_custody", "agent", "PASS", "S3 credentials custody verified by hub-agent.")
        else:
            raw_err = str(offsite.get("credentials_custody_error") or "S3_CREDENTIALS_INVALID")
            safe_err = raw_err if re.fullmatch(r"[A-Z0-9_]{3,64}", raw_err) else "S3_CREDENTIALS_INVALID"
            _add_check(
                checks,
                "agent.s3_credentials_custody",
                "agent",
                "FAIL",
                f"S3 credentials custody check failed ({safe_err}).",
            )
        _add_check(
            checks,
            "agent.s3_repo_initialized",
            "agent",
            "PASS" if bool(offsite.get("repo_initialized", False)) else "WARN",
            "S3 offsite Restic repository is initialized."
            if bool(offsite.get("repo_initialized", False))
            else "S3 offsite Restic repository is not yet initialized.",
        )


def collect_prod_checks(
    *,
    settings: Settings | None = None,
    environ: Mapping[str, str] | None = None,
    repo_root: Path = DEFAULT_REPO_ROOT,
    env_dir: Path = DEFAULT_ENV_DIR,
    api_socket_path: Path = DEFAULT_API_SOCKET_PATH,
    skip_agent: bool = False,
    skip_caddy: bool = False,
    skip_s3: bool = False,
    strict: bool = False,
    agent_client: Any | None = None,
    user_groups_fn: Callable[[str], set[str] | None] = _user_groups,
    proc_net_tcp: Path = Path("/proc/net/tcp"),
    proc_net_tcp6: Path = Path("/proc/net/tcp6"),
    euid: int | None = None,
    firewall_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Run all read-only production pre-flight checks and return a structured report."""
    checks: list[dict[str, str]] = []
    current_time = datetime.now(timezone.utc) if now_utc is None else now_utc

    active_settings: Settings | None = settings
    if active_settings is None:
        try:
            active_settings = Settings.from_env(environ)
            _add_check(checks, "settings.load", "settings", "PASS", "Settings loaded successfully.")
        except (ValidationError, ValueError) as exc:
            _add_check(checks, "settings.load", "settings", "FAIL", _sanitize_settings_error(exc))
    else:
        _add_check(checks, "settings.load", "settings", "PASS", "Settings loaded successfully.")

    if active_settings is not None:
        _add_check(
            checks,
            "settings.env",
            "settings",
            "PASS" if active_settings.env == "production" else "FAIL",
            "HUB_ENV is production." if active_settings.env == "production" else f"HUB_ENV must be 'production' (got '{active_settings.env}').",
        )
        _add_check(
            checks,
            "settings.cookie_secure",
            "settings",
            "PASS" if active_settings.cookie_secure is True else "FAIL",
            "HUB_COOKIE_SECURE is true." if active_settings.cookie_secure else "HUB_COOKIE_SECURE must be true in production.",
        )
        _add_check(
            checks,
            "settings.serve_ui",
            "settings",
            "PASS" if active_settings.serve_ui is False else "FAIL",
            "HUB_SERVE_UI is false (Caddy serves static SPA)." if not active_settings.serve_ui else "HUB_SERVE_UI must be false in production.",
        )
        _add_check(
            checks,
            "settings.allow_wildcard_port_bind",
            "settings",
            "PASS" if active_settings.allow_wildcard_port_bind is False else "FAIL",
            "HUB_ALLOW_WILDCARD_PORT_BIND is false." if not active_settings.allow_wildcard_port_bind else "HUB_ALLOW_WILDCARD_PORT_BIND must be false in production.",
        )
        _add_check(
            checks,
            "settings.ingress_domain_suffix",
            "settings",
            "PASS" if active_settings.ingress_domain_suffix != "localhost" else "FAIL",
            "Non-localhost ingress domain suffix configured." if active_settings.ingress_domain_suffix != "localhost" else "HUB_INGRESS_DOMAIN_SUFFIX must not be 'localhost' in production.",
        )
        _add_check(
            checks,
            "settings.s3_allow_insecure_http",
            "settings",
            "PASS" if active_settings.s3_allow_insecure_http is False else "FAIL",
            "HUB_S3_ALLOW_INSECURE_HTTP is false." if not active_settings.s3_allow_insecure_http else "HUB_S3_ALLOW_INSECURE_HTTP must be false in production.",
        )
        _add_check(
            checks,
            "settings.backup_scheduler_enabled",
            "settings",
            "PASS" if active_settings.backup_scheduler_enabled else "WARN",
            "Backup scheduler is enabled." if active_settings.backup_scheduler_enabled else "Backup scheduler is disabled (expected only during initial cutover).",
        )

    # --- Group: principals ---
    api_groups = user_groups_fn("hub-api")
    if api_groups is None:
        _add_check(checks, "principals.hub_api_groups", "principals", "SKIP", "System user 'hub-api' does not exist on this host.")
    elif "docker" in api_groups:
        _add_check(checks, "principals.hub_api_groups", "principals", "FAIL", "Security violation: 'hub-api' is a member of the 'docker' group.")
    else:
        _add_check(checks, "principals.hub_api_groups", "principals", "PASS", "System user 'hub-api' is isolated from 'docker'.")

    agent_groups = user_groups_fn("hub-agent")
    if agent_groups is None:
        _add_check(checks, "principals.hub_agent_groups", "principals", "SKIP", "System user 'hub-agent' does not exist on this host.")
    else:
        missing_grps = sorted({"docker", "hub-ipc"} - agent_groups)
        if missing_grps:
            _add_check(checks, "principals.hub_agent_groups", "principals", "FAIL", f"System user 'hub-agent' is missing required group(s): {', '.join(missing_grps)}.")
        else:
            _add_check(checks, "principals.hub_agent_groups", "principals", "PASS", "System user 'hub-agent' belongs to 'docker' and 'hub-ipc'.")

    if active_settings is not None:
        _check_socket_metadata(
            checks,
            check_id="principals.agent_socket",
            sock_path=active_settings.agent_socket_path,
            missing_status="SKIP" if skip_agent else "FAIL",
            missing_msg=f"Agent socket not found: {active_settings.agent_socket_path}.",
        )
    _check_socket_metadata(
        checks,
        check_id="principals.api_socket",
        sock_path=api_socket_path,
        missing_status="WARN",
        missing_msg=f"API socket not found: {api_socket_path}.",
    )

    # --- Group: custody (metadata-only os.lstat; NEVER reads secret files) ---
    if not os.path.lexists(env_dir):
        _add_check(checks, "custody.env_dir", "custody", "SKIP", f"Env directory absent: {env_dir}.")
    else:
        for env_name in _ENV_FILENAMES:
            env_path = env_dir / env_name
            cid = f"custody.env.{env_name}"
            try:
                st = os.lstat(env_path)
            except FileNotFoundError:
                _add_check(checks, cid, "custody", "SKIP", f"Env file not present: {env_name}.")
                continue
            except PermissionError:
                _add_check(checks, cid, "custody", "SKIP", f"Permission denied inspecting {env_name}; run as root to verify.")
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                _add_check(checks, cid, "custody", "FAIL", f"{env_name} must be a regular file (not a symlink).")
                continue
            mode = stat.S_IMODE(st.st_mode)
            if (mode & 0o007) != 0:
                _add_check(checks, cid, "custody", "FAIL", f"{env_name} is world-accessible (mode {oct(mode)}).")
            elif mode in (0o600, 0o640):
                _add_check(checks, cid, "custody", "PASS", f"{env_name} mode is {oct(mode)}.")
            else:
                _add_check(checks, cid, "custody", "WARN", f"{env_name} mode is {oct(mode)} (expected 0o600 or 0o640).")

    if active_settings is not None:
        forbidden_roots = (
            repo_root,
            repo_root / "config",
            repo_root / "data",
            active_settings.projects_root,
        )
        custody_targets: list[tuple[str, Path | None, bool, str]] = [
            ("custody.sops_age_key_file", active_settings.sops_age_key_file, False, "WARN"),
            ("custody.restic_password_file", active_settings.restic_password_file, False, "FAIL"),
            ("custody.git_keys_dir", active_settings.git_keys_dir, True, "WARN"),
        ]
        if active_settings.s3_offsite_enabled and not skip_s3:
            custody_targets.append(
                ("custody.s3_credentials_file", active_settings.s3_credentials_file, False, "FAIL")
            )
        if active_settings.s3_restic_password_file is not None and not skip_s3:
            custody_targets.append(
                ("custody.s3_restic_password_file", active_settings.s3_restic_password_file, False, "FAIL")
            )

        for cid, target, is_dir, missing_status in custody_targets:
            if target is None:
                continue
            if _is_inside_any(target, forbidden_roots):
                _add_check(checks, cid, "custody", "FAIL", f"{cid} resides inside a forbidden repo/data/projects directory.")
                continue
            try:
                st = os.lstat(target)
            except FileNotFoundError:
                _add_check(checks, cid, "custody", missing_status, f"{cid} target is missing.")
                continue
            except PermissionError:
                _add_check(checks, cid, "custody", "SKIP", "Permission denied; run as root or verify via agent.")
                continue
            if stat.S_ISLNK(st.st_mode):
                _add_check(checks, cid, "custody", "FAIL", f"{cid} must not be a symlink.")
                continue
            if is_dir and not stat.S_ISDIR(st.st_mode):
                _add_check(checks, cid, "custody", "FAIL", f"{cid} must be a directory.")
                continue
            if not is_dir and not stat.S_ISREG(st.st_mode):
                _add_check(checks, cid, "custody", "FAIL", f"{cid} must be a regular file.")
                continue
            mode = stat.S_IMODE(st.st_mode)
            if (mode & 0o077) != 0:
                _add_check(checks, cid, "custody", "FAIL", f"{cid} has unsafe permissions ({oct(mode)}); expected no group/other access.")
            else:
                _add_check(checks, cid, "custody", "PASS", f"{cid} metadata OK (mode {oct(mode)}).")

    stray = _scan_stray_secrets(repo_root)
    if stray:
        _add_check(
            checks,
            "custody.stray_secrets",
            "custody",
            "FAIL",
            f"Stray secret-like file(s) found under repo/config: {', '.join(stray[:10])}.",
        )
    else:
        _add_check(checks, "custody.stray_secrets", "custody", "PASS", "No stray secret files detected under repo or config/.")

    if active_settings is not None:
        index_path = active_settings.ui_dist_dir / "index.html"
        try:
            idx_st = os.lstat(index_path)
            if stat.S_ISREG(idx_st.st_mode):
                _add_check(checks, "custody.ui_dist", "custody", "PASS", "Built SPA index.html is present.")
            else:
                _add_check(checks, "custody.ui_dist", "custody", "FAIL", "UI dist index.html must be a regular file.")
        except OSError:
            _add_check(checks, "custody.ui_dist", "custody", "FAIL", "Built SPA index.html is missing.")

    # --- Group: database ---
    if active_settings is not None:
        _check_database(checks, settings=active_settings, repo_root=repo_root, now_utc=current_time)

    # --- Group: network ---
    _check_proc_net_listeners(checks, proc_net_tcp=proc_net_tcp, proc_net_tcp6=proc_net_tcp6)
    _check_firewall(checks, euid=euid, runner=firewall_runner)

    # --- Group: agent ---
    if skip_agent:
        _add_check(checks, "agent.probe", "agent", "SKIP", "Live agent probes skipped (--skip-agent).")
    elif active_settings is not None:
        _check_agent_live(
            checks,
            settings=active_settings,
            agent_client=agent_client,
            skip_caddy=skip_caddy,
            skip_s3=skip_s3,
        )

    summary = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for chk in checks:
        summary[chk["status"].lower()] += 1
    if summary["fail"] > 0:
        overall = "fail"
    elif summary["warn"] > 0:
        overall = "warn"
    else:
        overall = "pass"

    return {
        "overall": overall,
        "strict": bool(strict),
        "summary": summary,
        "checks": checks,
    }


def _format_human_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    current_group: str | None = None
    for chk in report["checks"]:
        if chk["group"] != current_group:
            current_group = chk["group"]
            lines.append(f"\n[{current_group.upper()}]")
        lines.append(f"  [{chk['status']}] {chk['id']}: {chk['message']}")
    s = report["summary"]
    lines.append(
        f"\nOverall: {report['overall'].upper()} "
        f"(pass={s['pass']} warn={s['warn']} fail={s['fail']} skip={s['skip']}"
        f"{' strict=true' if report['strict'] else ''})"
    )
    return "\n".join(lines).lstrip("\n") + "\n"


def run_system_check_prod(
    *,
    json_output: bool = False,
    strict: bool = False,
    skip_agent: bool = False,
    skip_caddy: bool = False,
    skip_s3: bool = False,
    env_dir: Path = DEFAULT_ENV_DIR,
    api_socket_path: Path = DEFAULT_API_SOCKET_PATH,
    settings: Settings | None = None,
    environ: Mapping[str, str] | None = None,
    repo_root: Path = DEFAULT_REPO_ROOT,
    agent_client: Any | None = None,
    user_groups_fn: Callable[[str], set[str] | None] = _user_groups,
    proc_net_tcp: Path = Path("/proc/net/tcp"),
    proc_net_tcp6: Path = Path("/proc/net/tcp6"),
    euid: int | None = None,
    firewall_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    now_utc: datetime | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Execute ``system check-prod`` and return deterministic exit code (0 or 1)."""
    out = sys.stdout if stdout is None else stdout
    report = collect_prod_checks(
        settings=settings,
        environ=environ,
        repo_root=repo_root,
        env_dir=env_dir,
        api_socket_path=api_socket_path,
        skip_agent=skip_agent,
        skip_caddy=skip_caddy,
        skip_s3=skip_s3,
        strict=strict,
        agent_client=agent_client,
        user_groups_fn=user_groups_fn,
        proc_net_tcp=proc_net_tcp,
        proc_net_tcp6=proc_net_tcp6,
        euid=euid,
        firewall_runner=firewall_runner,
        now_utc=now_utc,
    )
    if json_output:
        out.write(json.dumps(report, separators=(",", ":"), sort_keys=True) + "\n")
    else:
        out.write(_format_human_report(report))

    s = report["summary"]
    if s["fail"] > 0 or (strict and s["warn"] > 0):
        return 1
    return 0
