"""Tests for the resource usage report builder."""

import httpx
import httpx2
import pytest
import respx

from nd.commands.status.report import ServerInfo
from nd.commands.status.usage import (
    HostUsage,
    UsageStats,
    _running_allocs,
    build_usage_report,
    fetch_usage_stats,
)
from nd.nomad.errors import StatsPermissionError
from nd.nomad.models.node import NodeListStub
from tests.builders import (
    alloc_stub,
    alloc_usage,
    allocated,
    host_stats,
    job_stub,
    node_resources,
    node_stub,
    running_task_states,
    task_state,
    to_payload,
)
from tests.helpers import GIB, MIB, NOMAD_TEST_ADDR, run_with_client


def _node(name: str) -> NodeListStub:
    return node_stub(
        name,
        node_resources=node_resources(cpu_mhz=4000, memory_mb=4096),
        reserved_resources=node_resources(cpu_mhz=0, memory_mb=0),
    )


def _build(nodes, allocs, stats, servers=None, jobs=None) -> list[HostUsage]:
    return build_usage_report(
        nodes=nodes,
        jobs=jobs or [job_stub("web")],
        allocs=allocs,
        servers=servers or [],
        stats=stats,
    )


def test_build_usage_report_orders_hosts() -> None:
    """Verify hosts sort by memory used, then hosts without stats, then server-only hosts."""
    # Given 20% used, 70% used, a failed stats request, and a server with no client node
    nodes = [_node("low"), _node("none"), _node("high")]
    servers = [
        ServerInfo(name="ctl", addr="10.9.9.9", status="alive", version="2", is_leader=False)
    ]
    stats = UsageStats(
        alloc_stats={},
        host_stats={
            "low": host_stats(cpu_percents=[1.0], used=2 * GIB, total=10 * GIB),
            "none": None,
            "high": host_stats(cpu_percents=[1.0], used=7 * GIB, total=10 * GIB),
        },
    )

    # When building the report
    report = _build(nodes, [], stats, servers=servers)

    # Then the order is high, low, none, then the server-only host
    assert [h.node.name for h in report] == ["high", "low", "none", "ctl"]
    assert [h.stats_available for h in report] == [True, True, False, False]
    assert report[-1].node.link_id is None


def test_build_usage_report_orders_tasks_by_memory() -> None:
    """Verify tasks sort by memory, highest first, with unknown memory last."""
    # Given an alloc with three tasks, one missing from the stats
    alloc = alloc_stub(
        "a1",
        node_id="n1",
        allocated_resources=allocated({"a": (100, 128, 0), "b": (100, 128, 0), "c": (100, 128, 0)}),
        task_states=running_task_states("a", "b", "c"),
    )
    stats = UsageStats(
        alloc_stats={"a1": alloc_usage({"a": (10.0, 100), "b": (10.0, 900)})},
        host_stats={"n1": host_stats(cpu_percents=[5.0], used=GIB, total=4 * GIB)},
    )

    # When building the report
    report = _build([_node("n1")], [alloc], stats)

    # Then tasks run b, a, c
    assert [t.task for t in report[0].tasks] == ["b", "a", "c"]


def test_build_usage_report_limit_uses_memory_max_when_set() -> None:
    """Verify the limit is MemoryMaxMB while the allocated fraction counts MemoryMB."""
    # Given a task reserving 256 MB with a 1024 MB cap, using 512 MiB
    alloc = alloc_stub(
        "a1",
        node_id="n1",
        allocated_resources=allocated({"t": (100, 256, 1024)}),
        task_states=running_task_states("t"),
    )
    stats = UsageStats(
        alloc_stats={"a1": alloc_usage({"t": (10.0, 512 * MIB)})},
        host_stats={"n1": host_stats(cpu_percents=[5.0], used=GIB, total=4 * GIB)},
    )

    # When building the report
    host = _build([_node("n1")], [alloc], stats)[0]

    # Then the limit fraction uses the cap and allocated uses the reservation
    task = host.tasks[0]
    assert task.memory_limit_bytes == 1024 * MIB
    assert task.memory_limit_fraction == 0.5
    assert host.memory_allocated_fraction == 256 / 4096


def test_build_usage_report_lists_only_running_tasks() -> None:
    """Verify prestart, poststop, and tasks without a state get no row."""
    # Given an alloc reserving four tasks, only one of them running
    alloc = alloc_stub(
        "a1",
        node_id="n1",
        allocated_resources=allocated(
            dict.fromkeys(("init", "main", "cleanup", "unstarted"), (100, 128, 0))
        ),
        task_states={
            "init": task_state("dead"),
            "main": task_state("running"),
            "cleanup": task_state("pending"),
        },
    )
    stats = UsageStats(alloc_stats={"a1": None}, host_stats={"n1": None})

    # When building the report
    host = _build([_node("n1")], [alloc], stats)[0]

    # Then only the running task has a row, while allocated still counts every reservation
    assert [t.task for t in host.tasks] == ["main"]
    assert host.memory_allocated_fraction == 512 / 4096


