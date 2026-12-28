"""CLI entrypoint for the restricted Lovshik Hub execution agent (`python -m hub.agent`).

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
or ``hub.api.*``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from hub.agent.caddy import CaddyManager
from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider
from hub.agent.server import AgentServer, AgentServerConfig, install_signal_handlers
from hub.config.settings import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = Settings.from_env()
    config = AgentServerConfig.from_settings(settings)
    repo_root = Path(__file__).resolve().parents[2]
    secret_lock = PerAppSecretLock()
    secret_provider = SopsAgeSecretProvider(
        secrets_dir=settings.sops_secrets_dir,
        sops_binary=settings.sops_binary,
        age_key_file=settings.sops_age_key_file,
        age_recipients=settings.sops_age_recipients,
        forbidden_key_roots=(
            repo_root,
            settings.projects_root,
            settings.agent_runtime_dir,
            settings.sops_secrets_dir,
        ),
        secret_lock=secret_lock,
    )
    inspector = DockerInspector()
    log_redactor = LineLogRedactor.from_settings(settings, repo_root=repo_root)
    caddy_manager = CaddyManager(
        caddy_snippets_dir=settings.caddy_snippets_dir,
        caddy_base_config_path=settings.caddy_base_config_path,
    )
    stack_manager = StackManager(
        projects_root=settings.projects_root,
        agent_runtime_dir=settings.agent_runtime_dir,
        git_keys_dir=settings.git_keys_dir,
        inspector=inspector,
        secret_provider=secret_provider,
        secret_lock=secret_lock,
        caddy_manager=caddy_manager,
        log_redactor=log_redactor,
    )
    server = AgentServer(
        config=config,
        inspector=inspector,
        stack_manager=stack_manager,
        caddy_manager=caddy_manager,
        secret_provider=secret_provider,
    )
    install_signal_handlers(server)
    server.serve_forever()


if __name__ == "__main__":
    main()
