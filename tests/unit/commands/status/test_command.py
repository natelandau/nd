"""Tests for the status command wiring and cluster collection."""

import asyncio
import json
import signal
from collections.abc import Callable, Container

import httpx
import httpx2
import pytest
import respx
from nclutils import pp
from pytest_mock import MockerFixture
from rich.console import Console
from typer.testing import Result

from nd import cli
from nd.commands import status
from nd.commands.status.command import _collect
from nd.commands.status.report import Health
from nd.nomad.errors import StatsPermissionError
from tests.builders import (
    agent_member,
    alloc_stub,
    alloc_usage,
    allocated,
    host_stats,
    job_stub,
    node_stub,
    running_task_states,
    to_payload,
)
from tests.helpers import GIB, MIB, capture_output


@pytest.fixture
def mocked_cluster(httpx2_mock: respx.Router, nomad_env: str) -> None:
    """Mock every endpoint `nd status` reads: one node running one job, led by one server."""
    httpx2_mock.get(f"{nomad_env}/v1/nodes").respond(json=[to_payload(node_stub("srv1"))])
    httpx2_mock.get(f"{nomad_env}/v1/jobs").respond(json=[to_payload(job_stub("web"))])
    httpx2_mock.get(f"{nomad_env}/v1/allocations").respond(
        json=[to_payload(alloc_stub("a1", node_id="srv1"))]
    )
    httpx2_mock.get(f"{nomad_env}/v1/agent/members").respond(
        json={"Members": [to_payload(agent_member("srv1.global", build="1.9.0"))]}
    )
    httpx2_mock.get(f"{nomad_env}/v1/status/leader").respond(json="10.0.0.1:4647")
    httpx2_mock.get(f"{nomad_env}/v1/deployments").respond(json=[])
    httpx2_mock.get(f"{nomad_env}/v1/evaluations").respond(json=[])
    httpx2_mock.get(f"{nomad_env}/v1/volumes", params={"type": "host"}, name="volumes").respond(
        json=[]
    )


@pytest.mark.usefixtures("mocked_cluster")
def test_collect_aggregates_all_endpoints() -> None:
    """Verify _collect fetches every endpoint and returns a populated report."""
    # Given a fully mocked cluster
    # When collecting status
    report, _panels = asyncio.run(_collect(verbose=0))

    # Then the report reflects the mocked data
    assert report.health is Health.HEALTHY
    assert report.nodes_total == 1
    assert report.jobs_running == 1
    assert report.allocs_running == 1
    assert report.servers_total == 1
    assert report.leader_name == "srv1"


@pytest.mark.usefixtures("mocked_cluster")
def test_collect_renders_without_volumes_when_the_endpoint_fails(
    httpx2_mock: respx.Router,
) -> None:
    """Verify a token without volume access still gets the rest of the dashboard."""
    # Given a cluster whose volumes endpoint refuses the token
    httpx2_mock.routes["volumes"].respond(403, text="Permission denied")

    # When collecting status
    report, _panels = asyncio.run(_collect(verbose=0))

    # Then the report is built from the other endpoints, with no volume rows
    assert report.health is Health.HEALTHY
    assert report.jobs_running == 1
    assert report.volume_rows == []


@pytest.mark.usefixtures("mocked_cluster")
def test_collect_returns_report_and_host_panels() -> None:
    """Verify _collect returns both the status report and one host panel per machine."""
    # Given a fully mocked cluster
    # When collecting status for the host view
    report, panels = asyncio.run(_collect(verbose=0, hosts=True))

    # Then the report is populated and a host panel exists for the mocked node
    assert report.health is Health.HEALTHY
    assert [p.name for p in panels] == ["srv1"]
    assert [r.name for r in panels[0].jobs] == ["web"]


@pytest.mark.usefixtures("mocked_cluster")
def test_status_command_exits_zero(typer_runner) -> None:
    """Verify the status command runs end to end and exits successfully."""
    # Given a fully mocked cluster
    # When invoking the status sub-app
    result = typer_runner.invoke(status.app, [])

    # Then it exits cleanly
    assert result.exit_code == 0


@pytest.mark.usefixtures("mocked_cluster")
@pytest.mark.parametrize(
    ("args", "used_view", "unused_view"),
    [
        pytest.param([], "render_report", "render_hosts", id="default-dashboard"),
        pytest.param(["--hosts"], "render_hosts", "render_report", id="hosts-flag"),
    ],
)
def test_status_command_selects_view(
    mocker: MockerFixture, typer_runner, args: list[str], used_view: str, unused_view: str
) -> None:
    """Verify `nd status` renders the dashboard by default and the host view with --hosts."""
    # Given a fully mocked cluster and both render paths patched
    used = mocker.patch(f"nd.commands.status.command.{used_view}", autospec=True)
    unused = mocker.patch(f"nd.commands.status.command.{unused_view}", autospec=True)

    # When invoking the status sub-app
    result = typer_runner.invoke(status.app, args)

    # Then it exits cleanly and dispatches to the selected view only
    assert result.exit_code == 0
    used.assert_called_once()
    unused.assert_not_called()


