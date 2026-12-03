"""Tests for the ``nd status --json`` document."""

from __future__ import annotations

import json
from typing import Any

import msgspec
import pytest

from nd.commands.status.job_detail import AllocDetail, JobDetail, PortRow, TaskLog, TaskRow
from nd.commands.status.json_output import build_job_details_json, build_status_json
from nd.commands.status.report import build_host_report, build_report
from nd.commands.status.usage import HostUsage, TaskUsage
from nd.nomad.config import NomadConfig
from tests.builders import agent_member, alloc_stub, job_stub, node_row, node_stub, task_usage_row
from tests.helpers import NOMAD_TEST_ADDR

_CONFIG = NomadConfig(address=NOMAD_TEST_ADDR)


def _encoded(document: msgspec.Struct) -> dict[str, Any]:
    """Round-trip a document through its JSON form, as a script would read it."""
    return json.loads(msgspec.json.encode(document))


def test_build_status_json_reports_effective_and_raw_job_status() -> None:
    """Verify a running job with a stuck failure reads degraded while keeping Nomad's status."""
    # Given a running job whose only allocation failed with no replacement
    report = build_report(
        nodes=[node_stub("n1")],
        jobs=[job_stub("web", status="running")],
        allocs=[alloc_stub("a1", job_id="web", node_id="n1", client_status="failed")],
        config=_CONFIG,
    )

    # When building the JSON document
    document = _encoded(build_status_json(report))

    # Then the job carries both statuses and the verdict is lowercase
    assert document["jobs"] == [
        {
            "id": "web",
            "name": "web",
            "type": "service",
            "status": "degraded",
            "nomad_status": "running",
            "nodes": [],
        }
    ]
    assert document["health"] == "degraded"


def test_build_status_json_lists_server_only_host_with_null_id() -> None:
    """Verify a server with no client node appears as a node and a host with a null ID."""
    # Given a leader server that runs no client agent
    report = build_report(
        nodes=[],
        jobs=[],
        allocs=[],
        config=_CONFIG,
        members=[agent_member("srv1.global", addr="10.0.0.9")],
        leader="10.0.0.9:4647",
    )
    hosts = build_host_report(nodes=[], jobs=[], allocs=[], servers=report.servers)

    # When building the JSON document with host panels
    document = _encoded(build_status_json(report=report, host_panels=hosts))

    # Then the server is a node row and a host with no ID, and the cluster names it leader
    assert [(n["name"], n["id"], n["role"]) for n in document["nodes"]] == [
        ("srv1", None, "leader")
    ]
    assert [(h["name"], h["id"], h["role"]) for h in document["hosts"]] == [
        ("srv1", None, "leader")
    ]
    assert document["cluster"]["leader"] == "srv1"


def test_build_status_json_omits_hosts_without_host_panels() -> None:
    """Verify the default view has no hosts key and reports an unset region as null."""
    # Given an empty cluster with no region configured
    report = build_report(nodes=[], jobs=[], allocs=[], config=_CONFIG)

    # When building the JSON document without host panels
    document = _encoded(build_status_json(report))

    # Then there is no hosts key and region is null
    assert "hosts" not in document
    assert document["cluster"]["region"] is None


@pytest.mark.parametrize(
    ("run_start_ns", "expected"),
    [
        pytest.param(1_764_090_000 * 10**9, "2025-11-25T17:00:00Z", id="started"),
        pytest.param(1_764_090_000_123_456_789, "2025-11-25T17:00:00.123456Z", id="sub-second"),
        pytest.param(0, None, id="no-start-time"),
    ],
)
def test_build_status_json_host_started_at(run_start_ns: int, expected: str | None) -> None:
    """Verify a host job's start time is ISO 8601 UTC, or null when Nomad gave none."""
    # Given one host running one job whose start anchor is the allocation's create time
    nodes = [node_stub("n1")]
    jobs = [job_stub("web")]
    allocs = [alloc_stub("a1", job_id="web", node_id="n1", create_time=run_start_ns)]
    report = build_report(nodes=nodes, jobs=jobs, allocs=allocs, config=_CONFIG)
    hosts = build_host_report(nodes=nodes, jobs=jobs, allocs=allocs, servers=[])

    # When building the JSON document with host panels
    document = _encoded(build_status_json(report=report, host_panels=hosts))

    # Then the host's job carries the expected start time
    assert document["hosts"][0]["jobs"][0]["started_at"] == expected


