"""Unit tests for SopsAgeSecretProvider, PerAppSecretLock, compose scrubbing, and redaction."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

from hub.agent.compose import (
    ComposeExecutionError,
    StackManager,
    _CmdResult,
    _format_env_file,
    _sanitize_and_truncate_log_tail,
)
from hub.agent.protocol import (
    AgentErrorCode,
    AgentOp,
    AgentRequest,
    DeployStackParams,
    EffectiveConfig,
    PurgeStackParams,
    SourceSpec,
    UpsertSecretsParams,
)
from hub.agent.secrets_provider import (
    MAX_SECRET_KEYS_PER_APP,
    MAX_SECRET_VALUE_BYTES,
    MissingRequiredSecretsError,
    PerAppSecretLock,
    SopsAgeSecretProvider,
    SopsOperationError,
    SopsUnavailableError,
    validate_secret_app_id,
    validate_secret_key_name,
    validate_secret_value,
)
from hub.agent.server import AgentServer, AgentServerConfig

_TEST_RECIPIENT = "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"


def _make_fake_sops_runner(*, available: bool = True):
    """In-memory mock runner implementing sops --version/--encrypt/--decrypt via /dev/stdin."""
    calls: list[dict[str, object]] = []

    def _run(argv: list[str], *, input_bytes: bytes | None = None, env: dict[str, str], timeout_s: int):
        calls.append({"argv": list(argv), "input_bytes": input_bytes, "env": dict(env), "timeout_s": timeout_s})
        if "--version" in argv:
            return SimpleNamespace(returncode=0 if available else 127, stdout=b"sops 3.13.3\n[warning] dep", stderr=b"")
        if "--encrypt" in argv:
            assert input_bytes is not None
            data = json.loads(input_bytes.decode("utf-8"))
            enc_doc = {k: f"ENC[AES256_GCM,data:{v[::-1]}]" for k, v in data.items()}
            enc_doc["sops"] = {"version": "3.13.3", "age": [{"recipient": _TEST_RECIPIENT}]}
            return SimpleNamespace(returncode=0, stdout=yaml.safe_dump(enc_doc).encode("utf-8"), stderr=b"")
        if "--decrypt" in argv:
            assert input_bytes is not None
            doc = yaml.safe_load(input_bytes.decode("utf-8"))
            out: dict[str, str] = {}
            for k, v in doc.items():
                if k == "sops":
                    continue
                inner = v.removeprefix("ENC[AES256_GCM,data:").removesuffix("]")
                out[k] = inner[::-1]
            return SimpleNamespace(returncode=0, stdout=json.dumps(out).encode("utf-8"), stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"unexpected")

    return _run, calls


def _make_key(tmp_path: Path, name: str = "keys.txt", mode: int = 0o600) -> Path:
    key_dir = tmp_path / "age_custody"
    key_dir.mkdir(mode=0o700, exist_ok=True)
    key_file = key_dir / name
    key_file.write_text("AGE-SECRET-KEY-TESTPLACEHOLDER", encoding="utf-8")
    os.chmod(key_file, mode)
    return key_file


def test_boot_resilience_when_sops_and_paths_missing(tmp_path: Path) -> None:
    runner, _calls = _make_fake_sops_runner(available=False)
    provider = SopsAgeSecretProvider(
        secrets_dir=tmp_path / "nonexistent-secrets",
        sops_binary="missing-sops",
        age_key_file=tmp_path / "missing-keys.txt",
        age_recipients=(),
        subprocess_runner=runner,
    )
    meta = provider.list_keys("akira")
    assert meta["configured_keys"] == []
    assert meta["file_exists"] is False
    assert meta["sops_available"] is False
    assert meta["age_key_ready"] is False
    with pytest.raises(SopsUnavailableError):
        provider.upsert_secrets("akira", {"DB_PASSWORD": "secret"})


def test_key_custody_and_symlink_rejections(tmp_path: Path) -> None:
    runner, _calls = _make_fake_sops_runner(available=True)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o750)

    # 1. Mode 0644 rejected
    bad_mode_key = _make_key(tmp_path, "world.txt", mode=0o644)
    p_bad_mode = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=bad_mode_key,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )
    assert p_bad_mode.list_keys("akira")["age_key_ready"] is False
    with pytest.raises(SopsUnavailableError):
        p_bad_mode.upsert_secrets("akira", {"DB_PASSWORD": "x"})

    # 2. Symlinked key rejected
    good_key = _make_key(tmp_path, "real.txt", mode=0o600)
    sym_key = tmp_path / "age_custody" / "link.txt"
    sym_key.symlink_to(good_key)
    p_sym = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=sym_key,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )
    assert p_sym.list_keys("akira")["age_key_ready"] is False

    # 3. Key inside forbidden root rejected
    forbidden_root = tmp_path / "repo"
    forbidden_root.mkdir()
    inside_key = forbidden_root / "keys.txt"
    inside_key.write_text("placeholder", encoding="utf-8")
    os.chmod(inside_key, 0o600)
    p_inside = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=inside_key,
        age_recipients=(_TEST_RECIPIENT,),
        forbidden_key_roots=(forbidden_root,),
        subprocess_runner=runner,
    )
    assert p_inside.list_keys("akira")["age_key_ready"] is False

    # 4. World-accessible secrets_dir rejected
    open_dir = tmp_path / "open_secrets"
    open_dir.mkdir()
    os.chmod(open_dir, 0o755)
    p_open_dir = SopsAgeSecretProvider(
        secrets_dir=open_dir,
        age_key_file=good_key,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )
    with pytest.raises(SopsUnavailableError):
        p_open_dir.list_keys("akira")

    # 5. Symlinked <app_id>.enc.yaml rejected
    real_file = tmp_path / "outside.enc.yaml"
    real_file.write_text("sops: {}\n", encoding="utf-8")
    sym_enc = secrets_dir / "akira.enc.yaml"
    sym_enc.symlink_to(real_file)
    p_sym_enc = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=good_key,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )
    with pytest.raises(SopsUnavailableError):
        p_sym_enc.list_keys("akira")


@pytest.mark.parametrize("bad_app", ["../etc", "AKIRA", "a", "a/b", "akira\x00"])
def test_validation_rejects_bad_app_id(bad_app: str) -> None:
    with pytest.raises(ValueError):
        validate_secret_app_id(bad_app)


@pytest.mark.parametrize(
    "bad_key",
    ["lower", "1BAD", "BAD-KEY", "PATH", "HOME", "LD_PRELOAD", "DOCKER_HOST", "GIT_SSH", "SOPS_AGE_KEY", "HUB_ENV"],
)
def test_validation_rejects_bad_or_reserved_key_name(bad_key: str) -> None:
    with pytest.raises(ValueError):
        validate_secret_key_name(bad_key)


@pytest.mark.parametrize("bad_val", [123, "a\nb", "a\rb", "a\x00b", "x" * (MAX_SECRET_VALUE_BYTES + 1)])
def test_validation_rejects_bad_secret_value(bad_val: object) -> None:
    with pytest.raises(ValueError):
        validate_secret_value(bad_val, key_name="DB_PASSWORD")


def test_upsert_list_resolve_delete_roundtrip_zero_plaintext_and_merge_limit(tmp_path: Path) -> None:
    runner, calls = _make_fake_sops_runner(available=True)
    key_file = _make_key(tmp_path)
    secrets_dir = tmp_path / "secrets"
    provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=key_file,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )

    up1 = provider.upsert_secrets("akira", {"DB_PASSWORD": "p@ss$WORD!#123", "API_TOKEN": "tok-1"})
    assert up1["configured_keys"] == ["API_TOKEN", "DB_PASSWORD"]
    assert up1["file_exists"] is True

    enc_path = secrets_dir / "akira.enc.yaml"
    assert enc_path.is_file()
    assert (os.lstat(enc_path).st_mode & 0o777) == 0o600
    assert "p@ss$WORD!#123" not in enc_path.read_text(encoding="utf-8")
    assert any("--encrypt" in c["argv"] and "/dev/stdin" in c["argv"] for c in calls)

    # list_keys MUST NOT invoke --decrypt
    decrypt_count_before = sum(1 for c in calls if "--decrypt" in c["argv"])
    ls = provider.list_keys("akira")
    decrypt_count_after = sum(1 for c in calls if "--decrypt" in c["argv"])
    assert ls["configured_keys"] == ["API_TOKEN", "DB_PASSWORD"]
    assert "sops" not in ls["configured_keys"]
    assert decrypt_count_after == decrypt_count_before

    # resolve_secrets returns both required and optional secrets
    resolved = provider.resolve_secrets("akira", ["DB_PASSWORD"])
    assert resolved == {"DB_PASSWORD": "p@ss$WORD!#123", "API_TOKEN": "tok-1"}
    with pytest.raises(MissingRequiredSecretsError) as exc_info:
        provider.resolve_secrets("akira", ["DB_PASSWORD", "MISSING_KEY"])
    assert exc_info.value.missing_keys == ("MISSING_KEY",)

    # Exceeding 64 merged keys rejected cleanly
    overflow = {f"EXTRA_{i}": "v" for i in range(MAX_SECRET_KEYS_PER_APP - 1)}
    with pytest.raises(ValueError, match="cannot exceed"):
        provider.upsert_secrets("akira", overflow)

    # delete_secret preserves remaining key, then unlinks when last key removed
    d1 = provider.delete_secret("akira", "API_TOKEN")
    assert d1["deleted"] is True
    assert d1["configured_keys"] == ["DB_PASSWORD"]
    assert enc_path.exists()

    d_noop = provider.delete_secret("akira", "NONEXISTENT")
    assert d_noop["deleted"] is False

    d2 = provider.delete_secret("akira", "DB_PASSWORD")
    assert d2["deleted"] is True
    assert d2["file_exists"] is False
    assert not enc_path.exists()


def test_sops_operation_error_does_not_leak_payload(tmp_path: Path) -> None:
    def _failing_runner(argv, **_kwargs):
        if "--version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"sops 3.13.3", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"LEAK-SECRET-VALUE-999")

    key_file = _make_key(tmp_path)
    provider = SopsAgeSecretProvider(
        secrets_dir=tmp_path / "secrets",
        age_key_file=key_file,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=_failing_runner,
    )
    with pytest.raises(SopsOperationError) as exc_info:
        provider.upsert_secrets("akira", {"DB_PASSWORD": "LEAK-SECRET-VALUE-999"})
    assert "LEAK-SECRET-VALUE-999" not in str(exc_info.value)


def test_per_app_secret_lock_serializes_same_app() -> None:
    lock = PerAppSecretLock()
    events: list[str] = []

    def _worker(name: str) -> None:
        with lock.acquire("akira"):
            events.append(f"{name}-start")
            time.sleep(0.05)
            events.append(f"{name}-end")

    t1 = threading.Thread(target=_worker, args=("t1",))
    t2 = threading.Thread(target=_worker, args=("t2",))
    t1.start()
    time.sleep(0.01)
    t2.start()
    t1.join()
    t2.join()
    assert events in (
        ["t1-start", "t1-end", "t2-start", "t2-end"],
        ["t2-start", "t2-end", "t1-start", "t1-end"],
    )


def test_compose_env_escaping_secret_override_scrubbing_and_purge(tmp_path: Path) -> None:
    env_text = _format_env_file({"DB_PASS": 'p@ss$WORD!#123\\"x'})
    assert env_text == 'DB_PASS="p@ss$$WORD!#123\\\\\\"x"\n'

    scrubbed = _sanitize_and_truncate_log_tail(
        "connecting with p@ss$WORD!#123 and escaped p@ss$$WORD!#123 ok",
        secret_values=("p@ss$WORD!#123",),
    )
    assert "p@ss$WORD!#123" not in scrubbed
    assert "p@ss$$WORD!#123" not in scrubbed
    assert scrubbed.count("[REDACTED]") == 2

    # StackManager overrides env_defaults, scrubs failing log_tail, and honors purge remove_secrets
    runner, _calls = _make_fake_sops_runner(available=True)
    key_file = _make_key(tmp_path)
    secret_lock = PerAppSecretLock()
    secrets_dir = tmp_path / "secrets"
    secret_provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=key_file,
        age_recipients=(_TEST_RECIPIENT,),
        secret_lock=secret_lock,
        subprocess_runner=runner,
    )
    secret_provider.upsert_secrets("akira", {"LOG_LEVEL": "ultra-secret-val-99"})

    projects_root = tmp_path / "projects"
    app_dir = projects_root / "akira"
    app_dir.mkdir(parents=True)
    compose_yaml = "services:\n  web:\n    image: alpine:3.20\n"
    (app_dir / "compose.yaml").write_text(compose_yaml, encoding="utf-8")
    manifest_yaml = """
