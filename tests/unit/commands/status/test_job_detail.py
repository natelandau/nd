"""Tests for collecting the details of one job."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import httpx2
import pytest

from nd.commands.status.job_detail import (
    AllocExtras,
    DetailExtras,
    JobDetail,
    TaskLog,
    build_job_detail,
    fetch_detail_extras,
    log_tasks,
    shown_allocs,
)
from nd.nomad.models.stats import AllocatedPort
from tests.builders import (
    alloc_stub,
    alloc_usage,
    allocated,
    job_stub,
    running_task_states,
    service_registration,
    task_state,
    to_payload,
)
from tests.helpers import MIB, NOMAD_TEST_ADDR, run_with_client

if TYPE_CHECKING:
    import respx

    from nd.nomad.models.allocation import AllocListStub, TaskState
    from nd.nomad.models.service import ServiceRegistration
    from nd.nomad.models.stats import AllocResourceUsage

_LOG_MISSING = 'log entry for task "web" and log type "stderr" not found'
_STARTED = "2026-01-01T00:00:00Z"
_STARTED_NS = 1_767_225_600 * 10**9
_WEB_TAG = "traefik.http.routers.web.rule=Host(`web.example.com`)"


def _extras(
    *,
    stats: AllocResourceUsage | None = None,
    services: list[ServiceRegistration] | None = None,
) -> AllocExtras:
    return AllocExtras(stats=stats, services=services, logs=[])


def _build(allocs: list[AllocListStub], by_alloc: dict[str, AllocExtras]) -> JobDetail:
    return build_job_detail(
        job=job_stub("web"),
        allocs=allocs,
        node_names={"n1": "rpi1"},
        extras=DetailExtras(by_alloc=by_alloc, refused=[]),
    )


def test_shown_allocs_keeps_current_work() -> None:
    """Verify running, pending, and stuck failed allocations of the job are shown."""
    # Given current work beside history, another job, and the same job ID in another namespace
    allocs = [
        alloc_stub("running"),
        alloc_stub("pending", client_status="pending"),
        alloc_stub("stuck", client_status="failed"),
        alloc_stub("replaced", client_status="failed", next_allocation="running"),
        alloc_stub("stopping", desired_status="stop"),
        alloc_stub("stopping-pending", client_status="pending", desired_status="stop"),
        alloc_stub("retired-failure", client_status="failed", desired_status="stop"),
        alloc_stub("complete", client_status="complete"),
        alloc_stub("other-job", job_id="db"),
        alloc_stub("other-namespace", namespace="apps"),
    ]

    # When selecting the allocations to show
    shown = shown_allocs(job_stub("web"), allocs)

    # Then what still runs or waits to run remains, with the failure that nothing replaced
    assert [alloc.id for alloc in shown] == [
        "running",
        "pending",
        "stuck",
        "stopping",
        "stopping-pending",
    ]


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        pytest.param(task_state("running"), ["web"], id="running"),
        pytest.param(
            task_state("dead", failed=True, started_at=_STARTED), ["web"], id="failed-after-start"
        ),
        pytest.param(task_state("dead", failed=True), [], id="failed-before-start"),
        pytest.param(task_state("dead", started_at=_STARTED), [], id="finished"),
        pytest.param(task_state("pending"), [], id="not-started"),
        pytest.param(task_state("pending", restarts=2), ["web"], id="crash-loop"),
    ],
)
def test_log_tasks_selects_tasks_with_output(state: TaskState, expected: list[str]) -> None:
    """Verify logs are read for running, failed, and crash-looping tasks only."""
    # Given an allocation with one task in the given state
    alloc = alloc_stub(task_states={"web": state})

    # When selecting the tasks whose logs to read
    # Then the task is selected only when its output is worth showing
    assert log_tasks(alloc) == expected


def test_build_matches_services_to_ports() -> None:
    """Verify services join their port once per name, and an unmatched one gets its own row."""
    # Given one reserved port, two services on it with one registered twice, and a service at a
    # container address
    alloc = alloc_stub(
        allocated_resources=allocated(
            {}, ports=[AllocatedPort(label="web", value=8080, host_ip="10.0.0.1")]
        )
    )
    services = [
        service_registration("web", address="10.0.0.1", port=8080),
        service_registration("api", address="10.0.0.1", port=8080),
        service_registration("web", address="10.0.0.1", port=8080),
        service_registration("alt", address="172.17.0.2", port=80),
    ]

    # When building the detail
    detail = _build([alloc], {"a1": _extras(services=services)})

    # Then the matched services sit on the port in order and the other follows without a label
    ports = [(p.label, p.host, p.port, p.services) for p in detail.allocations[0].ports]
    assert ports == [
        ("web", "10.0.0.1", 8080, ["web", "api"]),
        (None, "172.17.0.2", 80, ["alt"]),
    ]


def test_build_collects_urls_once() -> None:
    """Verify allocations that advertise the same host yield one URL."""
    # Given two allocations whose services carry the same Host tag
    extras = _extras(services=[service_registration(tags=[_WEB_TAG])])

    # When building the detail
    detail = _build([alloc_stub("a1"), alloc_stub("a2")], {"a1": extras, "a2": extras})

    # Then the URL appears once, in a list known to be complete
    assert detail.urls == ["http://web.example.com"]
    assert detail.urls_complete is True


@pytest.mark.parametrize(
    ("other_services", "expected_urls"),
    [
        pytest.param(None, None, id="none-read"),
        pytest.param([], None, id="other-without-urls"),
        pytest.param(
            [service_registration(tags=[_WEB_TAG])],
            ["http://web.example.com"],
            id="other-with-url",
        ),
    ],
)
def test_build_marks_unknown_services(
    other_services: list[ServiceRegistration] | None, expected_urls: list[str] | None
) -> None:
    """Verify unread services leave ports unknown, and URLs unknown unless some were found."""
    # Given an allocation whose services could not be read, beside a second allocation
    port = AllocatedPort(label="web", value=8080, host_ip="10.0.0.1")
    allocs = [
        alloc_stub("a1", allocated_resources=allocated({}, ports=[port])),
        alloc_stub("a2"),
    ]

    # When building the detail
    detail = _build(allocs, {"a1": _extras(services=None), "a2": _extras(services=other_services)})

    # Then the port's services are unknown, and no URL list claims the job has none
    assert [p.services for p in detail.allocations[0].ports] == [None]
    assert detail.urls == expected_urls
    assert detail.urls_complete is False


def test_build_lists_tasks_of_pending_alloc() -> None:
    """Verify a pending allocation with null task states still lists its reserved tasks."""
    # Given a pending allocation that Nomad sent no task states for
    alloc = alloc_stub(
        client_status="pending",
        task_states=None,
        allocated_resources=allocated({"web": (100, 128, 0)}),
    )

    # When building the detail
    detail = _build([alloc], {"a1": _extras(services=[])})

    # Then the reserved task is pending without usage
    tasks = [(t.name, t.state, t.usage) for t in detail.allocations[0].tasks]
    assert tasks == [("web", "pending", None)]


@pytest.mark.parametrize(
    ("client_status", "state", "expected_ns"),
    [
        pytest.param("running", task_state(started_at=_STARTED), _STARTED_NS, id="running"),
        pytest.param("pending", task_state("pending"), 0, id="pending"),
        pytest.param(
            "failed",
            task_state("dead", failed=True, started_at=_STARTED),
            _STARTED_NS,
            id="failed-after-start",
        ),
        pytest.param("failed", task_state("dead", failed=True), 0, id="failed-before-start"),
    ],
)
def test_build_takes_start_only_from_tasks(
    client_status: str, state: TaskState, expected_ns: int
) -> None:
    """Verify an allocation in which no task started has no start time."""
    # Given an allocation that Nomad created at a known time
    alloc = alloc_stub(
        client_status=client_status, create_time=1_000_000_000, task_states={"web": state}
    )

    # When building the detail
    detail = _build([alloc], {"a1": _extras(services=[])})

    # Then the creation time never stands in for a task's start
    assert detail.allocations[0].run_start_ns == expected_ns


def test_build_reports_usage_only_for_running_tasks() -> None:
    """Verify running tasks come first with usage, and a finished task has none."""
    # Given a running task and a finished prestart task that sorts before it by name
    alloc = alloc_stub(
        task_states={"init": task_state("dead", started_at=_STARTED), "web": task_state()},
        allocated_resources=allocated({"init": (100, 128, 0), "web": (100, 128, 0)}),
    )
    stats = alloc_usage({"init": (1.0, MIB), "web": (25.0, 64 * MIB)})

    # When building the detail
    detail = _build([alloc], {"a1": _extras(stats=stats, services=[])})

    # Then only the running task carries usage
    web, init = detail.allocations[0].tasks
    assert (web.name, web.state) == ("web", "running")
    assert web.usage is not None
    assert (web.usage.cpu_mhz, web.usage.memory_bytes) == (25.0, 64 * MIB)
    assert (init.name, init.state, init.usage) == ("init", "complete", None)


def test_build_reports_degraded_job() -> None:
    """Verify a running job with a stuck failed allocation reads as degraded."""
    # Given a running job with one healthy and one stuck failed allocation
    allocs = [alloc_stub("a1"), alloc_stub("a2", client_status="failed")]

    # When building the detail
    detail = _build(allocs, {"a1": _extras(services=[]), "a2": _extras(services=[])})

    # Then the displayed status is degraded and Nomad's own status is kept
    assert detail.status == "degraded"
    assert detail.nomad_status == "running"


def test_build_ignores_failure_in_other_namespace() -> None:
    """Verify a failure of the same job ID in another namespace does not degrade the job."""
    # Given a healthy job and a stuck failed allocation of its namesake
    allocs = [alloc_stub("a1"), alloc_stub("a2", client_status="failed", namespace="apps")]

    # When building the detail
    detail = _build(allocs, {"a1": _extras(services=[])})

    # Then the job still reads as running
    assert detail.status == "running"


def test_build_sorts_allocations() -> None:
    """Verify allocations sort by group, then node name, then ID."""
    # Given allocations that differ in one sort key at a time, in reverse order
    allocs = [
        alloc_stub("a1", task_group="web"),
        alloc_stub("a2", task_group="api", node_id="n1"),
        alloc_stub("a4", task_group="api", node_id="n2"),
        alloc_stub("a3", task_group="api", node_id="n2"),
    ]

    # When building with node names that order opposite to the node IDs
    detail = build_job_detail(
        job=job_stub("web"),
        allocs=allocs,
        node_names={"n1": "zeta", "n2": "alpha"},
        extras=DetailExtras(
            by_alloc={alloc.id: _extras(services=[]) for alloc in allocs}, refused=[]
        ),
    )

    # Then group decides first, node name second, and ID last
    assert [alloc.alloc_id for alloc in detail.allocations] == ["a3", "a4", "a2", "a1"]


def test_fetch_keeps_other_data_when_requests_fail(httpx2_mock: respx.Router) -> None:
    """Verify a failed request or missing log file does not lose the other data."""
    # Given services that fail, a stderr log that does not exist yet, and working stats and stdout
    alloc = alloc_stub("a1", namespace="apps", task_states=running_task_states("web"))
    usage = alloc_usage({"web": (1.0, MIB)})
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/client/allocation/a1/stats").respond(
        json=to_payload(usage)
    )
    httpx2_mock.get(
        f"{NOMAD_TEST_ADDR}/v1/allocation/a1/services", params={"namespace": "apps"}
    ).respond(500, text="no leader")
    logs_url = f"{NOMAD_TEST_ADDR}/v1/client/fs/logs/a1"
    httpx2_mock.get(logs_url, params={"type": "stdout"}).respond(text="one\ntwo\n")
    httpx2_mock.get(logs_url, params={"type": "stderr"}).respond(404, text=_LOG_MISSING)

    # When fetching the extras
    extras = run_with_client(
        lambda client: fetch_detail_extras(client, allocs=[alloc], log_lines=5)
    )

    # Then only the services are unknown, and the missing log is empty
    assert extras.by_alloc["a1"] == AllocExtras(
        stats=usage,
        services=None,
        logs=[
            TaskLog(task="web", stream="stdout", lines=["one", "two"]),
            TaskLog(task="web", stream="stderr", lines=[]),
        ],
    )
    assert extras.refused == []


@pytest.mark.parametrize(
    ("failure", "expected_lines"),
    [
        pytest.param(httpx.Response(404, text=_LOG_MISSING), [], id="log-missing"),
        pytest.param(
            httpx.Response(404, text='task "web" not started yet. No logs available'),
            [],
            id="task-not-started",
        ),
        pytest.param(httpx.Response(404, text="No path to node"), None, id="node-unreachable"),
        pytest.param(
            httpx.Response(404, text='Unknown allocation "a1"'), None, id="unknown-allocation"
        ),
        pytest.param(httpx2.ConnectError("connection refused"), None, id="connection-failure"),
    ],
)
def test_fetch_reads_only_missing_logs_as_empty(
    httpx2_mock: respx.Router,
    failure: httpx.Response | httpx2.ConnectError,
    expected_lines: list[str] | None,
) -> None:
    """Verify a log that does not exist is empty, and one that cannot be reached is unknown."""
    # Given a running task whose log requests all fail the same way
    alloc = alloc_stub("a1", task_states=running_task_states("web"))
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/client/allocation/a1/stats").respond(
        json=to_payload(alloc_usage({"web": (1.0, MIB)}))
    )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/allocation/a1/services").respond(json=[])
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/client/fs/logs/a1").mock(side_effect=[failure, failure])

    # When fetching the extras
    extras = run_with_client(
        lambda client: fetch_detail_extras(client, allocs=[alloc], log_lines=5)
    )

    # Then both streams read as empty or unknown
    assert [log.lines for log in extras.by_alloc["a1"].logs] == [expected_lines, expected_lines]


def test_fetch_reports_refused_requests(httpx2_mock: respx.Router) -> None:
    """Verify each refused kind of request is named once, in order, without raising."""
    # Given a token that may read neither stats, services, nor logs
    alloc = alloc_stub("a1", task_states=running_task_states("web"))
    for path in ("client/allocation/a1/stats", "allocation/a1/services", "client/fs/logs/a1"):
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/{path}").respond(403, text="Permission denied")

    # When fetching the extras
    extras = run_with_client(
        lambda client: fetch_detail_extras(client, allocs=[alloc], log_lines=5)
    )

    # Then every kind is reported and its data reads as unknown
    assert extras.refused == ["stats", "services", "logs"]
    assert extras.by_alloc["a1"].stats is None
    assert extras.by_alloc["a1"].services is None
    assert [log.lines for log in extras.by_alloc["a1"].logs] == [None, None]


def test_fetch_reports_partly_refused_stats(httpx2_mock: respx.Router) -> None:
    """Verify one refused stats request is reported, although another was answered."""
    # Given two allocations, of which the token may read the stats of only one
    usage = alloc_usage({"web": (1.0, MIB)})
    stats_url = f"{NOMAD_TEST_ADDR}/v1/client/allocation"
    httpx2_mock.get(f"{stats_url}/a1/stats").respond(json=to_payload(usage))
    httpx2_mock.get(f"{stats_url}/a2/stats").respond(403, text="Permission denied")
    for alloc_id in ("a1", "a2"):
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/allocation/{alloc_id}/services").respond(json=[])

    # When fetching the extras
    extras = run_with_client(
        lambda client: fetch_detail_extras(
            client, allocs=[alloc_stub("a1"), alloc_stub("a2")], log_lines=5
        )
    )

    # Then the refusal is reported and the answered stats are kept
    assert extras.refused == ["stats"]
    assert extras.by_alloc["a1"].stats == usage
    assert extras.by_alloc["a2"].stats is None


def test_fetch_skips_logs_at_zero_lines(httpx2_mock: respx.Router) -> None:
    """Verify asking for no log lines sends no log request."""
    # Given a running task, whose logs would otherwise be read
    alloc = alloc_stub("a1", task_states=running_task_states("web"))
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/client/allocation/a1/stats").respond(
        json=to_payload(alloc_usage({"web": (1.0, MIB)}))
    )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/allocation/a1/services").respond(json=[])

    # When fetching with zero log lines
    extras = run_with_client(
        lambda client: fetch_detail_extras(client, allocs=[alloc], log_lines=0)
    )

    # Then no log was requested
    paths = [call.request.url.path for call in httpx2_mock.calls]
    assert not any(path.startswith("/v1/client/fs/logs") for path in paths)
    assert extras.by_alloc["a1"].logs == []
