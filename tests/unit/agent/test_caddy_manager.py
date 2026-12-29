"""Unit tests for SyncCaddyRouteParams, render_caddy_snippet, and CaddyManager."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from hub.agent.caddy import (
    CaddyManager,
    CaddyReloadError,
    CaddyUnreachableError,
    CaddyValidateError,
    render_caddy_snippet,
)
from hub.agent.protocol import SyncCaddyRouteParams

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_upsert(**overrides: object) -> SyncCaddyRouteParams:
    base: dict[str, object] = {
        "app_row_id": "row-1",
        "app_id": "akira",
        "action": "upsert",
        "subdomain": "akira",
        "domain_suffix": "localhost",
        "internal_port": 8000,
        "tls_mode": "internal",
        "health_path": "/health",
        "deployment_id": "dep-123",
    }
    base.update(overrides)
    return SyncCaddyRouteParams(**base)  # type: ignore[arg-type]


class _FakeCaddyContainer:
    def __init__(self, *, status: str = "running", results: list[tuple[int, bytes]] | None = None) -> None:
        self.status = status
        self._results = list(results or [])
        self.commands: list[list[str]] = []

    def exec_run(self, *, cmd: list[str], stdout: bool = True, stderr: bool = True, demux: bool = False) -> SimpleNamespace:
        del stdout, stderr, demux
        self.commands.append(cmd)
        exit_code, output = self._results.pop(0) if self._results else (0, b"ok")
        return SimpleNamespace(exit_code=exit_code, output=output)


class _FakeDockerClient:
    def __init__(self, container: _FakeCaddyContainer) -> None:
        self._container = container
        self.containers = SimpleNamespace(get=lambda _name: self._container)

    def close(self) -> None:
        pass


def test_sync_caddy_route_params_validation_and_injection_blocks() -> None:
    p = _make_upsert()
    assert p.subdomain == "akira"

    # Missing subdomain or internal_port on upsert rejected
    with pytest.raises(ValidationError):
        _make_upsert(subdomain=None)
    with pytest.raises(ValidationError):
        _make_upsert(internal_port=None)

    # Reserved subdomains rejected
    for reserved in ("hub", "caddy", "agent", "system", "admin", "api"):
        with pytest.raises(ValidationError):
            _make_upsert(subdomain=reserved)

    # Caddyfile injection attempts in health_path rejected
    for bad_path in (
        "/health\n}\nevil {",
        "/health;rm",
        "/../etc/passwd",
        '/health "quoted"',
        "/health {block}",
        "relative/path",
        "/health\x00bad",
    ):
        with pytest.raises(ValidationError):
            _make_upsert(health_path=bad_path)

    rendered = render_caddy_snippet(p)
    assert "# Managed by Lovshik Hub (DO NOT EDIT)" in rendered
    assert "akira.localhost {" in rendered
    assert "\ttls internal" in rendered
    assert "import /etc/caddy/snippets/_defaults.caddy" in rendered
    assert "reverse_proxy hub-akira:8000 {" in rendered
    assert "health_uri /health" in rendered

    http_rendered = render_caddy_snippet(_make_upsert(tls_mode="http_only"))
    assert "http://akira.localhost {" in http_rendered
    assert "tls internal" not in http_rendered


def test_caddy_manager_validate_fail_reload_rollback_success_and_remove(tmp_path: Path) -> None:
    snippets_dir = tmp_path / "caddy"
    snippets_dir.mkdir()
    sites_dir = snippets_dir / "sites-enabled"
    staging_dir = snippets_dir / "staging"
    sites_dir.mkdir()
    staging_dir.mkdir()

    existing_snippet = sites_dir / "akira.caddy"
    old_content = "# OLD ROUTE\nakira.localhost {}\n"
    existing_snippet.write_text(old_content)

    # 1. Validate fails -> sites-enabled untouched, staging cleaned up
    c_val_fail = _FakeCaddyContainer(results=[(1, b"syntax error")])
    mgr_val_fail = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(c_val_fail),
    )
    with pytest.raises(CaddyValidateError):
        mgr_val_fail.sync_route(_make_upsert())
    assert existing_snippet.read_text() == old_content
    assert list(staging_dir.iterdir()) == []

    # 2. Validate passes, reload fails -> snapshot restored + best-effort rollback reload
    c_reload_fail = _FakeCaddyContainer(results=[(0, b"valid"), (1, b"reload boom"), (0, b"rollback ok")])
    mgr_reload_fail = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(c_reload_fail),
    )
    with pytest.raises(CaddyReloadError):
        mgr_reload_fail.sync_route(_make_upsert())
    assert existing_snippet.read_text() == old_content
    assert len(c_reload_fail.commands) == 3  # validate, reload (fail), rollback reload

    # 3. Happy path upsert -> atomic swap, staging cleaned, sha256 returned
    c_ok = _FakeCaddyContainer(results=[(0, b"valid"), (0, b"reloaded")])
    mgr_ok = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(c_ok),
    )
    res = mgr_ok.sync_route(_make_upsert())
    expected_text = render_caddy_snippet(_make_upsert())
    assert res["synced"] is True
    assert res["hostname"] == "akira.localhost"
    assert res["snippet_sha256"] == hashlib.sha256(expected_text.encode("utf-8")).hexdigest()
    assert existing_snippet.read_text() == expected_text
    assert list(staging_dir.iterdir()) == []

    # 4. remove_route when Caddy unreachable -> restores snippet and raises CaddyUnreachableError
    c_down = _FakeCaddyContainer(status="exited")
    mgr_down = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(c_down),
    )
    with pytest.raises(CaddyUnreachableError):
        mgr_down.remove_route("akira")
    assert existing_snippet.read_text() == expected_text

    # 5. remove_route success & idempotent repeat
    c_rm = _FakeCaddyContainer(results=[(0, b"reloaded")])
    mgr_rm = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(c_rm),
    )
    rm1 = mgr_rm.remove_route("akira")
    assert rm1["removed"] is True and not existing_snippet.exists()
    rm2 = mgr_down.remove_route("akira")  # idempotent even when Caddy offline
    assert rm2["removed"] is False and rm2["synced"] is True


def test_caddy_manager_rejects_symlink_dirs_and_preserves_plane_separation(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    snippets_dir = tmp_path / "caddy"
    snippets_dir.mkdir()
    (snippets_dir / "sites-enabled").symlink_to(real_dir, target_is_directory=True)

    mgr = CaddyManager(caddy_snippets_dir=snippets_dir)
    with pytest.raises(CaddyValidateError, match="symlink"):
        mgr.sync_route(_make_upsert())

    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.agent.caddy, hub.agent.server; "
                "assert 'fastapi' not in sys.modules; "
                "assert 'starlette' not in sys.modules; "
                "assert 'hub.db.engine' not in sys.modules"
            ),
        ],
        cwd=str(REPO_ROOT),
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, hub.ingress.service, hub.app; "
                "assert 'docker' not in sys.modules"
            ),
        ],
        cwd=str(REPO_ROOT),
        check=True,
    )


def test_caddy_manager_sync_route_reload_unreachable_rollback_and_symlink_snippet(tmp_path: Path) -> None:
    snippets_dir = tmp_path / "caddy"
    sites_dir = snippets_dir / "sites-enabled"
    staging_dir = snippets_dir / "staging"
    sites_dir.mkdir(parents=True)
    staging_dir.mkdir(parents=True)

    target_snippet = sites_dir / "akira.caddy"

    class _ValidateOkReloadUnreachable:
        def __init__(self) -> None:
            self.calls = 0
            self.status = "running"

        def exec_run(self, *, cmd: list[str], **_kwargs: object) -> SimpleNamespace:
            self.calls += 1
            if cmd[1] == "validate":
                return SimpleNamespace(exit_code=0, output=b"valid")
            raise OSError("container disappeared during reload")

    # 1. Existing snippet preserved when reload raises CaddyUnreachableError
    old_content = "# EXISTING\nakira.localhost {}\n"
    target_snippet.write_text(old_content)
    mgr_existing = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(_ValidateOkReloadUnreachable()),  # type: ignore[arg-type]
    )
    with pytest.raises(CaddyUnreachableError):
        mgr_existing.sync_route(_make_upsert())
    assert target_snippet.read_text() == old_content

    # 2. Brand-new snippet unlinked when reload raises CaddyUnreachableError
    target_snippet.unlink()
    mgr_new = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(_ValidateOkReloadUnreachable()),  # type: ignore[arg-type]
    )
    with pytest.raises(CaddyUnreachableError):
        mgr_new.sync_route(_make_upsert())
    assert not target_snippet.exists()

    # 3. Symlinked target snippet rejected with CaddyValidateError
    outside = tmp_path / "outside.caddy"
    outside.write_text("evil {}\n")
    target_snippet.symlink_to(outside)
    mgr_sym = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        docker_client_factory=lambda: _FakeDockerClient(_FakeCaddyContainer(results=[(0, b"valid")])),
    )
    with pytest.raises(CaddyValidateError, match="symlink"):
        mgr_sym.sync_route(_make_upsert())
    with pytest.raises(CaddyValidateError, match="symlink"):
        mgr_sym.remove_route("akira")


def test_caddy_manager_prod_validation_wrapper_omits_local_certs_and_renders_acme(
    tmp_path: Path,
) -> None:
    snippets_dir = tmp_path / "caddy"
    sites_dir = snippets_dir / "sites-enabled"
    staging_dir = snippets_dir / "staging"
    sites_dir.mkdir(parents=True)
    staging_dir.mkdir(parents=True)

    captured_wrapper: list[str] = []

    class _CapturingContainer:
        status = "running"

        def exec_run(self, *, cmd: list[str], **_kwargs: object) -> SimpleNamespace:
            if cmd[1] == "validate":
                wrapper_path = staging_dir / Path(cmd[3]).name
                captured_wrapper.append(wrapper_path.read_text(encoding="utf-8"))
                return SimpleNamespace(exit_code=0, output=b"valid")
            return SimpleNamespace(exit_code=0, output=b"reloaded")

    mgr_prod = CaddyManager(
        caddy_snippets_dir=snippets_dir,
        use_local_certs=False,
        docker_client_factory=lambda: _FakeDockerClient(_CapturingContainer()),  # type: ignore[arg-type]
    )
    acme_params = _make_upsert(
        domain_suffix="apps.example.invalid",
        tls_mode="acme",
    )
    res = mgr_prod.sync_route(acme_params)
    assert res["synced"] is True
    assert res["hostname"] == "akira.apps.example.invalid"

    assert len(captured_wrapper) == 1
    assert "admin off" in captured_wrapper[0]
    assert "local_certs" not in captured_wrapper[0]

    rendered = (sites_dir / "akira.caddy").read_text(encoding="utf-8")
    assert "akira.apps.example.invalid {" in rendered
    assert "http://" not in rendered
    assert "tls internal" not in rendered

    # Dev default keeps local_certs in validate wrapper.
    mgr_dev = CaddyManager(caddy_snippets_dir=snippets_dir)
    assert "local_certs" in mgr_dev._build_validate_wrapper("akira")


def test_caddy_manager_writes_0644_files_under_restrictive_umask(tmp_path: Path) -> None:
    import os
    import stat

    snippets_dir = tmp_path / "caddy_umask"
    snippets_dir.mkdir(mode=0o755)
    observed_wrapper_modes: list[int] = []
    observed_staged_snippet_modes: list[int] = []

    class _ModeInspectingContainer:
        status = "running"

        def exec_run(self, *, cmd: list[str], **_kwargs: object) -> SimpleNamespace:
            if cmd[1] == "validate":
                wrapper_path = snippets_dir / "staging" / Path(cmd[3]).name
                staged_snippet = snippets_dir / "staging" / "akira.caddy"
                observed_wrapper_modes.append(stat.S_IMODE(os.stat(wrapper_path).st_mode))
                observed_staged_snippet_modes.append(stat.S_IMODE(os.stat(staged_snippet).st_mode))
                return SimpleNamespace(exit_code=0, output=b"valid")
            return SimpleNamespace(exit_code=0, output=b"reloaded")

    old_umask = os.umask(0o077)
    try:
        mgr = CaddyManager(
            caddy_snippets_dir=snippets_dir,
            use_local_certs=False,
            docker_client_factory=lambda: _FakeDockerClient(_ModeInspectingContainer()),  # type: ignore[arg-type]
        )
        res = mgr.sync_route(
            _make_upsert(domain_suffix="apps.example.invalid", tls_mode="acme")
        )
        assert res["synced"] is True
        assert stat.S_IMODE(os.stat(snippets_dir / "sites-enabled").st_mode) == 0o755
        assert stat.S_IMODE(os.stat(snippets_dir / "staging").st_mode) == 0o755
        assert observed_wrapper_modes == [0o644]
        assert observed_staged_snippet_modes == [0o644]
        assert stat.S_IMODE(os.stat(snippets_dir / "sites-enabled" / "akira.caddy").st_mode) == 0o644
    finally:
        os.umask(old_umask)
