"""Build the per-host resource usage report behind ``nd status --usage``."""

from __future__ import annotations

import asyncio
import functools
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nd.commands.status.report import NodeRow, ServerInfo, correlate_nodes
from nd.commands.status.requests import BoundedRequests
from nd.nomad.errors import StatsPermissionError
from nd.ui.units import BYTES_PER_MIB

if TYPE_CHECKING:
    from nd.nomad import NomadClient
    from nd.nomad.models.allocation import AllocListStub
    from nd.nomad.models.job import JobListStub
    from nd.nomad.models.node import NodeListStub
    from nd.nomad.models.stats import AllocResourceUsage, HostStats

_ACL_HINT = "The token needs the node:read and namespace:read-job ACL capabilities."


def _fraction(numerator: float, denominator: float) -> float | None:
    """Divide, giving None when the denominator is zero or negative."""
    if denominator <= 0:
        return None
    return numerator / denominator


@dataclass(frozen=True)
class TaskUsage:
    """Live usage of one task against its reservation."""

    job_id: str
    namespace: str
    job_name: str
    alloc_id: str
    task: str
    show_alloc: bool
    cpu_mhz: float | None
    memory_bytes: int | None
    memory_limit_bytes: int | None

    @property
    def memory_limit_fraction(self) -> float | None:
        """Share of the memory limit in use, or None when either figure is unknown."""
        if self.memory_bytes is None or self.memory_limit_bytes is None:
            return None
        return _fraction(self.memory_bytes, self.memory_limit_bytes)


@dataclass(frozen=True)
class HostUsage:
    """Live usage and reservations of one host, with its running tasks."""

    node: NodeRow
    stats_available: bool
    cpu_percent: float | None
    cpu_capacity_mhz: int | None
    memory_used_bytes: int | None
    memory_total_bytes: int | None
    memory_allocated_fraction: float | None
    tasks: list[TaskUsage]

    @property
    def memory_used_fraction(self) -> float | None:
        """Share of host memory in use, or None when unknown."""
        if self.memory_used_bytes is None or self.memory_total_bytes is None:
            return None
        return _fraction(self.memory_used_bytes, self.memory_total_bytes)


@dataclass(frozen=True)
class UsageStats:
    """Fetched stats keyed by allocation ID and node ID; None means the request failed."""

    alloc_stats: dict[str, AllocResourceUsage | None]
    host_stats: dict[str, HostStats | None]


async def fetch_usage_stats(
    client: NomadClient, *, allocs: list[AllocListStub], nodes: list[NodeListStub]
) -> UsageStats:
    """Query live stats for every running allocation and ready node, a bounded number at a time.

    A request that fails or times out maps to None so one unreachable node does not hide
    the others.

    Args:
        client: Open Nomad client.
        allocs: Allocations to filter for running ones.
        nodes: Nodes to filter for ready ones.

    Returns:
        UsageStats: Stats keyed by allocation ID and node ID.

    Raises:
        StatsPermissionError: Every request was refused with HTTP 403.
    """
    requests = BoundedRequests()
    alloc_ids = [alloc.id for alloc in _running_allocs(allocs)]
    node_ids = [node.id for node in _ready_nodes(nodes)]
    alloc_results, node_results = await asyncio.gather(
        asyncio.gather(
            *(
                requests.fetch(
                    functools.partial(client.allocations.stats, alloc_id),
                    kind="stats",
                    target=f"allocation {alloc_id}",
                )
                for alloc_id in alloc_ids
            )
        ),
        asyncio.gather(
            *(
                requests.fetch(
                    functools.partial(client.nodes.host_stats, node_id),
                    kind="stats",
                    target=f"node {node_id}",
                )
                for node_id in node_ids
            )
        ),
    )
    alloc_stats = dict(zip(alloc_ids, alloc_results, strict=True))
    host_stats = dict(zip(node_ids, node_results, strict=True))

    requested = len(alloc_ids) + len(node_ids)
    if requested and requests.refused["stats"] == requested:
        msg = f"Nomad refused all {requested} resource stats requests (HTTP 403). {_ACL_HINT}"
        raise StatsPermissionError(msg)
    return UsageStats(alloc_stats=alloc_stats, host_stats=host_stats)


def _running_allocs(allocs: list[AllocListStub]) -> list[AllocListStub]:
    """Select the current allocations that are running, the ones worth querying for stats.

    Returns:
        list[AllocListStub]: Current allocations with ``client_status == "running"``.
    """
    return [a for a in allocs if a.is_current and a.client_status == "running"]


def _ready_nodes(nodes: list[NodeListStub]) -> list[NodeListStub]:
    """Select the nodes that are ready, the only ones that can answer a stats request.

    Returns:
        list[NodeListStub]: Nodes with ``status == "ready"``.
    """
    return [node for node in nodes if node.status == "ready"]


