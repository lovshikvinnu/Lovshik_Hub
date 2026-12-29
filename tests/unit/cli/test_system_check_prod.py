"""Unit tests for ``python -m hub.cli system check-prod`` (M7-T3)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
import uuid

from alembic import command
from alembic.config import Config
import pytest

from hub.agent.client import AgentUnavailableError
from hub.agent.protocol import AgentErrorCode
from hub.auth.service import bootstrap_admin
from hub.cli.main import main as cli_main
from hub.cli.system import run_system_check_prod
from hub.db import (
    create_db_engine,
    create_session_factory,
    ensure_wal_mode,
    reset_session_factory,
)
from hub.db.models.backup import Backup, BackupLayer, BackupStatus, BackupTriggerType

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"

SECRET_AGE = "AGE-SECRET-KEY-1DUMMYTESTVALUE99999"
SECRET_RESTIC = "ResticSuperSecretPass!8888"
SECRET_S3_AK = "AKIASECRETCHECKPROD01"
SECRET_S3_SK = "S3SecretKeyCheckProd!7777"


def _bind_unix_sock(path: Path, mode: int = 0o660) -> socket.socket:
    path.parent.mkdir(parents=True, mode=0o750, exist_ok=True)
    if path.exists():
        path.unlink()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    os.chmod(path, mode)
    return sock


def _make_prod_fixture(
    tmp_path: Path,
    *,
    with_wal: bool = True,
    with_admin: bool = True,
    with_recent_backup: bool = True,
    alembic_override: str | None = None,
) -> dict[str, Any]:
    repo_dir = tmp_path / "app_repo"
    (repo_dir / "config").mkdir(parents=True)
    ui_dist = repo_dir / "frontend" / "dist"
    ui_dist.mkdir(parents=True)
    (ui_dist / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    # Copy alembic.ini? No — keep test pointing at real alembic head via DEFAULT fallback or copy.
    db_file = tmp_path / "state" / "db" / "hub.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    if with_wal:
        ensure_wal_mode(engine)
    sf = create_session_factory(engine)
    with sf() as db:
        if with_admin:
            bootstrap_admin(db, username="admin", password="AdminPassword!2026")
        if with_recent_backup:
            now = datetime.now(timezone.utc)
            db.add(
                Backup(
                    id=str(uuid.uuid4()),
                    layer=BackupLayer.LAYER1.value,
                    trigger_type=BackupTriggerType.MANUAL.value,
                    repo_backend="local",
                    restic_snapshot_id="aaaabbbb11112222",
                    status=BackupStatus.SUCCEEDED.value,
                    started_at=now - timedelta(hours=1),
                    completed_at=now - timedelta(hours=1),
                )
            )
        db.commit()
    engine.dispose()
    reset_session_factory()

    if not with_wal:
        conn = sqlite3.connect(str(db_file))
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.commit()
        conn.close()
    if alembic_override is not None:
        conn = sqlite3.connect(str(db_file))
        conn.execute("UPDATE alembic_version SET version_num = ?;", (alembic_override,))
        conn.commit()
        conn.close()

    projects_root = tmp_path / "state" / "projects"
    projects_root.mkdir(parents=True)

    custody = tmp_path / "etc_keys"
    custody.mkdir(mode=0o700)
    age_key = custody / "keys.txt"
    age_key.write_text(SECRET_AGE, encoding="utf-8")
    os.chmod(age_key, 0o600)
    restic_pw = custody / "restic_pw"
    restic_pw.write_text(SECRET_RESTIC, encoding="utf-8")
    os.chmod(restic_pw, 0o600)
    s3_creds = custody / "s3.env"
    s3_creds.write_text(
        f"AWS_ACCESS_KEY_ID={SECRET_S3_AK}\nAWS_SECRET_ACCESS_KEY={SECRET_S3_SK}\n",
        encoding="utf-8",
    )
    os.chmod(s3_creds, 0o600)
    git_keys = custody / "git-keys"
    git_keys.mkdir(mode=0o700)

    env_dir = tmp_path / "etc_env"
    env_dir.mkdir(mode=0o755)
    for name in ("hub-api.env", "hub-agent.env", "hub-caddy.env"):
        p = env_dir / name
        p.write_text("PLACEHOLDER=1\n", encoding="utf-8")
        os.chmod(p, 0o640)

    proc_tcp = tmp_path / "proc_tcp"
    proc_tcp6 = tmp_path / "proc_tcp6"
    proc_tcp.write_text(
        "  sl  local_address rem_address   st\n"
        "   0: 0100007F:0050 00000000:0000 0A\n",
        encoding="utf-8",
    )
    proc_tcp6.write_text(
        "  sl  local_address                         rem_address                         st\n",
        encoding="utf-8",
    )

    sock_dir = tmp_path / "run_socks"
    agent_sock_path = sock_dir / "agent.sock"
    api_sock_path = sock_dir / "hub-api.sock"
    agent_sock = _bind_unix_sock(agent_sock_path, mode=0o660)
    api_sock = _bind_unix_sock(api_sock_path, mode=0o660)

    env_map = {
        "HUB_ENV": "production",
        "HUB_DATABASE_URL": db_url,
        "HUB_PROJECTS_ROOT": str(projects_root),
        "HUB_COOKIE_SECURE": "true",
        "HUB_SERVE_UI": "false",
        "HUB_ALLOW_WILDCARD_PORT_BIND": "false",
        "HUB_INGRESS_DOMAIN_SUFFIX": "apps.example.invalid",
        "HUB_BACKUP_SCHEDULER_ENABLED": "true",
        "HUB_UI_DIST_DIR": str(ui_dist),
        "HUB_AGENT_SOCKET_PATH": str(agent_sock_path),
        "HUB_SOPS_AGE_KEY_FILE": str(age_key),
        "HUB_GIT_KEYS_DIR": str(git_keys),
        "HUB_RESTIC_REPOSITORY": str(tmp_path / "state" / "restic-repo"),
        "HUB_RESTIC_PASSWORD_FILE": str(restic_pw),
        "HUB_BACKUP_STAGING_DIR": str(tmp_path / "state" / "staging"),
        "HUB_BACKUP_RESTORE_DRILL_DIR": str(tmp_path / "state" / "drills"),
        "HUB_S3_OFFSITE_ENABLED": "true",
        "HUB_S3_ENDPOINT_URL": "https://s3.example.invalid",
        "HUB_S3_BUCKET": "lovshik-hub-offsite",
        "HUB_S3_CREDENTIALS_FILE": str(s3_creds),
    }

    def _user_groups(name: str) -> set[str] | None:
        if name == "hub-api":
            return {"hub-api", "hub-ipc", "hub-web"}
        if name == "hub-agent":
            return {"hub-agent", "hub-ipc", "docker"}
        return None

    class _HealthyAgent:
        def ping(self, **_kw: Any) -> dict[str, Any]:
            return {"docker_reachable": True, "caddy_reachable": True}

        def get_backup_repo_status(self, **_kw: Any) -> dict[str, Any]:
            return {
                "restic_available": True,
                "password_custody_ok": True,
                "repo_initialized": True,
                "free_bytes_ok": True,
                "offsite": {
                    "enabled": True,
                    "credentials_custody_ok": True,
                    "credentials_custody_error": None,
                    "repo_initialized": True,
                },
            }

    return {
        "repo_dir": repo_dir,
        "env_dir": env_dir,
        "db_file": db_file,
        "ui_dist": ui_dist,
        "age_key": age_key,
        "restic_pw": restic_pw,
        "s3_creds": s3_creds,
        "git_keys": git_keys,
        "proc_tcp": proc_tcp,
        "proc_tcp6": proc_tcp6,
        "agent_sock_path": agent_sock_path,
        "api_sock_path": api_sock_path,
        "sockets": (agent_sock, api_sock),
        "environ": env_map,
        "user_groups": _user_groups,
        "agent": _HealthyAgent(),
        "fw_runner": lambda *a, **kw: SimpleNamespace(returncode=0, stdout="Status: active\n", stderr=""),
    }


def _close_sockets(fx: dict[str, Any]) -> None:
    for s in fx["sockets"]:
        try:
            s.close()
        except OSError:
            pass


def _assert_no_secrets(text: str) -> None:
    for secret in (SECRET_AGE, SECRET_RESTIC, SECRET_S3_AK, SECRET_S3_SK):
        assert secret not in text


def test_cli_system_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.cli.system, hub.cli.__main__; "
        "assert 'docker' not in sys.modules, 'docker leaked into hub.cli'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_check_prod_all_pass_json_and_human(tmp_path: Path) -> None:
    fx = _make_prod_fixture(tmp_path)
    try:
        out = io.StringIO()
        rc = run_system_check_prod(
            json_output=True,
            strict=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out,
        )
        assert rc == 0, out.getvalue()
        report = json.loads(out.getvalue())
        assert report["overall"] == "pass"
        assert report["summary"]["fail"] == 0
        assert report["summary"]["warn"] == 0
        assert set(report["summary"]) == {"pass", "warn", "fail", "skip"}
        _assert_no_secrets(out.getvalue())

        # Human output via hub.cli.main.main dispatcher.
        human_out = io.StringIO()
        rc_h = cli_main(
            ["system", "check-prod", "--env-dir", str(fx["env_dir"]), "--api-socket-path", str(fx["api_sock_path"]), "--skip-agent"],
            stdout=human_out,
            stderr=io.StringIO(),
        )
        assert rc_h in (0, 1)
        assert "Overall:" in human_out.getvalue()
        _assert_no_secrets(human_out.getvalue())
    finally:
        _close_sockets(fx)


def test_check_prod_strict_mode_exits_1_on_warn(tmp_path: Path) -> None:
    fx = _make_prod_fixture(tmp_path, with_recent_backup=False)
    try:
        fx["environ"]["HUB_BACKUP_SCHEDULER_ENABLED"] = "false"
        out_non_strict = io.StringIO()
        rc0 = run_system_check_prod(
            json_output=True,
            strict=False,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_non_strict,
        )
        assert rc0 == 0
        rep = json.loads(out_non_strict.getvalue())
        assert rep["overall"] == "warn"
        assert rep["summary"]["warn"] >= 2

        out_strict = io.StringIO()
        rc1 = run_system_check_prod(
            json_output=True,
            strict=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_strict,
        )
        assert rc1 == 1
    finally:
        _close_sockets(fx)


def test_check_prod_failures_and_zero_secret_leakage(tmp_path: Path) -> None:
    fx = _make_prod_fixture(tmp_path, with_wal=False, with_admin=False, alembic_override="0001_initial")
    db_bytes_before = fx["db_file"].read_bytes()
    try:
        # Bad settings flags, hub-api in docker, 0644 socket/key, symlink env, stray .env, missing UI, wildcard :8000, agent down.
        fx["environ"]["HUB_ENV"] = "development"
        fx["environ"]["HUB_COOKIE_SECURE"] = "false"
        fx["environ"]["HUB_SERVE_UI"] = "true"
        os.chmod(fx["agent_sock_path"], 0o644)
        os.chmod(fx["restic_pw"], 0o644)
        (fx["env_dir"] / "hub-api.env").unlink()
        (fx["env_dir"] / "hub-api.env").symlink_to(fx["env_dir"] / "hub-agent.env")
        (fx["repo_dir"] / ".env").write_text(f"LEAK={SECRET_S3_SK}\n", encoding="utf-8")
        (fx["repo_dir"] / "config" / "keys.txt").write_text(SECRET_AGE, encoding="utf-8")
        (fx["ui_dist"] / "index.html").unlink()
        fx["proc_tcp"].write_text(
            "  sl  local_address rem_address   st\n"
            "   0: 00000000:1F40 00000000:0000 0A\n"
            "   1: 00000000:07E3 00000000:0000 0A\n",
            encoding="utf-8",
        )

        class _DownAgent:
            def ping(self, **_kw: Any) -> dict[str, Any]:
                raise AgentUnavailableError(code=AgentErrorCode.INTERNAL_ERROR, detail=SECRET_S3_SK)

        out = io.StringIO()
        rc = run_system_check_prod(
            json_output=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=_DownAgent(),
            user_groups_fn=lambda n: {"hub-api", "docker"} if n == "hub-api" else {"hub-agent"},
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr=""),
            stdout=out,
        )
        assert rc == 1
        raw = out.getvalue()
        _assert_no_secrets(raw)
        by_id = {c["id"]: c["status"] for c in json.loads(raw)["checks"]}
        assert by_id["settings.env"] == "FAIL"
        assert by_id["settings.cookie_secure"] == "FAIL"
        assert by_id["settings.serve_ui"] == "FAIL"
        assert by_id["principals.hub_api_groups"] == "FAIL"
        assert by_id["principals.hub_agent_groups"] == "FAIL"
        assert by_id["principals.agent_socket"] == "FAIL"
        assert by_id["custody.env.hub-api.env"] == "FAIL"
        assert by_id["custody.restic_password_file"] == "FAIL"
        assert by_id["custody.stray_secrets"] == "FAIL"
        assert by_id["custody.ui_dist"] == "FAIL"
        assert by_id["database.wal_mode"] == "FAIL"
        assert by_id["database.alembic_head"] == "FAIL"
        assert by_id["database.active_admin"] == "FAIL"
        assert by_id["network.internal_tcp_ports"] == "FAIL"
        assert by_id["network.firewall"] == "WARN"
        assert by_id["agent.ping"] == "FAIL"
        # Read-only guarantee: DB file untouched!
        assert fx["db_file"].read_bytes() == db_bytes_before
    finally:
        _close_sockets(fx)


def test_check_prod_invalid_settings_and_skip_flags(tmp_path: Path) -> None:
    fx = _make_prod_fixture(tmp_path)
    try:
        # Invalid Settings caught cleanly without leaking dummy secret env value.
        out_bad = io.StringIO()
        rc_bad = run_system_check_prod(
            json_output=True,
            environ={
                "HUB_ENV": "production",
                "HUB_S3_ENDPOINT_URL": f"https://user:{SECRET_S3_SK}@s3.example.invalid",
            },
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            skip_agent=True,
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            stdout=out_bad,
        )
        assert rc_bad == 1
        _assert_no_secrets(out_bad.getvalue())
        by_id_bad = {c["id"]: c["status"] for c in json.loads(out_bad.getvalue())["checks"]}
        assert by_id_bad["settings.load"] == "FAIL"

        # --skip-caddy and --skip-s3 honored cleanly (even when caddy_reachable=False and S3 custody bad).
        class _PartialAgent:
            def ping(self, **_kw: Any) -> dict[str, Any]:
                return {"docker_reachable": True, "caddy_reachable": False}

            def get_backup_repo_status(self, **_kw: Any) -> dict[str, Any]:
                return {
                    "restic_available": True,
                    "password_custody_ok": True,
                    "repo_initialized": True,
                    "free_bytes_ok": True,
                    "offsite": {"enabled": True, "credentials_custody_ok": False, "credentials_custody_error": SECRET_S3_SK},
                }

        out_skip = io.StringIO()
        rc_skip = run_system_check_prod(
            json_output=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=_PartialAgent(),
            skip_caddy=True,
            skip_s3=True,
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_skip,
        )
        assert rc_skip == 0, out_skip.getvalue()
        _assert_no_secrets(out_skip.getvalue())
        by_id_skip = {c["id"]: c["status"] for c in json.loads(out_skip.getvalue())["checks"]}
        assert by_id_skip["agent.caddy"] == "SKIP"
        assert by_id_skip["agent.s3_offsite"] == "SKIP"
    finally:
        _close_sockets(fx)


def test_check_prod_m7_t4_polish_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _make_prod_fixture(tmp_path)
    try:
        # 1. cli_main(["system", "check-prod", "--json"]) with invalid env exits 1 cleanly (no traceback/leak).
        monkeypatch.setenv("HUB_ENV", "production")
        monkeypatch.setenv("HUB_S3_ENDPOINT_URL", f"https://u:{SECRET_S3_SK}@s3.example.invalid")
        cli_out = io.StringIO()
        rc_cli = cli_main(
            ["system", "check-prod", "--json", "--skip-agent", "--env-dir", str(fx["env_dir"]), "--api-socket-path", str(fx["api_sock_path"])],
            stdout=cli_out,
            stderr=io.StringIO(),
        )
        assert rc_cli == 1
        _assert_no_secrets(cli_out.getvalue())
        cli_checks = {c["id"]: c["status"] for c in json.loads(cli_out.getvalue())["checks"]}
        assert cli_checks["settings.load"] == "FAIL"

        # 2. skip_s3 skips custody.s3_restic_password_file as well.
        fx["environ"]["HUB_S3_RESTIC_PASSWORD_FILE"] = str(tmp_path / "missing_s3_pw")
        out_pw_skip = io.StringIO()
        rc_pw = run_system_check_prod(
            json_output=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            skip_s3=True,
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_pw_skip,
        )
        assert rc_pw == 0, out_pw_skip.getvalue()
        pw_checks = {c["id"]: c["status"] for c in json.loads(out_pw_skip.getvalue())["checks"]}
        assert "custody.s3_restic_password_file" not in pw_checks

        # 3. Non-loopback IP on port 8000 (kind == "other") emits WARN (not PASS).
        fx["environ"].pop("HUB_S3_RESTIC_PASSWORD_FILE", None)
        fx["proc_tcp"].write_text(
            "  sl  local_address rem_address   st\n"
            "   0: 0A004064:1F40 00000000:0000 0A\n",  # 100.64.0.10:8000
            encoding="utf-8",
        )
        out_other = io.StringIO()
        rc_other = run_system_check_prod(
            json_output=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_other,
        )
        assert rc_other == 0
        other_checks = {c["id"]: c for c in json.loads(out_other.getvalue())["checks"]}
        assert other_checks["network.internal_tcp_ports"]["status"] == "WARN"
        assert "non-loopback=[8000]" in other_checks["network.internal_tcp_ports"]["message"]

        # 4. Unreadable DB raising sqlite3.OperationalError -> SKIP (not FAIL).
        orig_connect = sqlite3.connect
        orig_access = os.access

        def _fake_connect(database: str, *args: Any, **kwargs: Any):
            if "mode=ro" in str(database):
                raise sqlite3.OperationalError("unable to open database file")
            return orig_connect(database, *args, **kwargs)

        monkeypatch.setattr("hub.cli.system.sqlite3.connect", _fake_connect)
        monkeypatch.setattr(
            "hub.cli.system.os.access",
            lambda p, m: False if Path(p) == fx["db_file"] and m == os.R_OK else orig_access(p, m),
        )
        out_ro = io.StringIO()
        run_system_check_prod(
            json_output=True,
            environ=fx["environ"],
            repo_root=fx["repo_dir"],
            env_dir=fx["env_dir"],
            api_socket_path=fx["api_sock_path"],
            agent_client=fx["agent"],
            user_groups_fn=fx["user_groups"],
            proc_net_tcp=fx["proc_tcp"],
            proc_net_tcp6=fx["proc_tcp6"],
            euid=0,
            firewall_runner=fx["fw_runner"],
            stdout=out_ro,
        )
        ro_checks = {c["id"]: c["status"] for c in json.loads(out_ro.getvalue())["checks"]}
        assert ro_checks["database.open"] == "SKIP"
    finally:
        _close_sockets(fx)