def test_build_usage_report_lists_running_task_without_reservation() -> None:
    """Verify a running task still gets a row when Nomad sent no reserved resources."""
    # Given a running alloc listed without AllocatedResources
    alloc = alloc_stub("a1", node_id="n1", task_states=running_task_states("main"))
    stats = UsageStats(
        alloc_stats={"a1": alloc_usage({"main": (10.0, 100)})},
        host_stats={"n1": host_stats(cpu_percents=[5.0], used=GIB, total=4 * GIB)},
    )

    # When building the report
    task = _build([_node("n1")], [alloc], stats)[0].tasks[0]

    # Then the task shows its usage with no limit
    assert (task.task, task.memory_bytes, task.memory_limit_bytes) == ("main", 100, None)


def test_build_usage_report_allocated_subtracts_os_reservation() -> None:
    """Verify allocated memory divides by capacity minus the reserved amount."""
    # Given 4096 MB capacity, 1024 MB reserved, and 1536 MB allocated
    node = node_stub(
        "n1",
        node_resources=node_resources(cpu_mhz=4000, memory_mb=4096),
        reserved_resources=node_resources(cpu_mhz=500, memory_mb=1024),
    )
    alloc = alloc_stub("a1", node_id="n1", allocated_resources=allocated({"t": (100, 1536, 0)}))
    stats = UsageStats(alloc_stats={"a1": None}, host_stats={"n1": None})

    # When building the report
    host = _build([node], [alloc], stats)[0]

    # Then the fraction is 0.5 and CPU capacity is net of the reservation
    assert host.memory_allocated_fraction == 0.5
    assert host.cpu_capacity_mhz == 3500


def test_build_usage_report_marks_alloc_when_job_repeats_on_host() -> None:
    """Verify show_alloc is set only for a job with several running allocs on the host."""
    # Given two web allocs and one db alloc on one host
    allocs = [
        alloc_stub(
            alloc_id,
            job_id=job_id,
            node_id="n1",
            allocated_resources=allocated({"t": (100, 128, 0)}),
            task_states=running_task_states("t"),
        )
        for alloc_id, job_id in (("a1", "web"), ("a2", "web"), ("a3", "db"))
    ]
    stats = UsageStats(alloc_stats={}, host_stats={"n1": None})

    # When building the report
    tasks = _build([_node("n1")], allocs, stats, jobs=[job_stub("web"), job_stub("db")])[0].tasks

    # Then only web rows show the alloc
    assert {(t.job_id, t.show_alloc) for t in tasks} == {("web", True), ("db", False)}


def test_build_usage_report_missing_alloc_stats_gives_none_cells() -> None:
    """Verify an alloc with no stats, or a task absent from them, yields None cells."""
    # Given one alloc whose request failed and one whose stats lack the task
    allocs = [
        alloc_stub(
            alloc_id,
            job_id=job_id,
            node_id="n1",
            allocated_resources=allocated({"t": (100, 128, 0)}),
            task_states=running_task_states("t"),
        )
        for alloc_id, job_id in (("a1", "web"), ("a2", "db"))
    ]
    stats = UsageStats(
        alloc_stats={"a1": None, "a2": alloc_usage({"other": (1.0, 1)})},
        host_stats={"n1": None},
    )

    # When building the report
    tasks = _build([_node("n1")], allocs, stats, jobs=[job_stub("web"), job_stub("db")])[0].tasks

    # Then every cell is None but the limit stays known
    assert all(t.cpu_mhz is None and t.memory_bytes is None for t in tasks)
    assert all(t.memory_limit_fraction is None for t in tasks)
    assert all(t.memory_limit_bytes == 128 * MIB for t in tasks)


def test_build_usage_report_failed_host_stats_marks_unavailable() -> None:
    """Verify a host whose stats request failed is unavailable with no NaN fractions."""
    # Given a node with zero reserved capacity and a failed host request
    node = node_stub("n1", node_resources=node_resources(cpu_mhz=0, memory_mb=0))
    stats = UsageStats(alloc_stats={}, host_stats={"n1": None})

    # When building the report
    host = _build([node], [], stats)[0]

    # Then the host is unavailable and every ratio and the capacity are None
    assert host.stats_available is False
    assert host.cpu_percent is None
    assert host.cpu_capacity_mhz is None
    assert host.memory_used_fraction is None
    assert host.memory_allocated_fraction is None


@pytest.mark.parametrize(
    ("client_status", "desired_status", "next_allocation", "kept"),
    [
        pytest.param("running", "run", "", True, id="running"),
        pytest.param("pending", "run", "", False, id="pending"),
        pytest.param("running", "stop", "", False, id="retired"),
        pytest.param("running", "run", "a2", False, id="replaced"),
    ],
)
def test_running_allocs_keeps_current_running_only(
    client_status: str, desired_status: str, next_allocation: str, *, kept: bool
) -> None:
    """Verify only running allocations that are still current are returned."""
    # Given one allocation in the given state
    alloc = alloc_stub(
        "a1",
        client_status=client_status,
        desired_status=desired_status,
        next_allocation=next_allocation,
    )

    # When filtering
    result = _running_allocs([alloc])

    # Then it is kept only when running and current
    assert [a.id for a in result] == (["a1"] if kept else [])


