"""Unit tests for BackupManager, LocalResticRepository, custody checks, helper flags, and tar-slip."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from hub.agent.backup import (
    BackupError,
    BackupManager,
    LocalResticRepository,
    _stream_into_subprocess_popen,
    iter_demuxed_docker_stream,
    validate_tar_stream,
)
from hub.agent.docker_inspect import LABEL_APP_ID, LABEL_COMPOSE_SERVICE, LABEL_MANAGED
from hub.agent.log_redactor import LineLogRedactor, compile_exact_secrets_pattern
from hub.agent.protocol import AgentErrorCode
from hub.agent.secrets_provider import SopsUnavailableError


def _make_pw_file(tmp_path: Path, name: str = "restic_pw", mode: int = 0o600, content: str = "SuperResticPass!99") -> Path:
    custody_dir = tmp_path / "custody"
    custody_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    pw = custody_dir / name
    pw.write_text(content, encoding="utf-8")
    os.chmod(pw, mode)
    return pw


def _make_tar_bytes(entries: list[tuple[str, str, bytes | str]]) -> bytes:
    """Build in-memory tar bytes. entry = (name, kind['reg'|'sym'|'lnk'|'fifo'|'dir'], content_or_link)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, kind, payload in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "reg":
                assert isinstance(payload, bytes)
                info.type = tarfile.REGTYPE
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            elif kind == "sym":
                info.type = tarfile.SYMTYPE
                info.linkname = str(payload)
                tf.addfile(info)
            elif kind == "lnk":
                info.type = tarfile.LNKTYPE
                info.linkname = str(payload)
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
    return buf.getvalue()


def _make_manager(
    tmp_path: Path,
    *,
    pw_file: Path | None = None,
    runner: Any = None,
    docker_factory: Any = None,
    secret_provider: Any = None,
    which_fn: Any = lambda _b: "/usr/bin/restic",
    disk_free: int = 10 * 1024 * 1024 * 1024,
    env: str = "development",
    repo_path: Path | None = None,
) -> tuple[BackupManager, Path, Path, Path, Path]:
    repo = repo_path or (tmp_path / "repo")
    staging = tmp_path / "staging"
    drill = tmp_path / "drill"
    cfg_dir = tmp_path / "config"
    runtime = tmp_path / "runtime"
    pw = pw_file or _make_pw_file(tmp_path)
    mgr = BackupManager(
        backend=LocalResticRepository(repo),
        password_file=pw,
        staging_dir=staging,
        restore_drill_dir=drill,
        config_dir=cfg_dir,
        agent_runtime_dir=runtime,
        forbidden_key_roots=(cfg_dir, repo, staging, drill, runtime),
        env=env,
        secret_provider=secret_provider,
        log_redactor=LineLogRedactor(),
        docker_client_factory=docker_factory,
        subprocess_runner=runner,
        which_fn=which_fn,
        disk_usage_fn=lambda _p: SimpleNamespace(free=disk_free),
    )
    return mgr, repo, staging, drill, cfg_dir


def test_boot_resilience_and_password_custody_rejections(tmp_path: Path) -> None:
    # 1. Boot-resilient when restic, repo, and password file are absent.
    mgr_missing, _, _, _, _ = _make_manager(
        tmp_path,
        pw_file=tmp_path / "does_not_exist",
        which_fn=lambda _b: None,
        runner=lambda *a, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b""),
    )
    st = mgr_missing.get_repo_status(repo_busy=False)
    assert st["restic_available"] is False
    assert st["password_custody_ok"] is False
    assert st["password_custody_error"] == "PASSWORD_FILE_MISSING"
    assert st["repo_initialized"] is False
    assert str(tmp_path) not in json.dumps(st)

    # 2. Reject symlink, 0644, 0640, empty, and forbidden location.
    real_pw = _make_pw_file(tmp_path, "real_pw", mode=0o600)
    sym_pw = tmp_path / "sym_pw"
    sym_pw.symlink_to(real_pw)
    assert _make_manager(tmp_path, pw_file=sym_pw)[0].get_repo_status()["password_custody_error"] == "PASSWORD_FILE_NOT_REGULAR"

    pw_644 = _make_pw_file(tmp_path, "pw_644", mode=0o644)
    assert _make_manager(tmp_path, pw_file=pw_644)[0].get_repo_status()["password_custody_error"] == "PASSWORD_FILE_UNSAFE_MODE"

    pw_640 = _make_pw_file(tmp_path, "pw_640", mode=0o640)
    assert _make_manager(tmp_path, pw_file=pw_640)[0].get_repo_status()["password_custody_error"] == "PASSWORD_FILE_UNSAFE_MODE"

    pw_empty = _make_pw_file(tmp_path, "pw_empty", mode=0o600, content="")
    assert _make_manager(tmp_path, pw_file=pw_empty)[0].get_repo_status()["password_custody_error"] == "PASSWORD_FILE_EMPTY"

    repo_dir = tmp_path / "repo_inside"
    repo_dir.mkdir(mode=0o700)
    pw_inside = repo_dir / "pw"
    pw_inside.write_text("secret", encoding="utf-8")
    os.chmod(pw_inside, 0o600)
    assert _make_manager(tmp_path, repo_path=repo_dir, pw_file=pw_inside)[0].get_repo_status()["password_custody_error"] == "PASSWORD_FILE_FORBIDDEN_LOCATION"


