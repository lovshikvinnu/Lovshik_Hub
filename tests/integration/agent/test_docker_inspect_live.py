"""Opt-in live Docker daemon and Compose v2 inspection test."""

from __future__ import annotations

import os

import pytest

from hub.agent.docker_inspect import DockerInspector
from hub.agent.protocol import InspectStackParams


@pytest.mark.skipif(
    os.environ.get("HUB_RUN_DOCKER_TESTS") != "1",
    reason="Live Docker opt-in (set HUB_RUN_DOCKER_TESTS=1)",
)
def test_live_docker_ping_and_inspect_all_managed() -> None:
    inspector = DockerInspector()
    ping_res = inspector.ping()
    assert ping_res["docker_reachable"] is True
    assert ping_res["compose_available"] is True

    inspect_res = inspector.inspect_stack(InspectStackParams(all_managed=True))
    assert isinstance(inspect_res["apps"], list)