def _alloc_route(router: respx.Router, alloc_id: str) -> respx.Route:
    return router.get(f"{NOMAD_TEST_ADDR}/v1/client/allocation/{alloc_id}/stats")


def _host_route(router: respx.Router, node_id: str) -> respx.Route:
    return router.get(f"{NOMAD_TEST_ADDR}/v1/client/stats", params={"node_id": node_id})


def test_fetch_usage_stats_collects_alloc_and_host_stats(httpx2_mock: respx.Router) -> None:
    """Verify each running alloc and ready node is queried and its stats stored."""
    # Given a running alloc and a ready node, each with a stats response
    usage = alloc_usage({"app": (100.0, MIB)})
    host = host_stats(cpu_percents=[10.0], used=GIB, total=2 * GIB)
    _alloc_route(httpx2_mock, "a1").respond(200, json=to_payload(usage))
    _host_route(httpx2_mock, "n1").respond(200, json=to_payload(host))

    # When the stats are fetched
    stats = run_with_client(
        lambda client: fetch_usage_stats(client, allocs=[alloc_stub("a1")], nodes=[node_stub("n1")])
    )

    # Then both are keyed by ID
    assert stats.alloc_stats["a1"] == usage
    assert stats.host_stats["n1"] == host


@pytest.mark.httpx2(assert_all_called=False)
def test_fetch_usage_stats_skips_non_running_allocs_and_down_nodes(
    httpx2_mock: respx.Router,
) -> None:
    """Verify allocs that are not running and nodes that are not ready are not queried."""
    # Given a pending alloc and a down node alongside a running alloc and a ready node
    usage = to_payload(alloc_usage({"app": (1.0, MIB)}))
    host = to_payload(host_stats(cpu_percents=[1.0], used=1, total=2))
    skipped_alloc = _alloc_route(httpx2_mock, "a2").respond(200, json=usage)
    skipped_node = _host_route(httpx2_mock, "n2").respond(200, json=host)
    _alloc_route(httpx2_mock, "a1").respond(200, json=usage)
    _host_route(httpx2_mock, "n1").respond(200, json=host)

    # When the stats are fetched
    stats = run_with_client(
        lambda client: fetch_usage_stats(
            client,
            allocs=[alloc_stub("a1"), alloc_stub("a2", client_status="pending")],
            nodes=[node_stub("n1"), node_stub("n2", status="down")],
        )
    )

    # Then only the running alloc and ready node were requested
    assert skipped_alloc.called is False
    assert skipped_node.called is False
    assert set(stats.alloc_stats) == {"a1"}
    assert set(stats.host_stats) == {"n1"}


@pytest.mark.parametrize(
    ("alloc_status", "host_failure"),
    [
        pytest.param(200, httpx.Response(500, text="no path to node"), id="server-error"),
        pytest.param(200, httpx2.ReadTimeout("timed out"), id="timeout"),
        pytest.param(
            403, httpx.Response(500, text="no path to node"), id="refusal-and-server-error"
        ),
    ],
)
def test_fetch_usage_stats_stores_none_for_failed_request(
    httpx2_mock: respx.Router,
    alloc_status: int,
    host_failure: httpx.Response | httpx2.ReadTimeout,
) -> None:
    """Verify each failed request maps to None, and a 403 among other failures raises nothing."""
    # Given a node whose stats request fails and an alloc that answers or is refused
    usage = alloc_usage({"app": (1.0, MIB)})
    _alloc_route(httpx2_mock, "a1").respond(alloc_status, json=to_payload(usage))
    _host_route(httpx2_mock, "n1").mock(side_effect=[host_failure])

    # When the stats are fetched
    stats = run_with_client(
        lambda client: fetch_usage_stats(client, allocs=[alloc_stub("a1")], nodes=[node_stub("n1")])
    )

    # Then the failed requests are None and the answered one is stored
    assert stats.alloc_stats["a1"] == (usage if alloc_status == 200 else None)
    assert stats.host_stats["n1"] is None


def test_fetch_usage_stats_all_forbidden_raises_permission_error(
    httpx2_mock: respx.Router,
) -> None:
    """Verify a 403 on every request raises an error naming the missing ACL capabilities."""
    # Given every stats route refuses the token
    _alloc_route(httpx2_mock, "a1").respond(403, text="Permission denied")
    _host_route(httpx2_mock, "n1").respond(403, text="Permission denied")

    # When the stats are fetched
    # Then a permission error names the capability
    with pytest.raises(StatsPermissionError) as exc_info:
        run_with_client(
            lambda client: fetch_usage_stats(
                client, allocs=[alloc_stub("a1")], nodes=[node_stub("n1")]
            )
        )
    assert "node:read" in str(exc_info.value)