def test_init_repo_idempotent_and_refuses_unknown_nonempty_dir(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    envs: list[dict[str, str]] = []
    initialized = [False]

    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del timeout_s, stdin_bytes
        calls.append(list(argv))
        envs.append(dict(env))
        if "version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"restic 0.16.4 compiled", stderr=b"")
        if argv[1:3] == ["cat", "config"]:
            return SimpleNamespace(returncode=0 if initialized[0] else 10, stdout=b"{}", stderr=b"")
        if argv[1] == "init":
            initialized[0] = True
            return SimpleNamespace(returncode=0, stdout=b"created restic repository", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"unexpected")

    mgr, repo, _, _, _ = _make_manager(tmp_path, runner=_runner)
    with pytest.raises(BackupError):
        mgr.init_repo(confirm_init=False)

    res1 = mgr.init_repo(confirm_init=True)
    assert res1["initialized"] is True and res1["already_initialized"] is False
    assert (os.stat(repo).st_mode & 0o777) == 0o700
    assert all("SuperResticPass!99" not in " ".join(c) for c in calls)
    assert any("RESTIC_PASSWORD_FILE" in e for e in envs)

    # Idempotent re-init on initialized non-empty repo.
    (repo / "config").write_text("cfg", encoding="utf-8")
    res2 = mgr.init_repo(confirm_init=True)
    assert res2["initialized"] is True and res2["already_initialized"] is True

    # Non-empty unknown dir refused.
    unknown_repo = tmp_path / "unknown_repo"
    unknown_repo.mkdir(mode=0o700)
    (unknown_repo / "random.txt").write_text("hi", encoding="utf-8")
    initialized[0] = False
    mgr_u, _, _, _, _ = _make_manager(tmp_path, repo_path=unknown_repo, runner=_runner)
    with pytest.raises(BackupError) as exc_info:
        mgr_u.init_repo(confirm_init=True)
    assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_layer1_backup_symlink_rejections_and_excludes(tmp_path: Path) -> None:
    seen_argv: list[list[str]] = []

    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del env, timeout_s, stdin_bytes
        seen_argv.append(list(argv))
        if "version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"restic 0.16.4", stderr=b"")
        if "backup" in argv:
            summary = json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": "deadbeef12345678",
                    "total_bytes_processed": 4096,
                    "total_files_processed": 5,
                }
            )
            return SimpleNamespace(returncode=0, stdout=summary.encode("utf-8"), stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    mgr, repo, staging, _, cfg_dir = _make_manager(tmp_path, runner=_runner)
    repo.mkdir(mode=0o700)
    staged = staging / "bkp-1"
    staged.mkdir(parents=True, mode=0o700)
    (staged / "hub.db").write_bytes(b"sqlite")
    (staged / "manifest.json").write_text("{}", encoding="utf-8")
    caddy = cfg_dir / "caddy"
    (caddy / "staging").mkdir(parents=True)
    (caddy / "Caddyfile").write_text("{}", encoding="utf-8")
    (caddy / "staging" / "skip.caddy").write_text("skip", encoding="utf-8")
    sec = cfg_dir / "secrets"
    sec.mkdir(parents=True)
    (sec / "akira.enc.yaml").write_text("sops: {}", encoding="utf-8")
    (sec / "keys.txt").write_text("should-be-excluded", encoding="utf-8")

    res = mgr.run_backup(backup_id="bkp-1", layer="layer1", staging_subdir="bkp-1", tags=["layer1", "manual"])
    assert res["snapshot_id"] == "deadbeef12345678"
    assert res["size_bytes"] == 4096
    assert res["files_count"] == 5
    bkp_argv = next(a for a in seen_argv if "backup" in a)
    assert "keys.txt" in bkp_argv and "*.agekey" in bkp_argv and "**/caddy/staging/**" in bkp_argv
    assert not any("skip.caddy" in a for a in bkp_argv)
    assert not any(a.endswith("keys.txt") and "/" in a for a in bkp_argv)

    # Symlinked hub.db rejected!
    bad = staging / "bkp-sym"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{}", encoding="utf-8")
    (bad / "hub.db").symlink_to(staged / "hub.db")
    with pytest.raises(BackupError) as exc_info:
        mgr.run_backup(backup_id="bkp-sym", layer="layer1", staging_subdir="bkp-sym")
    assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_layer2_backup_helper_hardening_volume_checks_and_cleanup(tmp_path: Path) -> None:
    created_kwargs: list[dict[str, Any]] = []
    removed_flag = [False]
    tar_payload = _make_tar_bytes([("akira_data/file.txt", "reg", b"hello-vol")])

    class _FakeHelper:
        def attach_socket(self, params: dict[str, Any]):
            del params
            return io.BytesIO(tar_payload)

        def start(self):
            pass

        def wait(self, timeout: int = 60):
            del timeout
            return {"StatusCode": 0}

        def remove(self, force: bool = False):
            assert force is True
            removed_flag[0] = True

    class _FakeClient:
        def __init__(self, driver: str = "local", app_label: str = "akira"):
            self._driver = driver
            self._app_label = app_label

            class _Vols:
                def get(_s, _name: str):
                    return SimpleNamespace(
                        attrs={
                            "Driver": self._driver,
                            "Labels": {LABEL_MANAGED: "true", LABEL_APP_ID: self._app_label},
                        }
                    )

            class _Conts:
                def create(_s, **kwargs: Any):
                    created_kwargs.append(kwargs)
                    return _FakeHelper()

            self.volumes = _Vols()
            self.containers = _Conts()

        def close(self):
            pass

    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del env, timeout_s
        if "version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"restic 0.16.4", stderr=b"")
        if "--stdin" in argv:
            assert stdin_bytes == tar_payload
            summary = json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": "cafebabe00001111",
                    "total_bytes_processed": len(tar_payload),
                    "total_files_processed": 1,
                }
            )
            return SimpleNamespace(returncode=0, stdout=summary.encode("utf-8"), stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    mgr, repo, _, _, _ = _make_manager(tmp_path, runner=_runner, docker_factory=lambda: _FakeClient())
    repo.mkdir(mode=0o700)
    res = mgr.run_backup(backup_id="bkp-l2", layer="layer2", app_id="akira", volumes=["akira_data"])
    assert res["snapshot_id"] == "cafebabe00001111"
    assert removed_flag[0] is True
    kw = created_kwargs[0]
    assert kw["network_mode"] == "none"
    assert kw["read_only"] is True
    assert kw["cap_drop"] == ["ALL"]
    assert kw["security_opt"] == ["no-new-privileges:true"]
    assert kw["mem_limit"] == "128m"
    assert kw["memswap_limit"] == "128m"
    assert kw["nano_cpus"] == 1_000_000_000
    assert kw["pids_limit"] == 64
    assert kw["volumes"]["akira_data"]["mode"] == "ro"

    # Cross-app volume rejected!
    mgr_bad, _, _, _, _ = _make_manager(
        tmp_path,
        repo_path=repo,
        runner=_runner,
        docker_factory=lambda: _FakeClient(app_label="otherapp"),
    )
    with pytest.raises(BackupError) as exc_info:
        mgr_bad.run_backup(backup_id="bkp-bad", layer="layer2", app_id="akira", volumes=["akira_data"])
    assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_verify_app_volumes_resolves_compose_prefixed_volume_name(tmp_path: Path) -> None:
    class NotFound(Exception):
        __module__ = "docker.errors"

    class _Vols:
        def __init__(self, compose_vol_label: str | None = "app_data") -> None:
            self._compose_vol_label = compose_vol_label

        def get(self, name: str):
            if name == "hub-akira_app_data":
                labels = {LABEL_MANAGED: "true", LABEL_APP_ID: "akira"}
                if self._compose_vol_label is not None:
                    labels["com.docker.compose.volume"] = self._compose_vol_label
                return SimpleNamespace(attrs={"Driver": "local", "Labels": labels})
            raise NotFound(f"volume {name} not found")

    mgr, _, _, _, _ = _make_manager(tmp_path)
    resolved = mgr._verify_app_volumes(SimpleNamespace(volumes=_Vols("app_data")), "akira", ["app_data"])
    assert resolved == ["hub-akira_app_data"]

    with pytest.raises(BackupError) as exc_info:
        mgr._verify_app_volumes(SimpleNamespace(volumes=_Vols("other_vol")), "akira", ["app_data"])
    assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_create_extract_helper_sets_stdin_once_true() -> None:
    from hub.agent.backup import _create_extract_helper_container

    captured_cfg: dict[str, Any] = {}
    captured_hc: dict[str, Any] = {}

    class _Api:
        def create_host_config(self, **kwargs: Any):
            captured_hc.update(kwargs)
            return {"HostConfig": True}

        def create_container_config(self, **kwargs: Any):
            return dict(kwargs)

        def create_container_from_config(self, cfg: dict[str, Any]):
            captured_cfg.update(cfg)
            return {"Id": "cid-123"}

    class _Conts:
        def get(self, cid: str):
            return SimpleNamespace(id=cid)

    client = SimpleNamespace(api=_Api(), containers=_Conts())
    helper = _create_extract_helper_container(
        client,
        image="busybox:1.36",
        command=["tar", "-xf", "-", "-C", "/restore-dst", "--no-same-owner"],
        verified_vols=["hub-akira_data"],
        hardened_kwargs={
            "network_mode": "none",
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "mem_limit": "128m",
            "memswap_limit": "128m",
            "nano_cpus": 1_000_000_000,
            "pids_limit": 64,
            "tmpfs": {"/restore-dst": "rw,size=1m,noexec,nosuid,nodev"},
            "labels": {"lovshik.hub.ephemeral_backup": "true"},
        },
    )
    assert helper.id == "cid-123"
    assert captured_cfg["StdinOnce"] is True
    assert captured_cfg["stdin_open"] is True
    assert captured_hc["binds"] == ["hub-akira_data:/restore-dst/hub-akira_data:rw"]
    assert captured_hc["nano_cpus"] == 1_000_000_000


def test_pre_backup_hook_exec_redaction_timeout_and_fail_closed(tmp_path: Path) -> None:
    exec_create_kwargs: dict[str, Any] = {}

    class _FakeApi:
        def exec_create(self, cid: str, **kwargs: Any):
            del cid
            exec_create_kwargs.update(kwargs)
            return {"Id": "exec-1"}

        def exec_start(self, eid: str, stream: bool = True, demux: bool = True):
            del eid, stream, demux
            return iter([(b"dump ok HookSecret$42 " + (b"X" * 500), b"")])

        def exec_inspect(self, eid: str):
            del eid
            return {"ExitCode": 0}

    class _FakeClient:
        api = _FakeApi()

        class _C:
            def list(self, **_kwargs: Any):
                return [SimpleNamespace(id="cid-1")]

        containers = _C()

        def close(self):
            pass

    class _FakeSecrets:
        def get_secret_redaction_pattern(self, _app_id: str):
            return compile_exact_secrets_pattern(["HookSecret$42"])

    mgr, _, _, _, _ = _make_manager(
        tmp_path,
        docker_factory=lambda: _FakeClient(),
        secret_provider=_FakeSecrets(),
    )
    res = mgr.run_pre_backup_hook(
        app_id="akira",
        service="db",
        executable="redis-cli",
        args=["SAVE"],
        timeout_s=10,
    )
    assert res["executed"] is True and res["exit_code"] == 0 and res["timed_out"] is False
    assert "user" not in exec_create_kwargs
    assert "privileged" not in exec_create_kwargs
    assert "HookSecret$42" not in res["output_excerpt"]
    assert "[REDACTED]" in res["output_excerpt"]

    # Fail-closed when SOPS decryption fails.
    class _BrokenSecrets:
        def get_secret_redaction_pattern(self, _app_id: str):
            raise SopsUnavailableError("age key unavailable")

    mgr_broken, _, _, _, _ = _make_manager(
        tmp_path,
        docker_factory=lambda: _FakeClient(),
        secret_provider=_BrokenSecrets(),
    )
    with pytest.raises(BackupError) as exc_info:
        mgr_broken.run_pre_backup_hook(
            app_id="akira",
            service="db",
            executable="redis-cli",
            args=["SAVE"],
            timeout_s=10,
        )
    assert exc_info.value.code is AgentErrorCode.SOPS_UNAVAILABLE


def test_validate_tar_stream_rejects_tar_slip_links_devices_and_undeclared_vols() -> None:
    good = _make_tar_bytes([("vol_a/sub/f.txt", "reg", b"ok"), ("vol_a/link", "sym", "sub/f.txt")])
    assert validate_tar_stream(io.BytesIO(good), allowed_top_levels=frozenset({"vol_a"})) == (1, 2)

    bad_cases = [
        [("/etc/passwd", "reg", b"bad")],
        [("vol_a/../../etc/passwd", "reg", b"bad")],
        [("vol_a\\evil", "reg", b"bad")],
        [("vol_b/file", "reg", b"bad")],
        [("vol_a/pipe", "fifo", b"")],
        [("vol_a/escape_sym", "sym", "../../etc/passwd")],
        [("vol_a/abs_sym", "sym", "/etc/passwd")],
        [("vol_a/escape_lnk", "lnk", "vol_b/secret")],
    ]
    for entries in bad_cases:
        data = _make_tar_bytes(entries)
        with pytest.raises(BackupError) as exc_info:
            validate_tar_stream(io.BytesIO(data), allowed_top_levels=frozenset({"vol_a"}))
        assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_prune_check_and_restore_modes_and_layer_guards(tmp_path: Path) -> None:
    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del env, timeout_s, stdin_bytes
        if "forget" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([{"keep": [{"id": "a"}], "remove": [{"id": "b"}]}]).encode("utf-8"),
                stderr=b"",
            )
        if "check" in argv:
            return SimpleNamespace(returncode=0, stdout=b"no errors were found", stderr=b"")
        if "restore" in argv:
            target = Path(argv[argv.index("--target") + 1])
            (target / "hub.db").write_bytes(b"dbdata")
            (target / "manifest.json").write_text("{}", encoding="utf-8")
            (target / "akira.enc.yaml").write_text("sops: {}", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if "dump" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=_make_tar_bytes([("akira_data/a.txt", "reg", b"data")]),
                stderr=b"",
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    # Production modes apply 0750 / 0640.
    mgr, repo, _, drill, _ = _make_manager(tmp_path, runner=_runner, env="production")
    repo.mkdir(mode=0o700)

    with pytest.raises(BackupError):
        mgr.prune_backups(keep_last=1, keep_daily=0, keep_weekly=0, keep_monthly=0, dry_run=False, confirm_prune=False)
    p = mgr.prune_backups(keep_last=1, keep_daily=0, keep_weekly=0, keep_monthly=0, dry_run=True)
    assert p["kept_count"] == 1 and p["removed_count"] == 1
    assert mgr.check_repo(read_data_subset="5%")["ok"] is True

    with pytest.raises(BackupError):
        mgr.restore_backup(restore_job_id="r1", snapshot_id="abcdef12", target_layer="layer1", mode="live")
    with pytest.raises(BackupError):
        mgr.restore_backup(restore_job_id="r2", snapshot_id="abcdef12", target_layer="layer2", mode="stage", app_id="akira", target_volumes=["akira_data"])

    r_stage = mgr.restore_backup(restore_job_id="r3", snapshot_id="abcdef12", target_layer="layer1", mode="stage")
    assert r_stage["hub_db_present"] is True and r_stage["enc_yaml_count"] == 1
    assert "hub.db" in r_stage["checksums"]
    stage_dir = drill / "stage-r3"
    assert stat.S_IMODE(os.stat(stage_dir).st_mode) == 0o750
    assert stat.S_IMODE(os.stat(stage_dir / "hub.db").st_mode) == 0o640

    # Production drill dir gets 0770/0660 so hub-api (hub-ipc) can remove it in finally:;
    # parent restore-drills preserves setgid (2770).
    assert stat.S_IMODE(os.stat(drill).st_mode) == 0o2770
    r_drill = mgr.restore_backup(restore_job_id="r3-drill", snapshot_id="abcdef12", target_layer="layer1", mode="drill")
    assert r_drill["hub_db_present"] is True and r_drill["checksums"] == {}
    drill_target = drill / "r3-drill"
    assert stat.S_IMODE(os.stat(drill_target).st_mode) == 0o770
    assert stat.S_IMODE(os.stat(drill_target / "hub.db").st_mode) == 0o660
    assert stat.S_IMODE(os.stat(drill).st_mode) == 0o2770

    # Dev mode keeps 0700/0600 for both drill and stage.
    dev_mgr, dev_repo, _, dev_drill, _ = _make_manager(tmp_path / "dev", runner=_runner, env="development")
    dev_repo.mkdir(mode=0o700)
    dev_mgr.restore_backup(restore_job_id="d1", snapshot_id="abcdef12", target_layer="layer1", mode="drill")
    assert stat.S_IMODE(os.stat(dev_drill / "d1").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(dev_drill / "d1" / "hub.db").st_mode) == 0o600

    # Layer 2 drill validates tar stream cleanly without touching Docker.
    r_l2_drill = mgr.restore_backup(
        restore_job_id="r4",
        snapshot_id="abcdef12",
        target_layer="layer2",
        mode="drill",
        app_id="akira",
        target_volumes=["akira_data"],
    )
    assert r_l2_drill["tar_validated"] is True and r_l2_drill["files_count"] == 1


def test_backup_engine_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.agent.backup, hub.agent.backup_hooks, hub.agent.server; "
        "bad=[m for m in ('fastapi','starlette','sqlalchemy','sqlite3','hub.db.engine') if m in sys.modules]; "
        "assert not bad, f'Forbidden modules loaded: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def _docker_frame(stream_type: int, payload: bytes) -> bytes:
    return bytes([stream_type, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


class _ChunkedRecvStream:
    def __init__(self, data: bytes, chunk_sizes: list[int]) -> None:
        self._data = data
        self._pos = 0
        self._sizes = chunk_sizes
        self._idx = 0

    def recv(self, n: int) -> bytes:
        if self._pos >= len(self._data):
            return b""
        step = self._sizes[self._idx % len(self._sizes)]
        self._idx += 1
        take = min(n, step, len(self._data) - self._pos)
        out = self._data[self._pos : self._pos + take]
        self._pos += take
        return out


def test_iter_demuxed_docker_stream_split_frames_and_raw_passthrough() -> None:
    tar_payload = _make_tar_bytes([("akira_data/a.txt", "reg", b"alpha-beta-gamma")])
    part1 = tar_payload[:7]
    part2 = tar_payload[7:19]
    part3 = tar_payload[19:]
    muxed = (
        _docker_frame(2, b"warn: stderr-one\n")
        + _docker_frame(1, part1)
        + _docker_frame(2, b"warn: stderr-two\n")
        + _docker_frame(1, part2)
        + _docker_frame(0, b"ignored-stdin")
        + _docker_frame(1, part3)
    )
    # Split across tiny 3-byte and 5-byte recv() boundaries.
    stream = _ChunkedRecvStream(muxed, [3, 5])
    out = b"".join(iter_demuxed_docker_stream(stream, chunk_size=7))
    assert out == tar_payload
    assert b"stderr" not in out

    # Raw non-multiplexed stream passes through unchanged.
    raw_stream = _ChunkedRecvStream(tar_payload, [3, 5])
    raw_out = b"".join(iter_demuxed_docker_stream(raw_stream, chunk_size=11))
    assert raw_out == tar_payload

    # Truncated multiplexed payload fails loudly.
    truncated = _docker_frame(1, b"hello")[:10]
    with pytest.raises(BackupError) as exc_info:
        b"".join(iter_demuxed_docker_stream(_ChunkedRecvStream(truncated, [3, 5])))
    assert exc_info.value.code is AgentErrorCode.INTERNAL_ERROR


def test_stream_into_subprocess_popen_no_deadlock_large_pipes() -> None:
    tar_payload = _make_tar_bytes([("vol_a/big.bin", "reg", b"Z" * 16_384)])
    muxed = _docker_frame(2, b"noise" * 200) + _docker_frame(1, tar_payload)
    # Child emits >128 KiB stdout and >128 KiB stderr BEFORE reading all stdin.
    script = (
        "import sys; "
        "sys.stdout.buffer.write(b'O' * (150 * 1024)); sys.stdout.buffer.flush(); "
        "sys.stderr.buffer.write(b'E' * (150 * 1024)); sys.stderr.buffer.flush(); "
        "data = sys.stdin.buffer.read(); "
        "sys.stdout.buffer.write(f'LEN={len(data)}'.encode()); sys.stdout.buffer.flush()"
    )
    rc, stdout_b, stderr_b = _stream_into_subprocess_popen(
        [sys.executable, "-c", script],
        env={"PATH": os.environ.get("PATH", "")},
        raw_stream=_ChunkedRecvStream(muxed, [5, 13, 64]),
        timeout_s=15,
    )
    assert rc == 0
    assert stdout_b.endswith(f"LEN={len(tar_payload)}".encode())
    assert len(stdout_b) == 150 * 1024 + len(f"LEN={len(tar_payload)}")
    assert len(stderr_b) == 65_536  # capped cleanly


def test_streaming_layer2_live_restore_order_shutdown_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tar_payload = _make_tar_bytes([("akira_data/f.txt", "reg", b"restored-ok")])
    events: list[str] = []
    shutdown_calls: list[int] = []
    removed_helpers: list[str] = []

    class _FakeDumpProc:
        def __init__(self, argv: list[str], **_kwargs: Any) -> None:
            events.append("popen_dump")
            self.argv = argv
            self.stdout = io.BytesIO(tar_payload)
            self.stderr = io.BytesIO(b"")
            self.returncode = 0

        def wait(self, timeout: int | None = None) -> int:
            del timeout
            events.append("dump_wait")
            return 0

        def kill(self) -> None:
            self.returncode = -9

    class _FakeSock:
        def __init__(self) -> None:
            self.buf = bytearray()

        def sendall(self, data: bytes) -> None:
            self.buf.extend(data)

        def shutdown(self, how: int) -> None:
            shutdown_calls.append(how)
            events.append("sock_shutdown_wr")

        def close(self) -> None:
            events.append("sock_close")

    fake_sock = _FakeSock()

    class _FakeHelper:
        def __init__(self, kind: str, rc: int = 0) -> None:
            self._kind = kind
            self._rc = rc

        def attach_socket(self, params: dict[str, Any]):
            del params
            events.append(f"{self._kind}_attach")
            return fake_sock

        def start(self) -> None:
            events.append(f"{self._kind}_start")

        def wait(self, timeout: int = 60):
            del timeout
            events.append(f"{self._kind}_wait")
            return {"StatusCode": self._rc}

        def remove(self, force: bool = False) -> None:
            assert force is True
            removed_helpers.append(self._kind)

    extract_rc = [0]

    class _FakeClient:
        class _Vols:
            def get(_s, _name: str):
                return SimpleNamespace(
                    attrs={
                        "Driver": "local",
                        "Labels": {LABEL_MANAGED: "true", LABEL_APP_ID: "akira"},
                    }
                )

        class _Conts:
            def list(_s, **_kwargs: Any):
                return []

            def create(_s, **kwargs: Any):
                cmd = kwargs.get("command") or []
                if cmd and cmd[0] == "find":
                    events.append("clear_create")
                    return _FakeHelper("clear", rc=0)
                events.append("extract_create")
                return _FakeHelper("extract", rc=extract_rc[0])

        volumes = _Vols()
        containers = _Conts()

        def close(self) -> None:
            pass

    monkeypatch.setattr("hub.agent.backup.subprocess.Popen", _FakeDumpProc)

    # Use default subprocess_runner so streaming Popen path executes!
    mgr, repo, _, _, _ = _make_manager(tmp_path, runner=None, docker_factory=lambda: _FakeClient())
    repo.mkdir(mode=0o700)

    res = mgr.restore_backup(
        restore_job_id="live-1",
        snapshot_id="abcdef12",
        target_layer="layer2",
        mode="live",
        app_id="akira",
        target_volumes=["akira_data"],
    )
    assert res["tar_validated"] is True
    assert res["restored_volumes"] == ["akira_data"]
    assert bytes(fake_sock.buf) == tar_payload
    assert shutdown_calls == [socket.SHUT_WR]
    assert events.index("dump_wait") < events.index("clear_create")
    assert events.index("sock_shutdown_wr") < events.index("sock_close")
    assert "clear" in removed_helpers and "extract" in removed_helpers

    # Verify cleanup still runs when extract_helper exits non-zero.
    removed_helpers.clear()
    extract_rc[0] = 2
    with pytest.raises(BackupError) as exc_info:
        mgr.restore_backup(
            restore_job_id="live-2",
            snapshot_id="abcdef12",
            target_layer="layer2",
            mode="live",
            app_id="akira",
            target_volumes=["akira_data"],
        )
    assert exc_info.value.code is AgentErrorCode.INTERNAL_ERROR
    assert "clear" in removed_helpers and "extract" in removed_helpers


def test_pre_backup_hook_timeout_and_truncation(tmp_path: Path) -> None:
    block_ev = threading.Event()
    closed_flag = [False]

    class _BlockingStream:
        def __iter__(self):
            return self

        def __next__(self):
            block_ev.wait(timeout=5.0)
            raise StopIteration

        def close(self) -> None:
            closed_flag[0] = True
            block_ev.set()

    class _TimeoutApi:
        def exec_create(self, _cid: str, **_kwargs: Any):
            return {"Id": "exec-timeout"}

        def exec_start(self, _eid: str, stream: bool = True, demux: bool = True):
            del stream, demux
            return _BlockingStream()

        def exec_inspect(self, _eid: str):
            return {"ExitCode": 0}

    class _Client:
        def __init__(self, api_obj: Any) -> None:
            self.api = api_obj

            class _C:
                def list(_s, **_kw: Any):
                    return [SimpleNamespace(id="cid-1")]

            self.containers = _C()

        def close(self) -> None:
            pass

    mgr_t, _, _, _, _ = _make_manager(tmp_path, docker_factory=lambda: _Client(_TimeoutApi()))
    t_res = mgr_t.run_pre_backup_hook(
        app_id="akira",
        service="db",
        executable="redis-cli",
        args=["SAVE"],
        timeout_s=1,
    )
    assert t_res["timed_out"] is True
    assert t_res["exit_code"] is None
    assert closed_flag[0] is True

    class _LargeApi:
        def exec_create(self, _cid: str, **_kwargs: Any):
            return {"Id": "exec-big"}

        def exec_start(self, _eid: str, stream: bool = True, demux: bool = True):
            del stream, demux
            return iter([(b"A" * 70_000, b"")])

        def exec_inspect(self, _eid: str):
            return {"ExitCode": 0}

    mgr_b, _, _, _, _ = _make_manager(tmp_path, docker_factory=lambda: _Client(_LargeApi()))
    b_res = mgr_b.run_pre_backup_hook(
        app_id="akira",
        service="db",
        executable="redis-cli",
        args=["SAVE"],
        timeout_s=5,
    )
    assert b_res["timed_out"] is False
    assert b_res["output_truncated"] is True
    assert len(b_res["output_excerpt"].encode("utf-8")) <= 65_536


def test_layer1_restore_drill_dir_mode_under_restrictive_umask_and_symlink_config_dir(tmp_path: Path) -> None:
    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del env, timeout_s, stdin_bytes
        if "version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"restic 0.16.4", stderr=b"")
        if "restore" in argv:
            target = Path(argv[argv.index("--target") + 1])
            (target / "hub.db").write_bytes(b"db")
            (target / "manifest.json").write_text("{}", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    old_umask = os.umask(0o077)
    try:
        mgr_prod, repo_prod, _, drill_prod, _ = _make_manager(
            tmp_path / "prod", runner=_runner, env="production"
        )
        repo_prod.mkdir(mode=0o700)
        mgr_prod.restore_backup(restore_job_id="u1", snapshot_id="abcdef12", target_layer="layer1", mode="drill")
        assert stat.S_IMODE(os.stat(drill_prod).st_mode) == 0o2770
        assert stat.S_IMODE(os.stat(drill_prod / "u1").st_mode) == 0o770
        assert stat.S_IMODE(os.stat(drill_prod / "u1" / "hub.db").st_mode) == 0o660

        mgr_dev, repo_dev, _, drill_dev, _ = _make_manager(
            tmp_path / "dev", runner=_runner, env="development"
        )
        repo_dev.mkdir(mode=0o700)
        mgr_dev.restore_backup(restore_job_id="u2", snapshot_id="abcdef12", target_layer="layer1", mode="drill")
        assert stat.S_IMODE(os.stat(drill_dev).st_mode) == 0o700
    finally:
        os.umask(old_umask)

    # Symlinked config_dir rejected in Layer 1 backup.
    real_cfg = tmp_path / "real_cfg"
    real_cfg.mkdir()
    sym_cfg = tmp_path / "sym_cfg"
    sym_cfg.symlink_to(real_cfg)
    repo_s = tmp_path / "repo_s"
    repo_s.mkdir(mode=0o700)
    staging_s = tmp_path / "staging_s"
    staged_s = staging_s / "bkp-s"
    staged_s.mkdir(parents=True, mode=0o700)
    (staged_s / "hub.db").write_bytes(b"db")
    (staged_s / "manifest.json").write_text("{}", encoding="utf-8")
    mgr_sym = BackupManager(
        backend=LocalResticRepository(repo_s),
        password_file=_make_pw_file(tmp_path / "pw_s"),
        staging_dir=staging_s,
        restore_drill_dir=tmp_path / "drill_s",
        config_dir=sym_cfg,
        agent_runtime_dir=tmp_path / "rt_s",
        forbidden_key_roots=(),
        subprocess_runner=_runner,
        which_fn=lambda _b: "/usr/bin/restic",
        disk_usage_fn=lambda _p: SimpleNamespace(free=10 * 1024 * 1024 * 1024),
    )
    with pytest.raises(BackupError) as exc_info:
        mgr_sym.run_backup(backup_id="bkp-s", layer="layer1", staging_subdir="bkp-s")
    assert exc_info.value.code is AgentErrorCode.SECURITY_VIOLATION


def test_s3_offsite_init_copy_check_prune_restore_and_secret_redaction(tmp_path: Path) -> None:
    from hub.agent.backup import S3ResticRepository

    ak = "AKIASECRETKEYTEST01"
    sk = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYSECRET99"
    tok = "FwoGZXIvYXdzESESSIONTOKEN9988"

    custody = tmp_path / "custody"
    custody.mkdir(mode=0o700)
    pw = custody / "restic_pw"
    pw.write_text("RepoPass!99", encoding="utf-8")
    os.chmod(pw, 0o600)
    creds = custody / "s3.env"
    creds.write_text(
        f"AWS_ACCESS_KEY_ID={ak}\n"
        f"AWS_SECRET_ACCESS_KEY={sk}\n"
        f"AWS_SESSION_TOKEN={tok}\n"
        "AWS_DEFAULT_REGION=auto\n",
        encoding="utf-8",
    )
    os.chmod(creds, 0o600)

    local_repo = tmp_path / "repo"
    local_repo.mkdir(mode=0o700)
    (local_repo / "config").write_text("cfg", encoding="utf-8")

    s3_repo = S3ResticRepository(
        endpoint_url="https://s3.example.invalid",
        bucket="lovshik-offsite",
        prefix="prod",
        region="us-east-1",
        credentials_file=creds,
        forbidden_key_roots=(tmp_path / "cfg", local_repo),
    )

    seen_calls: list[tuple[list[str], dict[str, str]]] = []
    s3_initialized = [False]
    snap_phase = ["before"]
    fail_copy = [False]

    src_id_1 = "11111111aaaa000011111111aaaa000011111111aaaa000011111111aaaa0000"
    src_id_2 = "22222222bbbb000022222222bbbb000022222222bbbb000022222222bbbb0000"
    tgt_id_1 = "aaaa1111cccc0000aaaa1111cccc0000aaaa1111cccc0000aaaa1111cccc0000"
    tgt_id_2 = "bbbb2222dddd0000bbbb2222dddd0000bbbb2222dddd0000bbbb2222dddd0000"

    def _runner(argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
        del timeout_s, stdin_bytes
        seen_calls.append((list(argv), dict(env)))
        if argv[1] == "version":
            return SimpleNamespace(returncode=0, stdout=b"restic 0.16.4", stderr=b"")
        if argv[1:3] == ["cat", "config"]:
            if env.get("RESTIC_REPOSITORY", "").startswith("s3:"):
                return SimpleNamespace(returncode=0 if s3_initialized[0] else 10, stdout=b"{}", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
        if argv[1] == "init":
            assert "--copy-chunker-params" in argv
            assert "--from-repo" in argv
            assert env.get("AWS_ACCESS_KEY_ID") == ak
            assert env.get("AWS_SECRET_ACCESS_KEY") == sk
            assert env.get("AWS_SESSION_TOKEN") == tok
            assert env.get("AWS_DEFAULT_REGION") == "auto"
            s3_initialized[0] = True
            return SimpleNamespace(returncode=0, stdout=b"created", stderr=b"")
        if argv[1:3] == ["snapshots", "--json"]:
            if env.get("RESTIC_REPOSITORY", "").startswith("s3:"):
                if snap_phase[0] == "before":
                    data = [{"id": tgt_id_1, "original": src_id_1}]
                else:
                    data = [
                        {"id": tgt_id_1, "original": src_id_1},
                        {"id": tgt_id_2, "original": src_id_2},
                    ]
                return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode("utf-8"), stderr=b"")
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([{"id": src_id_1}, {"id": src_id_2}]).encode("utf-8"),
                stderr=b"",
            )
        if argv[1] == "copy":
            if fail_copy[0]:
                return SimpleNamespace(
                    returncode=1,
                    stdout=f"copy error key={ak} secret={sk}".encode("utf-8"),
                    stderr=f"auth failed token={tok}".encode("utf-8"),
                )
            snap_phase[0] = "after"
            return SimpleNamespace(
                returncode=0,
                stdout=f"copied using {ak} / {sk} / {tok}".encode("utf-8"),
                stderr=b"",
            )
        if argv[1] == "check":
            return SimpleNamespace(
                returncode=0,
                stdout=f"no errors key={ak} sec={sk} tok={tok}".encode("utf-8"),
                stderr=b"",
            )
        if argv[1] == "forget":
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([{"keep": [{"id": tgt_id_2}], "remove": [{"id": tgt_id_1}]}]).encode("utf-8"),
                stderr=b"",
            )
        if argv[1] == "restore":
            target = Path(argv[argv.index("--target") + 1])
            (target / "hub.db").write_bytes(b"db")
            (target / "manifest.json").write_text("{}", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"unexpected")

    mgr = BackupManager(
        backend=LocalResticRepository(local_repo),
        password_file=pw,
        staging_dir=tmp_path / "staging",
        restore_drill_dir=tmp_path / "drill",
        config_dir=tmp_path / "cfg",
        agent_runtime_dir=tmp_path / "rt",
        forbidden_key_roots=(tmp_path / "cfg", local_repo),
        env="production",
        log_redactor=LineLogRedactor(),
        subprocess_runner=_runner,
        which_fn=lambda _b: "/usr/bin/restic",
        disk_usage_fn=lambda _p: SimpleNamespace(free=10 * 1024 * 1024 * 1024),
        s3_backend=s3_repo,
    )

    # Status before S3 init reports offsite metadata without secrets.
    st_pre = mgr.get_repo_status()
    assert st_pre["offsite"]["enabled"] is True
    assert st_pre["offsite"]["credentials_custody_ok"] is True
    assert st_pre["offsite"]["repo_initialized"] is False
    assert st_pre["offsite"]["endpoint_host"] == "s3.example.invalid"
    for secret in (ak, sk, tok):
        assert secret not in json.dumps(st_pre)

    # Init S3 with --copy-chunker-params.
    init_res = mgr.init_repo(confirm_init=True, repo_backend="s3")
    assert init_res["backend"] == "s3" and init_res["initialized"] is True

    # Copy reports src_id_2 copied -> tgt_id_2, src_id_1 skipped via original match, secrets scrubbed!
    sync_res = mgr.sync_backup_offsite(snapshot_ids=[src_id_1, src_id_2])
    assert sync_res["copied"] == [{"source_snapshot_id": src_id_2, "target_snapshot_id": tgt_id_2}]
    assert sync_res["copied_count"] == 1
    assert sync_res["skipped_count"] == 1
    for secret in (ak, sk, tok):
        assert secret not in sync_res["output_excerpt"]
    assert "[REDACTED]" in sync_res["output_excerpt"]

    # Check, prune, and restore with repo_backend="s3" scrub secrets and target s3:.
    chk_res = mgr.check_repo(read_data_subset="5%", repo_backend="s3")
    assert chk_res["ok"] is True
    for secret in (ak, sk, tok):
        assert secret not in chk_res["summary_excerpt"]
    pr_res = mgr.prune_backups(keep_last=1, keep_daily=0, keep_weekly=0, keep_monthly=0, dry_run=True, repo_backend="s3")
    assert pr_res["kept_count"] == 1 and pr_res["removed_count"] == 1
    rst_res = mgr.restore_backup(restore_job_id="s3-r1", snapshot_id=tgt_id_2, target_layer="layer1", mode="drill", repo_backend="s3")
    assert rst_res["hub_db_present"] is True

    # Failing S3 copy redacts all AWS credentials from error message.
    fail_copy[0] = True
    with pytest.raises(BackupError) as exc_info:
        mgr.sync_backup_offsite(snapshot_ids=[src_id_2])
    for secret in (ak, sk, tok):
        assert secret not in str(exc_info.value)

    # Zero AWS credentials ever appeared on CLI argv.
    for argv, _env in seen_calls:
        joined = " ".join(argv)
        for secret in (ak, sk, tok):
            assert secret not in joined


def test_list_repo_snapshots_rejects_malformed_and_non_list_json(tmp_path: Path) -> None:
    def _make(stdout_bytes: bytes) -> BackupManager:
        def _runner(_argv: list[str], *, env: dict[str, str], timeout_s: int, stdin_bytes: bytes | None = None):
            del env, timeout_s, stdin_bytes
            return SimpleNamespace(returncode=0, stdout=stdout_bytes, stderr=b"")

        mgr, _, _, _, _ = _make_manager(tmp_path, runner=_runner)
        return mgr

    assert _make(b"   \n")._list_repo_snapshots(env={}, transient_creds={}) == []
    for bad in (b"{not json", b'{"id": "abc"}'):
        with pytest.raises(BackupError, match="invalid JSON") as exc_info:
            _make(bad)._list_repo_snapshots(env={}, transient_creds={})
        assert exc_info.value.code is AgentErrorCode.INTERNAL_ERROR
