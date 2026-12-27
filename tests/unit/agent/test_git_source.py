"""Unit tests for hardened Git checkout manager."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from hub.agent.git_source import GitSourceError, GitSourceManager


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "/tmp/local/repo",
        "https://user:pass@github.com/org/repo.git",
        "ssh://git@github.com/org/repo.git",
        "https://github.com/org/repo.git ",
        "git://github.com/org/repo.git",
    ],
)
def test_git_url_rejections(tmp_path: Path, bad_url: str) -> None:
    mgr = GitSourceManager(tmp_path / "projects", tmp_path / "keys")
    with pytest.raises(GitSourceError):
        mgr.checkout(app_id="akira", source_url=bad_url, source_ref="main")


def test_git_ref_starting_with_dash_rejected(tmp_path: Path) -> None:
    mgr = GitSourceManager(tmp_path / "projects", tmp_path / "keys")
    with pytest.raises(GitSourceError):
        mgr.checkout(
            app_id="akira",
            source_url="https://github.com/example/akira.git",
            source_ref="--upload-pack=evil",
        )


def test_ssh_key_missing_or_unsafe_mode_rejected(tmp_path: Path) -> None:
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir(mode=0o700)
    mgr = GitSourceManager(tmp_path / "projects", keys_dir)

    # Missing key
    with pytest.raises(GitSourceError, match="missing"):
        mgr.checkout(
            app_id="akira",
            source_url="ssh://github.com/example/akira.git",
            source_ref="main",
        )

    # Unsafe mode 0644
    key_file = keys_dir / "akira_ed25519"
    key_file.write_text("dummy")
    os.chmod(key_file, 0o644)
    (keys_dir / "known_hosts").write_text("github.com ssh-ed25519 AAAAC3...")
    with pytest.raises(GitSourceError, match="permissive"):
        mgr.checkout(
            app_id="akira",
            source_url="ssh://github.com/example/akira.git",
            source_ref="main",
        )


def test_git_clone_argv_env_and_security_checks(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    projects_root.mkdir(mode=0o750)
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir(mode=0o700)
    key_file = keys_dir / "akira_ed25519"
    key_file.write_text("dummy-key")
    os.chmod(key_file, 0o600)
    (keys_dir / "known_hosts").write_text("github.com ssh-ed25519 AAAAC3...")

    calls: list[tuple[list[str], dict[str, object]]] = []
    sha = "a" * 40

    def _fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        if "clone" in argv:
            repo_dir = Path(argv[-1])
            repo_dir.mkdir(parents=True)
            (repo_dir / ".git").mkdir()
            (repo_dir / "compose.yaml").write_text("services: {}\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, f"{sha}\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    mgr = GitSourceManager(projects_root, keys_dir)
    with patch("hub.agent.git_source.subprocess.run", side_effect=_fake_run):
        proj_dir, rev = mgr.checkout(
            app_id="akira",
            source_url="ssh://github.com/example/akira.git",
            source_ref="main",
        )

    assert proj_dir == projects_root / "akira"
    assert rev == sha
    clone_argv, clone_kwargs = calls[0]
    assert clone_kwargs["shell"] is False
    assert clone_kwargs["stdin"] is subprocess.DEVNULL
    assert "-c" in clone_argv and "core.hooksPath=/dev/null" in clone_argv
    assert "--no-recurse-submodules" in clone_argv
    assert "--" in clone_argv
    env = clone_kwargs["env"]
    assert isinstance(env, dict)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "StrictHostKeyChecking=yes" in env["GIT_SSH_COMMAND"]
    assert "IdentitiesOnly=yes" in env["GIT_SSH_COMMAND"]


def test_git_existing_origin_mismatch_and_escaping_symlink_rejected(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    repo_dir = projects_root / "akira"
    (repo_dir / ".git").mkdir(parents=True)
    (repo_dir / "compose.yaml").write_text("services: {}\n")

    mgr = GitSourceManager(projects_root, tmp_path / "keys")

    # Mismatched origin
    def _wrong_origin(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "https://evil.example/other.git\n", "")

    with patch("hub.agent.git_source.subprocess.run", side_effect=_wrong_origin):
        with pytest.raises(GitSourceError, match="origin URL"):
            mgr.checkout(
                app_id="akira",
                source_url="https://github.com/example/akira.git",
                source_ref="main",
            )

    # Escaping symlink inside repo
    outside = tmp_path / "outside_secret"
    outside.write_text("secret")
    (repo_dir / "escape_link").symlink_to(outside)

    def _ok_fetch(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "get-url" in argv:
            return subprocess.CompletedProcess(argv, 0, "https://github.com/example/akira.git\n", "")
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, ("b" * 40) + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with patch("hub.agent.git_source.subprocess.run", side_effect=_ok_fetch):
        with pytest.raises(GitSourceError, match="escaping"):
            mgr.checkout(
                app_id="akira",
                source_url="https://github.com/example/akira.git",
                source_ref="main",
            )
