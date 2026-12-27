"""CLI entrypoint for the restricted Lovshik Hub execution agent (`python -m hub.agent`).

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
or ``hub.api.*``.
"""

from __future__ import annotations

import logging

from hub.agent.caddy import CaddyManager
from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.server import AgentServer, AgentServerConfig, install_signal_handlers
from hub.config.settings import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = Settings.from_env()
    config = AgentServerConfig.from_settings(settings)
    inspector = DockerInspector()
    caddy_manager = CaddyManager(
        caddy_snippets_dir=settings.caddy_snippets_dir,
        caddy_base_config_path=settings.caddy_base_config_path,
    )
    stack_manager = StackManager(
        projects_root=settings.projects_root,
        agent_runtime_dir=settings.agent_runtime_dir,
        git_keys_dir=settings.git_keys_dir,
        inspector=inspector,
        caddy_manager=caddy_manager,
    )
    server = AgentServer(
        config=config,
        inspector=inspector,
        stack_manager=stack_manager,
        caddy_manager=caddy_manager,
    )
    install_signal_handlers(server)
    server.serve_forever()


if __name__ == "__main__":
    main()