@pytest.mark.usefixtures("mocked_cluster")
@pytest.mark.parametrize("args", [["-v", "status"], ["status", "-v"]])
def test_status_command_accepts_verbose_before_or_after_command(
    typer_runner, args: list[str]
) -> None:
    """Verify -v is accepted both as `nd -v status` and `nd status -v`."""
    # Given a fully mocked cluster
    # When invoking the root app with -v before or after the command name
    result = typer_runner.invoke(cli.app, args)

    # Then it exits cleanly
    assert result.exit_code == 0


_STATUS_KEYS = {
    "health",
    "cluster",
    "servers",
    "nodes",
    "jobs",
    "allocations",
    "volumes",
    "deployments",
    "problem_evaluations",
}


@pytest.mark.usefixtures("mocked_cluster")
@pytest.mark.parametrize(
    ("args", "expected_keys"),
    [
        pytest.param(["status", "--json", "-vv"], _STATUS_KEYS, id="default"),
        pytest.param(["status", "--hosts", "--json", "-vv"], _STATUS_KEYS | {"hosts"}, id="hosts"),
    ],
)
def test_status_command_prints_json(args: list[str], expected_keys: set[str], typer_runner) -> None:
    """Verify `nd status --json` prints only the JSON document on stdout, even at -vv."""
    # Given a fully mocked healthy cluster
    # When running status as JSON with trace output enabled
    result = typer_runner.invoke(cli.app, args)

    # Then stdout parses as one document with the documented top-level keys
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert set(document) == expected_keys
    assert document["health"] == "healthy"


@pytest.fixture
def mocked_usage(mocked_cluster: None, httpx2_mock: respx.Router, nomad_env: str) -> None:
    """Add the stats endpoints `nd status --usage` reads for the mocked node and allocation."""
    httpx2_mock.get(f"{nomad_env}/v1/client/allocation/a1/stats").respond(
        json=to_payload(alloc_usage({"web": (100.0, 256 * MIB)}))
    )
    httpx2_mock.get(f"{nomad_env}/v1/client/stats").respond(
        json=to_payload(host_stats(cpu_percents=[10.0], used=GIB, total=4 * GIB))
    )


@pytest.mark.usefixtures("mocked_cluster")
def test_status_default_sends_no_stats_or_resources_request(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify plain `nd status` makes no stats request and never asks for resources."""
    # Given a fully mocked cluster
    # When running the default dashboard
    result = typer_runner.invoke(status.app, [])

    # Then no stats path or resources parameter was requested
    assert result.exit_code == 0
    requests = [call.request for call in httpx2_mock.calls]
    assert requests
    assert not any(request.url.path.startswith("/v1/client/") for request in requests)
    assert not any("resources" in request.url.params for request in requests)


@pytest.mark.usefixtures("mocked_usage")
@pytest.mark.parametrize(
    ("args", "read_output", "expected"),
    [
        pytest.param(
            ["status", "--usage"],
            lambda _result, console: console.export_text(),
            "srv1",
            id="dashboard",
        ),
        pytest.param(
            ["status", "--usage", "--json"],
            lambda result, _console: json.loads(result.stdout),
            "usage",
            id="json",
        ),
    ],
)
def test_status_usage_prints_view(
    typer_runner,
    args: list[str],
    read_output: Callable[[Result, Console], Container[str]],
    expected: str,
) -> None:
    """Verify `nd status --usage` shows each host, and its JSON form adds a usage array."""
    # Given a cluster with stats endpoints
    console = capture_output()

    # When running the usage view
    result = typer_runner.invoke(cli.app, args)

    # Then it exits cleanly and the output carries the host or the usage key
    assert result.exit_code == 0
    assert expected in read_output(result, console)


@pytest.mark.usefixtures("nomad_env")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--usage", "--hosts"], id="usage-and-hosts"),
        pytest.param(["--watch"], id="watch-without-usage"),
        pytest.param(["--usage", "--watch", "--json"], id="watch-with-json"),
    ],
)
def test_status_rejects_invalid_flag_combinations(
    httpx2_mock: respx.Router, typer_runner, args: list[str]
) -> None:
    """Verify conflicting flags exit 2 before any request is made."""
    # Given a mocked cluster
    # When invoking with an invalid flag combination
    result = typer_runner.invoke(status.app, args)

    # Then it exits with a usage error and sends nothing
    assert result.exit_code == 2
    assert len(httpx2_mock.calls) == 0


@pytest.mark.usefixtures("mocked_cluster")
def test_status_usage_permission_error_exits_1(
    httpx2_mock: respx.Router, nomad_env: str, typer_runner
) -> None:
    """Verify a token refused on every stats request fails with StatsPermissionError."""
    # Given stats routes that all return 403
    httpx2_mock.get(f"{nomad_env}/v1/client/allocation/a1/stats").respond(403, text="denied")
    httpx2_mock.get(f"{nomad_env}/v1/client/stats").respond(403, text="denied")

    # When running the usage view
    result = typer_runner.invoke(status.app, ["--usage"])

    # Then it exits 1 with the permission error
    assert result.exit_code == 1
    assert isinstance(result.exception, StatsPermissionError)


def _interrupt_on_sleep(mocker: MockerFixture, *, count: int) -> list[float]:
    """Patch the watch loop's sleep to record each wait and raise Ctrl-C on the given one."""
    sleeps: list[float] = []

    async def record_then_interrupt(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == count:
            raise KeyboardInterrupt

    mocker.patch("nd.commands.status.command.asyncio.sleep", record_then_interrupt)
    return sleeps


@pytest.mark.usefixtures("mocked_usage")
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx2.ConnectError("down"), id="connection-error"),
        pytest.param(httpx.Response(500, text="boom [/] [bold"), id="markup-in-body"),
    ],
)
def test_status_watch_keeps_running_after_failed_refresh(
    httpx2_mock: respx.Router,
    nomad_env: str,
    mocker: MockerFixture,
    typer_runner,
    failure: httpx2.ConnectError | httpx.Response,
) -> None:
    """Verify a failed refresh keeps the last frame and the loop continues until Ctrl-C."""
    # Given a node list that succeeds once, then fails
    httpx2_mock.get(f"{nomad_env}/v1/nodes").mock(
        side_effect=[httpx.Response(200, json=[to_payload(node_stub("srv1"))]), failure]
    )
    sleeps = _interrupt_on_sleep(mocker, count=2)

    # When watching usage
    result = typer_runner.invoke(status.app, ["--usage", "--watch"])

    # Then the second refresh failed without ending the loop, and Ctrl-C exits 0
    assert result.exit_code == 0
    assert len(sleeps) == 2