def test_build_status_json_includes_usage_when_given() -> None:
    """Verify usage hosts carry the contract field names and null values without stats."""
    # Given one host with stats and one whose stats request failed
    report = build_report(nodes=[], jobs=[], allocs=[], config=_CONFIG)
    with_stats = HostUsage(
        node=node_row("n1", "id-1"),
        stats_available=True,
        cpu_percent=12.345,
        cpu_capacity_mhz=4000,
        memory_used_bytes=2048,
        memory_total_bytes=4096,
        memory_allocated_fraction=0.12345,
        tasks=[
            TaskUsage(
                job_id="web-id",
                namespace="default",
                job_name="web",
                alloc_id="a1",
                task="app",
                show_alloc=False,
                cpu_mhz=50.0,
                memory_bytes=1024,
                memory_limit_bytes=2048,
            )
        ],
    )
    without_stats = HostUsage(
        node=node_row("n2", None),
        stats_available=False,
        cpu_percent=None,
        cpu_capacity_mhz=None,
        memory_used_bytes=None,
        memory_total_bytes=None,
        memory_allocated_fraction=None,
        tasks=[],
    )

    # When building the document with usage
    document = _encoded(build_status_json(report, usage_hosts=[with_stats, without_stats]))

    # Then the fields match the contract and missing stats are null
    assert document["usage"] == [
        {
            "id": "id-1",
            "name": "n1",
            "cpu_percent": 12.3,
            "cpu_capacity_mhz": 4000,
            "memory_used_bytes": 2048,
            "memory_total_bytes": 4096,
            "memory_allocated_percent": 12.3,
            "tasks": [
                {
                    "job": "web",
                    "allocation_id": "a1",
                    "task": "app",
                    "cpu_mhz": 50.0,
                    "memory_bytes": 1024,
                    "memory_limit_bytes": 2048,
                }
            ],
        },
        {
            "id": None,
            "name": "n2",
            "cpu_percent": None,
            "cpu_capacity_mhz": None,
            "memory_used_bytes": None,
            "memory_total_bytes": None,
            "memory_allocated_percent": None,
            "tasks": [],
        },
    ]


def test_build_status_json_omits_usage_by_default() -> None:
    """Verify the usage key is absent unless usage hosts are given."""
    # Given a report
    report = build_report(nodes=[], jobs=[], allocs=[], config=_CONFIG)

    # When building without usage hosts
    document = _encoded(build_status_json(report))

    # Then the key is not in the document
    assert "usage" not in document


def test_job_details_json_shape() -> None:
    """Verify the job document's fields, with unknown values null and known-empty lists empty."""
    # Given a job with unknown URLs, one task with usage, and one without
    usage = task_usage_row(
        "app", job="web", cpu_mhz=50.0, memory_bytes=1024, memory_limit_bytes=2048
    )
    job = JobDetail(
        job_id="web-id",
        namespace="apps",
        name="web",
        type="service",
        status="degraded",
        nomad_status="running",
        urls=None,
        urls_complete=False,
        allocations=[
            AllocDetail(
                alloc_id="a1",
                group="frontend",
                node_id="n1",
                node_name="node1",
                status="running",
                run_start_ns=1_764_090_000 * 10**9,
                ports=[
                    PortRow(label="http", host="10.0.0.1", port=8080, services=None),
                    PortRow(label=None, host="10.0.0.1", port=9090, services=[]),
                ],
                tasks=[
                    TaskRow(name="app", state="running", usage=usage),
                    TaskRow(name="init", state="complete", usage=None),
                ],
                logs=[TaskLog(task="app", stream="stdout", lines=["ready"])],
            )
        ],
    )

    # When building the JSON document
    document = _encoded(build_job_details_json([job]))

    # Then it matches the contract, without logs
    assert document == {
        "jobs": [
            {
                "id": "web-id",
                "namespace": "apps",
                "name": "web",
                "type": "service",
                "status": "degraded",
                "nomad_status": "running",
                "urls": None,
                "urls_complete": False,
                "allocations": [
                    {
                        "id": "a1",
                        "group": "frontend",
                        "node": "node1",
                        "status": "running",
                        "started_at": "2025-11-25T17:00:00Z",
                        "ports": [
                            {"label": "http", "host": "10.0.0.1", "port": 8080, "services": None},
                            {"label": None, "host": "10.0.0.1", "port": 9090, "services": []},
                        ],
                        "tasks": [
                            {
                                "name": "app",
                                "state": "running",
                                "cpu_mhz": 50.0,
                                "memory_bytes": 1024,
                                "memory_limit_bytes": 2048,
                            },
                            {
                                "name": "init",
                                "state": "complete",
                                "cpu_mhz": None,
                                "memory_bytes": None,
                                "memory_limit_bytes": None,
                            },
                        ],
                    }
                ],
            }
        ]
    }