def task_usage(
    *,
    alloc: AllocListStub,
    job_names: dict[str, str],
    show_alloc: bool,
    usage: AllocResourceUsage | None,
) -> list[TaskUsage]:
    """Build a row per running task, to compare its live use with its reservation.

    Finished and unstarted tasks have no row.

    Args:
        alloc: Allocation whose tasks to read.
        job_names: Job names keyed by job ID.
        show_alloc: Whether a row must name its allocation to be told from its siblings.
        usage: The allocation's live usage, or None when unknown.

    Returns:
        list[TaskUsage]: One entry per running task, sorted by name.
    """
    rows: list[TaskUsage] = []
    reserved = alloc.allocated_resources.tasks if alloc.allocated_resources else {}
    for task in alloc.running_task_names:
        resources = reserved.get(task)
        live_usage = usage.tasks.get(task) if usage else None
        resource_usage = live_usage.resource_usage if live_usage else None
        cpu = resource_usage.cpu_stats if resource_usage else None
        memory = resource_usage.memory_stats if resource_usage else None
        limit_mb = (
            (resources.memory.memory_max_mb or resources.memory.memory_mb) if resources else 0
        )
        rows.append(
            TaskUsage(
                job_id=alloc.job_id,
                namespace=alloc.namespace,
                job_name=job_names.get(alloc.job_id, alloc.job_id),
                alloc_id=alloc.id,
                task=task,
                show_alloc=show_alloc,
                cpu_mhz=cpu.total_ticks if cpu else None,
                memory_bytes=memory.used_bytes if memory else None,
                memory_limit_bytes=limit_mb * BYTES_PER_MIB if limit_mb else None,
            )
        )
    return rows


def _capacity(total: int, reserved: int) -> int | None:
    """Give what the node can schedule after its OS reservation, or None when nothing is left."""
    capacity = total - reserved
    return capacity if capacity > 0 else None


def _allocated_fraction(node: NodeListStub | None, allocs: list[AllocListStub]) -> float | None:
    if node is None or node.node_resources is None:
        return None
    reserved = node.reserved_resources.memory.memory_mb if node.reserved_resources else 0
    capacity = _capacity(node.node_resources.memory.memory_mb, reserved)
    if capacity is None:
        return None
    allocated_mb = sum(
        task.memory.memory_mb
        for a in allocs
        if a.allocated_resources
        for task in a.allocated_resources.tasks.values()
    )
    return allocated_mb / capacity


def _cpu_capacity(node: NodeListStub | None) -> int | None:
    if node is None or node.node_resources is None:
        return None
    reserved = node.reserved_resources.cpu.cpu_shares if node.reserved_resources else 0
    return _capacity(node.node_resources.cpu.cpu_shares, reserved)


def _host_usage(
    *,
    row: NodeRow,
    node: NodeListStub | None,
    host_allocs: list[AllocListStub],
    job_names: dict[str, str],
    stats: UsageStats,
) -> HostUsage:
    host = stats.host_stats.get(row.link_id) if row.link_id else None
    memory = host.memory if host else None
    repeats = Counter(a.job_id for a in host_allocs)
    tasks = [
        task
        for alloc in host_allocs
        for task in task_usage(
            alloc=alloc,
            job_names=job_names,
            show_alloc=repeats[alloc.job_id] > 1,
            usage=stats.alloc_stats.get(alloc.id),
        )
    ]
    tasks.sort(key=lambda t: (t.memory_bytes is None, -(t.memory_bytes or 0)))
    return HostUsage(
        node=row,
        stats_available=host is not None and memory is not None,
        cpu_percent=host.cpu_percent if host else None,
        cpu_capacity_mhz=_cpu_capacity(node),
        memory_used_bytes=memory.used if memory else None,
        memory_total_bytes=memory.total if memory else None,
        memory_allocated_fraction=_allocated_fraction(node, host_allocs),
        tasks=tasks,
    )


def _sort_key(host: HostUsage) -> tuple[int, float]:
    if host.node.link_id is None:
        return (2, 0.0)
    fraction = host.memory_used_fraction
    if not host.stats_available or fraction is None:
        return (1, 0.0)
    return (0, -fraction)


def build_usage_report(
    *,
    nodes: list[NodeListStub],
    jobs: list[JobListStub],
    allocs: list[AllocListStub],
    servers: list[ServerInfo],
    stats: UsageStats,
) -> list[HostUsage]:
    """Combine live stats with reservations into one usage entry per host.

    Hosts sort by memory in use, highest first, then hosts without stats, then
    server-only hosts. Tasks sort by memory, highest first, with unknown last.

    Returns:
        list[HostUsage]: One entry per host.
    """
    job_names = {job.id: job.name for job in jobs}
    nodes_by_id = {node.id: node for node in nodes}
    running = _running_allocs(allocs)
    hosts = [
        _host_usage(
            row=row,
            node=nodes_by_id.get(row.link_id) if row.link_id else None,
            host_allocs=[a for a in running if a.node_id == row.link_id] if row.link_id else [],
            job_names=job_names,
            stats=stats,
        )
        for row in correlate_nodes(nodes=nodes, servers=servers)
    ]
    return sorted(hosts, key=_sort_key)