@pytest.mark.usefixtures("mocked_usage")
def test_status_watch_shows_request_tree_on_first_refresh_only(
    mocker: MockerFixture, typer_runner
) -> None:
    """Verify -v with --watch prints the request tree once instead of on every refresh."""
    # Given a watch that runs three refreshes
    _interrupt_on_sleep(mocker, count=3)
    step = mocker.spy(pp, "step")

    # When watching usage at -v
    result = typer_runner.invoke(status.app, ["--usage", "--watch", "-v"])

    # Then only the first refresh opened a progress step
    assert result.exit_code == 0
    assert step.call_count == 1


@pytest.mark.usefixtures("mocked_usage")
@pytest.mark.parametrize("interrupt_during", ["wait", "refresh"])
def test_status_watch_prints_full_view_on_exit(
    httpx2_mock: respx.Router,
    nomad_env: str,
    mocker: MockerFixture,
    typer_runner,
    interrupt_during: str,
) -> None:
    """Verify Ctrl-C prints the tasks that were below the visible part of the view."""
    # Given a running task and a terminal too short for its row
    httpx2_mock.get(f"{nomad_env}/v1/allocations").respond(
        json=[
            to_payload(
                alloc_stub(
                    "a1",
                    node_id="srv1",
                    allocated_resources=allocated({"web": (500, 512, 0)}),
                    task_states=running_task_states("web"),
                )
            )
        ]
    )
    console = capture_output(width=80, height=10)
    frames: list[str] = []
    real_sleep = asyncio.sleep

    async def record_frame(_seconds: float) -> None:
        frames.append(console.export_text(clear=False))
        if interrupt_during == "wait":
            signal.raise_signal(signal.SIGINT)
        await real_sleep(0)

    def respond_host_stats(_request: httpx.Request) -> httpx.Response:
        if frames:
            signal.raise_signal(signal.SIGINT)
        stats = host_stats(cpu_percents=[10.0], used=GIB, total=4 * GIB)
        return httpx.Response(200, json=to_payload(stats))

    mocker.patch("nd.commands.status.command.asyncio.sleep", record_frame)
    httpx2_mock.get(f"{nomad_env}/v1/client/stats").mock(side_effect=respond_host_stats)

    # When watching usage until Ctrl-C
    result = typer_runner.invoke(status.app, ["--usage", "--watch"])

    # Then the task is hidden while watching and printed on exit
    assert result.exit_code == 0
    assert len(frames) == 1
    assert "256 MiB" not in frames[0]
    assert "256 MiB" in console.export_text()