schema_version: "1.0"
app:
  id: akira
  name: Akira
  source:
    type: git
    repository_url: https://github.com/example/akira.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
env:
  defaults:
    LOG_LEVEL: info
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10
"""
    seen_env_contents: list[str] = []

    def _compose_runner(argv, **_kwargs):
        if "--env-file" in argv:
            env_file = Path(argv[argv.index("--env-file") + 1])
            seen_env_contents.append(env_file.read_text(encoding="utf-8"))
        if "config" in argv:
            return _CmdResult(
                0,
                json.dumps(
                    {
                        "services": {
                            "web": {
                                "image": "alpine:3.20",
                                "mem_limit": str(256 * 1024 * 1024),
                                "memswap_limit": str(256 * 1024 * 1024),
                                "cpus": 0.5,
                                "pids_limit": 256,
                            }
                        }
                    }
                ),
                "",
            )
        if "up" in argv:
            return _CmdResult(1, "", "boom ultra-secret-val-99 leaked")
        return _CmdResult(0, "", "")

    class _FakeDocker:
        def close(self):
            pass

        class _Listable:
            def list(self, **_kwargs):
                return []

        containers = _Listable()
        volumes = _Listable()
        networks = _Listable()
        images = _Listable()

    mgr = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=tmp_path / "runtime",
        git_keys_dir=tmp_path / "git_keys",
        secret_provider=secret_provider,
        secret_lock=secret_lock,
        compose_runner=_compose_runner,
        docker_client_factory=lambda: _FakeDocker(),
    )
    params = DeployStackParams(
        action="restart",
        app_row_id="row-1",
        app_id="akira",
        deployment_id="dep-123456",
        source=SourceSpec(
            type="git",
            source_url="https://github.com/example/akira.git",
            source_ref="main",
            pinned_revision="a" * 40,
        ),
        manifest_yaml=manifest_yaml,
        compose_yaml=compose_yaml,
        effective_config=EffectiveConfig(
            memory_mb=256,
            cpus=0.5,
            internal_port=8000,
            entrypoint_service="web",
            env_defaults={"LOG_LEVEL": "info"},
        ),
        pinned_image_tags={"web": "lovshik-hub/akira/web:abcdef123456"},
    )
    with pytest.raises(ComposeExecutionError) as exc_info:
        mgr.deploy_stack(params)
    assert 'LOG_LEVEL="ultra-secret-val-99"' in seen_env_contents[0]
    assert "ultra-secret-val-99" not in exc_info.value.details["log_tail"]
    assert "[REDACTED]" in exc_info.value.details["log_tail"]

    # purge_stack(remove_secrets=False) preserves file; True deletes it
    enc_path = secrets_dir / "akira.enc.yaml"
    res_keep = mgr.purge_stack(PurgeStackParams(app_row_id="row-1", app_id="akira", remove_secrets=False))
    assert res_keep["removed_secrets_file"] is False
    assert enc_path.exists()

    res_del = mgr.purge_stack(PurgeStackParams(app_row_id="row-1", app_id="akira", remove_secrets=True))
    assert res_del["removed_secrets_file"] is True
    assert not enc_path.exists()


def test_agent_server_redacts_secret_repr_and_validation_errors(tmp_path: Path) -> None:
    p = UpsertSecretsParams(app_id="akira", secrets={"DB_PASSWORD": "super-secret-value-xyz"})
    assert "super-secret-value-xyz" not in repr(p)

    req = AgentRequest(
        request_id="req_1",
        op=AgentOp.UPSERT_SECRETS.value,
        params={"app_id": "akira", "secrets": {"DB_PASSWORD": "super-secret-value-xyz"}},
    )
    assert "super-secret-value-xyz" not in repr(req)

    cfg = AgentServerConfig(
        socket_path=tmp_path / "agent.sock",
        runtime_dir=tmp_path / "rt",
        env="development",
        allowed_peer_uids=frozenset({os.getuid()}),
    )
    runner, _calls = _make_fake_sops_runner(available=True)
    provider = SopsAgeSecretProvider(
        secrets_dir=tmp_path / "secrets",
        age_key_file=_make_key(tmp_path),
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
    )
    server = AgentServer(cfg, secret_provider=provider)
    bad_req = AgentRequest(
        request_id="req_bad",
        op=AgentOp.UPSERT_SECRETS.value,
        params={"app_id": "akira", "secrets": {"bad-key": "super-secret-value-xyz"}},
    )
    resp = server._dispatch(bad_req, time.monotonic())
    assert resp.ok is False
    assert resp.error is not None
    assert resp.error.code == AgentErrorCode.INVALID_REQUEST
    assert "super-secret-value-xyz" not in resp.model_dump_json()


def test_plane_separation_secrets_never_import_docker() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    for path in (
        repo_root / "hub" / "secrets" / "service.py",
        repo_root / "hub" / "api" / "routes" / "secrets.py",
    ):
        text = path.read_text(encoding="utf-8")
        assert "import docker" not in text
        assert "from docker" not in text


def test_secret_redaction_cache_hit_miss_invalidation_and_fail_closed(tmp_path: Path) -> None:
    runner, calls = _make_fake_sops_runner(available=True)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o750)
    key_file = _make_key(tmp_path)
    provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=key_file,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=runner,
        cache_ttl_s=0.15,
    )

    # Absent .enc.yaml -> returns None without calling sops decrypt.
    assert provider.get_secret_redaction_pattern("akira") is None
    assert not any("--decrypt" in c["argv"] for c in calls)

    # Upsert -> first pattern call decrypts once, second hits cache.
    provider.upsert_secrets("akira", {"DB_PASSWORD": "SecretValueAlpha1"})
    calls.clear()
    pat1 = provider.get_secret_redaction_pattern("akira")
    assert pat1 is not None and pat1.search("SecretValueAlpha1") is not None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 1

    pat2 = provider.get_secret_redaction_pattern("akira")
    assert pat2 is pat1
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 1

    # TTL expiry forces re-decrypt.
    time.sleep(0.18)
    pat3 = provider.get_secret_redaction_pattern("akira")
    assert pat3 is not None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 2

    # mtime_ns bump forces re-decrypt.
    enc_path = secrets_dir / "akira.enc.yaml"
    st = os.lstat(enc_path)
    os.utime(enc_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    pat4 = provider.get_secret_redaction_pattern("akira")
    assert pat4 is not None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 3

    # upsert invalidates cache.
    provider.upsert_secrets("akira", {"API_TOKEN": "SecretValueBeta2"})
    calls.clear()
    pat5 = provider.get_secret_redaction_pattern("akira")
    assert pat5 is not None and pat5.search("SecretValueBeta2") is not None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 1

    # clear_redaction_cache() invalidates cache.
    provider.clear_redaction_cache()
    calls.clear()
    pat6 = provider.get_secret_redaction_pattern("akira")
    assert pat6 is not None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 1

    # Fail-closed when .enc.yaml exists and decrypt fails.
    def _failing_runner(argv: list[str], *, input_bytes: bytes | None = None, env: dict[str, str], timeout_s: int):
        del input_bytes, env, timeout_s
        if "--version" in argv:
            return SimpleNamespace(returncode=0, stdout=b"sops 3.13.3", stderr=b"")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"decrypt failed")

    failing_provider = SopsAgeSecretProvider(
        secrets_dir=secrets_dir,
        age_key_file=key_file,
        age_recipients=(_TEST_RECIPIENT,),
        subprocess_runner=_failing_runner,
    )
    with pytest.raises(SopsOperationError):
        failing_provider.get_secret_redaction_pattern("akira")

    # delete_secret / remove_secrets_file invalidate cache cleanly.
    provider.delete_secret("akira", "API_TOKEN")
    calls.clear()
    pat7 = provider.get_secret_redaction_pattern("akira")
    assert pat7 is not None and pat7.search("SecretValueBeta2") is None
    assert sum(1 for c in calls if "--decrypt" in c["argv"]) == 1

    assert provider.remove_secrets_file("akira") is True
    assert provider.get_secret_redaction_pattern("akira") is None
