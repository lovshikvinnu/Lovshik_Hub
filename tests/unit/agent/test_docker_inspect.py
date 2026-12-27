"""Unit tests for read-only docker-py runtime inspection."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_APP_ROW_ID,
    LABEL_COMPOSE_SERVICE,
    LABEL_DEPLOYMENT_ID,
    LABEL_ENTRYPOINT,
    LABEL_MANAGED,
    LABEL_MANIFEST_VERSION,
    LABEL_SOURCE_REV,
    DockerInspector,
    DockerUnavailableError,
)
from hub.agent.protocol import InspectStackParams


class _FakeDockerException(Exception):
    __module__ = "docker.errors"


class _NotFound(_FakeDockerException):
    __module__ = "docker.errors"


_NotFound.__name__ = "NotFound"


class _ImageNotFound(_FakeDockerException):
    __module__ = "docker.errors"
    __qualname__ = "ImageNotFound"


_ImageNotFound.__name__ = "ImageNotFound"


def _make_container(
    *,
    cid: str = "abcdef1234567890",
    name: str = "akira-api-1",
    app_id: str = "akira",
    app_row_id: str = "row-1",
    service: str = "api",
    state: str = "running",
    health: str | None = "healthy",
    exit_code: int = 0,
    restart_count: int = 0,
    is_entrypoint: bool = True,
) -> SimpleNamespace:
    state_dict: dict[str, object] = {
        "Status": state,
        "ExitCode": exit_code,
        "StartedAt": "2026-12-27T10:00:00Z",
    }
    if health is not None:
        state_dict["Health"] = {"Status": health}

    image = SimpleNamespace(
        id="sha256:" + ("9" * 64),
        short_id="sha256:999999999999",
        tags=["ghcr.io/example/akira:1.0"],
        attrs={"RepoDigests": ["ghcr.io/example/akira@sha256:" + ("a" * 64)]},
    )
    attrs = {
        "Id": cid,
        "Name": f"/{name}",
        "RestartCount": restart_count,
        "Config": {
            "Env": ["SECRET_PASSWORD=ULTRA_SECRET_VALUE_DO_NOT_LEAK"],
            "Cmd": ["python", "-c", "secret_cmd"],
            "Args": ["--token=SECRET_ARG"],
            "Entrypoint": ["/bin/secret-entry"],
            "Labels": {
                LABEL_MANAGED: "true",
                LABEL_APP_ID: app_id,
                LABEL_APP_ROW_ID: app_row_id,
                LABEL_DEPLOYMENT_ID: "dep-1",
                LABEL_SOURCE_REV: "0" * 40,
                LABEL_MANIFEST_VERSION: "1.0",
                LABEL_ENTRYPOINT: "true" if is_entrypoint else "false",
                LABEL_COMPOSE_SERVICE: service,
            },
        },
        "State": state_dict,
        "NetworkSettings": {"Networks": {"hub_proxy": {}, "app_internal": {}}},
        "Mounts": [
            {"Type": "volume", "Name": "akira_data", "Destination": "/data", "RW": True},
            {
                "Type": "bind",
                "Source": "/home/lovshik_ubuntu/SECRET_HOST_PATH",
                "Destination": "/config",
                "RW": False,
            },
        ],
    }
    return SimpleNamespace(id=cid, name=name, status=state, attrs=attrs, image=image)


class _FakeContainersAPI:
    def __init__(
        self,
        containers: list[SimpleNamespace] | None = None,
        *,
        caddy_status: str | None = None,
        list_exc: BaseException | None = None,
    ) -> None:
        self._containers = [] if containers is None else containers
        self._caddy_status = caddy_status
        self._list_exc = list_exc
        self.last_filters: dict[str, object] | None = None

    def get(self, name: str) -> SimpleNamespace:
        if name == "hub-caddy" and self._caddy_status is not None:
            return SimpleNamespace(status=self._caddy_status)
        raise _NotFound(f"No container named {name}")

    def list(self, *, all: bool = False, filters: dict[str, object] | None = None) -> list[SimpleNamespace]:
        del all
        self.last_filters = filters
        if self._list_exc is not None:
            raise self._list_exc
        return list(self._containers)


class _FakeDockerClient:
    def __init__(
        self,
        *,
        ping_ok: bool = True,
        containers: list[SimpleNamespace] | None = None,
        caddy_status: str | None = None,
        list_exc: BaseException | None = None,
    ) -> None:
        self._ping_ok = ping_ok
        self.containers = _FakeContainersAPI(containers, caddy_status=caddy_status, list_exc=list_exc)
        self.closed = False

    def ping(self) -> bool:
        return self._ping_ok

    def version(self) -> dict[str, str]:
        return {"Version": "29.1.3", "ApiVersion": "1.52"}

    def close(self) -> None:
        self.closed = True


def test_ping_reports_docker_compose_and_caddy_states() -> None:
    completed = subprocess.CompletedProcess(
        args=["docker", "compose", "version", "--short"],
        returncode=0,
        stdout="2.40.3\n",
        stderr="",
    )
    with patch("hub.agent.docker_inspect.subprocess.run", return_value=completed) as mock_run:
        res = DockerInspector(
            client_factory=lambda: _FakeDockerClient(caddy_status="running")
        ).ping()

    assert res == {
        "docker_reachable": True,
        "docker_version": "29.1.3",
        "docker_api_version": "1.52",
        "compose_available": True,
        "compose_version": "2.40.3",
        "caddy_reachable": True,
        "caddy_status": "running",
    }
    call_kwargs = mock_run.call_args.kwargs
    assert call_kwargs["shell"] is False
    assert set(call_kwargs["env"].keys()) <= {"PATH", "HOME"}

    # Caddy stopped -> caddy_reachable=False
    with patch("hub.agent.docker_inspect.subprocess.run", side_effect=OSError("no docker")):
        res_stopped = DockerInspector(
            client_factory=lambda: _FakeDockerClient(caddy_status="exited")
        ).ping()
    assert res_stopped["docker_reachable"] is True
    assert res_stopped["compose_available"] is False
    assert res_stopped["caddy_reachable"] is False
    assert res_stopped["caddy_status"] == "exited"

    # Docker unreachable -> docker_reachable=False without raising
    def _raise_down() -> _FakeDockerClient:
        raise _FakeDockerException("cannot connect")

    with patch("hub.agent.docker_inspect.subprocess.run", side_effect=OSError("no docker")):
        res_down = DockerInspector(client_factory=_raise_down).ping()
    assert res_down["docker_reachable"] is False
    assert res_down["caddy_reachable"] is False


def test_inspect_stack_redacts_secrets_and_derives_all_states() -> None:
    # Zero containers -> stopped entry
    empty_res = DockerInspector(
        client_factory=lambda: _FakeDockerClient(containers=[])
    ).inspect_stack(InspectStackParams(app_id="akira"))
    assert empty_res["apps"][0]["derived_actual_state"] == "stopped"
    assert empty_res["apps"][0]["containers"] == []

    # running_healthy + secret redaction check
    healthy_client = _FakeDockerClient(containers=[_make_container()])
    res = DockerInspector(client_factory=lambda: healthy_client).inspect_stack(
        InspectStackParams(app_id="akira", app_row_id="row-1")
    )
    assert healthy_client.closed is True
    assert healthy_client.containers.last_filters == {
        "label": [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}=akira"]
    }
    raw_text = str(res)
    for forbidden in (
        "ULTRA_SECRET_VALUE_DO_NOT_LEAK",
        "secret_cmd",
        "SECRET_ARG",
        "/bin/secret-entry",
        "SECRET_HOST_PATH",
    ):
        assert forbidden not in raw_text

    app_entry = res["apps"][0]
    assert app_entry["derived_actual_state"] == "running_healthy"
    c = app_entry["containers"][0]
    assert c["id"] == "abcdef123456"
    assert c["networks"] == ["app_internal", "hub_proxy"]
    assert c["named_volumes"] == [
        {"type": "volume", "name": "akira_data", "destination": "/data", "rw": True},
        {"type": "bind", "destination": "/config", "rw": False},
    ]

    # deploying (health starting)
    assert (
        DockerInspector(
            client_factory=lambda: _FakeDockerClient(containers=[_make_container(health="starting")])
        ).inspect_stack(InspectStackParams(app_id="akira"))["apps"][0]["derived_actual_state"]
        == "deploying"
    )

    # degraded (unhealthy)
    assert (
        DockerInspector(
            client_factory=lambda: _FakeDockerClient(containers=[_make_container(health="unhealthy")])
        ).inspect_stack(InspectStackParams(app_id="akira"))["apps"][0]["derived_actual_state"]
        == "degraded"
    )

    # degraded (entrypoint exited 0 while worker running)
    assert (
        DockerInspector(
            client_factory=lambda: _FakeDockerClient(
                containers=[
                    _make_container(cid="1" * 16, service="api", state="exited", exit_code=0, is_entrypoint=True),
                    _make_container(cid="2" * 16, service="worker", state="running", health="none", is_entrypoint=False),
                ]
            )
        ).inspect_stack(InspectStackParams(app_id="akira"))["apps"][0]["derived_actual_state"]
        == "degraded"
    )

    # failed (non-zero exit / restarting / dead)
    for bad in (
        _make_container(state="exited", exit_code=137),
        _make_container(state="restarting"),
        _make_container(state="dead"),
    ):
        assert (
            DockerInspector(
                client_factory=lambda c=bad: _FakeDockerClient(containers=[c])
            ).inspect_stack(InspectStackParams(app_id="akira"))["apps"][0]["derived_actual_state"]
            == "failed"
        )

    # all_managed=True groups by app_id sorted
    res_all = DockerInspector(
        client_factory=lambda: _FakeDockerClient(
            containers=[
                _make_container(cid="a" * 16, app_id="tymora", name="tymora-web"),
                _make_container(cid="b" * 16, app_id="akira", name="akira-api"),
            ]
        )
    ).inspect_stack(InspectStackParams(all_managed=True))
    assert [a["app_id"] for a in res_all["apps"]] == ["akira", "tymora"]

    # DockerException raises DockerUnavailableError
    with pytest.raises(DockerUnavailableError):
        DockerInspector(
            client_factory=lambda: _FakeDockerClient(list_exc=_FakeDockerException("boom"))
        ).inspect_stack(InspectStackParams(all_managed=True))


def test_inspect_stack_image_errors_and_bool_int_guards() -> None:
    # Missing image (NotFound / ImageNotFound) -> image_ref=None, image_digests=[] without failing.
    for exc_cls in (_NotFound, _ImageNotFound):
        c = _make_container()
        type_with_raising_image = type(
            "_RaisingImageContainer",
            (),
            {
                "id": c.id,
                "name": c.name,
                "status": c.status,
                "attrs": c.attrs,
                "image": property(lambda _self, _e=exc_cls: (_ for _ in ()).throw(_e("missing image"))),
            },
        )()
        res = DockerInspector(
            client_factory=lambda cont=type_with_raising_image: _FakeDockerClient(containers=[cont])
        ).inspect_stack(InspectStackParams(app_id="akira"))
        proj = res["apps"][0]["containers"][0]
        assert proj["image_ref"] is None
        assert proj["image_digests"] == []

    # Generic DockerException on .image -> DockerUnavailableError.
    c2 = _make_container()
    generic_err_container = type(
        "_GenericErrContainer",
        (),
        {
            "id": c2.id,
            "name": c2.name,
            "status": c2.status,
            "attrs": c2.attrs,
            "image": property(
                lambda _self: (_ for _ in ()).throw(_FakeDockerException("daemon lost"))
            ),
        },
    )()
    with pytest.raises(DockerUnavailableError):
        DockerInspector(
            client_factory=lambda: _FakeDockerClient(containers=[generic_err_container])
        ).inspect_stack(InspectStackParams(app_id="akira"))

    # Boolean RestartCount / ExitCode are excluded (yield 0 / None).
    c_bool = _make_container()
    c_bool.attrs["RestartCount"] = True
    c_bool.attrs["State"]["ExitCode"] = False
    res_bool = DockerInspector(
        client_factory=lambda: _FakeDockerClient(containers=[c_bool])
    ).inspect_stack(InspectStackParams(app_id="akira"))
    proj_bool = res_bool["apps"][0]["containers"][0]
    assert proj_bool["restart_count"] == 0
    assert proj_bool["exit_code"] is None
