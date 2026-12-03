"""Fetch and build the details of one job behind ``nd status NAME``."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nd.commands.status.report import (
    ACTIVE_ALLOC_STATUSES,
    first_task_start_ns,
    job_display_statuses,
)
from nd.commands.status.requests import BoundedRequests, debug_failed_request
from nd.commands.status.traefik import traefik_urls
from nd.commands.status.usage import task_usage
from nd.constants import TASK_RUNNING_STATE
from nd.nodes import node_label
from nd.nomad import NomadLogNotFoundError
from nd.ui.alloc_rows import task_status

if TYPE_CHECKING:
    from collections.abc import Iterable

    from nd.commands.status.requests import RequestKind
    from nd.commands.status.usage import TaskUsage
    from nd.nomad import NomadClient
    from nd.nomad.models.allocation import AllocListStub, TaskState
    from nd.nomad.models.job import JobListStub
    from nd.nomad.models.service import ServiceRegistration
    from nd.nomad.models.stats import AllocResourceUsage

type LogStream = Literal["stdout", "stderr"]

_LOG_STREAMS: tuple[LogStream, ...] = ("stdout", "stderr")


@dataclass(frozen=True, kw_only=True)
class PortRow:
    """One address an allocation listens on, with the services registered there."""

    # None for a service address that matches no reserved port
    label: str | None
    host: str
    port: int
    # None when the services are unknown
    services: list[str] | None


@dataclass(frozen=True, kw_only=True)
class TaskRow:
    """One task's state, with its live usage when it runs."""

    name: str
    state: str
    usage: TaskUsage | None


@dataclass(frozen=True, kw_only=True)
class TaskLog:
    """The last lines of one log stream of a task."""

    task: str
    stream: LogStream
    # None when the log could not be read
    lines: list[str] | None


@dataclass(frozen=True, kw_only=True)
class AllocDetail:
    """One allocation with its ports, tasks, and recent output."""

    alloc_id: str
    group: str
    node_id: str
    node_name: str
    status: str
    # 0 when no task has started
    run_start_ns: int
    ports: list[PortRow]
    tasks: list[TaskRow]
    logs: list[TaskLog]


@dataclass(frozen=True, kw_only=True)
class JobDetail:
    """One job with its URLs and current allocations."""

    job_id: str
    namespace: str
    name: str
    type: str
    # The status to display, which can be "degraded"
    status: str
    # The status as Nomad reports it
    nomad_status: str
    # None when the URLs are unknown
    urls: list[str] | None
    # Whether the services of every shown allocation were read; False means URLs can be missing
    urls_complete: bool
    allocations: list[AllocDetail]


@dataclass(frozen=True, kw_only=True)
class AllocExtras:
    """Data fetched per allocation; None means the request failed or was not made."""

    stats: AllocResourceUsage | None
    services: list[ServiceRegistration] | None
    logs: list[TaskLog]


@dataclass(frozen=True, kw_only=True)
class DetailExtras:
    """Fetched data keyed by allocation ID, and the kinds of request the token may not make."""

    by_alloc: dict[str, AllocExtras]
    refused: list[RequestKind]


def shown_allocs(job: JobListStub, allocs: list[AllocListStub]) -> list[AllocListStub]:
    """Select the allocations that make up a job's current work, the ones worth detailing.

    An allocation that Nomad is stopping or replacing still counts while it runs.

    Args:
        job: The job to show.
        allocs: Allocations of any job.

    Returns:
        list[AllocListStub]: The job's allocations that are running or pending, or that
            ended without completing and are still current.
    """
    return [
        alloc
        for alloc in allocs
        if (alloc.namespace, alloc.job_id) == (job.namespace, job.id)
        and (
            alloc.client_status in ACTIVE_ALLOC_STATUSES
            or (alloc.is_current and alloc.client_status != "complete")
        )
    ]


def repeated_names(names: Iterable[str]) -> set[str]:
    """Find the job names that need a namespace beside them to be told apart.

    Args:
        names: The name of each job on display.

    Returns:
        set[str]: The names that occur more than once.
    """
    return {name for name, count in Counter(names).items() if count > 1}


def log_tasks(alloc: AllocListStub) -> list[str]:
    """Name the tasks whose recent output tells what the allocation does or why it failed.

    Args:
        alloc: The allocation to read.

    Returns:
        list[str]: Running, failed, and crash-looping tasks, running ones first.
    """
    return [
        name
        for name in _task_names(alloc)
        if (state := alloc.task_states.get(name)) is not None and _has_relevant_log(state)
    ]


def _has_relevant_log(state: TaskState) -> bool:
    # Nomad reports a crash-looping task as pending between its restarts
    if state.state == "pending":
        return state.restarts > 0
    return state.has_run and (state.state == TASK_RUNNING_STATE or state.failed)


def _task_names(alloc: AllocListStub) -> list[str]:
    """Name every known task, running ones first; a pending allocation has only reservations."""
    reserved = alloc.allocated_resources.tasks if alloc.allocated_resources else {}
    running = set(alloc.running_task_names)
    return sorted({*alloc.task_states, *reserved}, key=lambda name: (name not in running, name))


async def fetch_detail_extras(
    client: NomadClient, *, allocs: list[AllocListStub], log_lines: int
) -> DetailExtras:
    """Fetch the usage, services, and recent logs of allocations, a bounded number at a time.

    A request that fails leaves only its own data unknown, so one unreachable node does not
    hide the rest of the job.

    Args:
        client: Open Nomad client.
        allocs: Allocations to read, as from ``shown_allocs``.
        log_lines: Lines to read per log stream; 0 reads no logs.

    Returns:
        DetailExtras: The data per allocation, and the kinds of request Nomad refused.
    """
    requests = BoundedRequests()

    async def fetch_stats(alloc: AllocListStub) -> AllocResourceUsage | None:
        # Only a running allocation has live usage
        if alloc.client_status != "running":
            return None
        return await requests.fetch(
            lambda: client.allocations.stats(alloc.id),
            kind="stats",
            target=_request_target(alloc.id),
        )

    async def fetch_services(alloc: AllocListStub) -> list[ServiceRegistration] | None:
        return await requests.fetch(
            lambda: client.allocations.services(alloc.id, namespace=alloc.namespace),
            kind="services",
            target=_request_target(alloc.id),
        )

    async def fetch_log(alloc_id: str, task: str, stream: LogStream) -> TaskLog:
        lines = await requests.fetch(
            lambda: _tail_log(client, alloc_id=alloc_id, task=task, stream=stream, lines=log_lines),
            kind="logs",
            target=_request_target(alloc_id),
        )
        return TaskLog(task=task, stream=stream, lines=lines)

    async def fetch_logs(alloc: AllocListStub) -> list[TaskLog]:
        if log_lines <= 0:
            return []
        return await asyncio.gather(
            *(
                fetch_log(alloc_id=alloc.id, task=task, stream=stream)
                for task in log_tasks(alloc)
                for stream in _LOG_STREAMS
            )
        )

    async def fetch_alloc(alloc: AllocListStub) -> AllocExtras:
        stats, services, logs = await asyncio.gather(
            fetch_stats(alloc), fetch_services(alloc), fetch_logs(alloc)
        )
        return AllocExtras(stats=stats, services=services, logs=logs)

    extras = await asyncio.gather(*(fetch_alloc(alloc) for alloc in allocs))
    return DetailExtras(
        by_alloc={alloc.id: found for alloc, found in zip(allocs, extras, strict=True)},
        refused=requests.refused_kinds,
    )


async def _tail_log(
    client: NomadClient, *, alloc_id: str, task: str, stream: LogStream, lines: int
) -> list[str]:
    """Read a log's last lines, with a log that does not exist yet read as empty."""
    try:
        return await client.allocations.tail_log(alloc_id, task=task, stream=stream, lines=lines)
    except NomadLogNotFoundError as error:
        debug_failed_request(error, kind="logs", target=_request_target(alloc_id))
        return []


def _request_target(alloc_id: str) -> str:
    return f"allocation {alloc_id}"


def build_job_detail(
    *,
    job: JobListStub,
    allocs: list[AllocListStub],
    node_names: dict[str, str],
    extras: DetailExtras,
) -> JobDetail:
    """Combine a job's listings with its fetched data into what the detail view shows.

    Args:
        job: The job to show.
        allocs: Allocations of any job, listed with their reserved resources.
        node_names: Node names keyed by node ID.
        extras: Fetched data covering every allocation ``shown_allocs`` selects for the job.

    Returns:
        JobDetail: The job, its allocations sorted by group, node name, and ID.
    """
    shown = shown_allocs(job=job, allocs=allocs)
    services = [extras.by_alloc[alloc.id].services for alloc in shown]
    details = [
        _alloc_detail(alloc=alloc, job=job, node_names=node_names, extras=extras.by_alloc[alloc.id])
        for alloc in shown
    ]
    return JobDetail(
        job_id=job.id,
        namespace=job.namespace,
        name=job.name,
        type=job.type,
        status=job_display_statuses(jobs=[job], live_allocs=shown)[job.id],
        nomad_status=job.status,
        urls=_job_urls(services),
        urls_complete=None not in services,
        allocations=sorted(details, key=lambda d: (d.group, d.node_name, d.alloc_id)),
    )


def _job_urls(services_by_alloc: list[list[ServiceRegistration] | None]) -> list[str] | None:
    """Collect each URL once, or None when none were found and some services are unknown."""
    urls = list(
        dict.fromkeys(
            url
            for services in services_by_alloc
            for service in services or []
            for url in traefik_urls(service.tags)
        )
    )
    if not urls and None in services_by_alloc:
        return None
    return urls


def _alloc_detail(
    *, alloc: AllocListStub, job: JobListStub, node_names: dict[str, str], extras: AllocExtras
) -> AllocDetail:
    return AllocDetail(
        alloc_id=alloc.id,
        group=alloc.task_group,
        node_id=alloc.node_id,
        node_name=node_label(node_names=node_names, node_id=alloc.node_id),
        status=alloc.client_status,
        run_start_ns=first_task_start_ns(alloc),
        ports=_port_rows(alloc=alloc, services=extras.services),
        tasks=_task_rows(alloc=alloc, job=job, stats=extras.stats),
        logs=extras.logs,
    )


def _port_rows(alloc: AllocListStub, services: list[ServiceRegistration] | None) -> list[PortRow]:
    """List the reserved ports, then the service addresses that match none of them."""
    ports = alloc.allocated_resources.ports if alloc.allocated_resources else []
    names_by_address: dict[tuple[str, int], list[str]] = {}
    for service in services or []:
        names = names_by_address.setdefault((service.address, service.port), [])
        if service.service_name not in names:
            names.append(service.service_name)

    rows = [
        PortRow(
            label=port.label,
            host=port.host_ip,
            port=port.value,
            services=None
            if services is None
            else names_by_address.get((port.host_ip, port.value), []),
        )
        for port in ports
    ]
    reserved = {(port.host_ip, port.value) for port in ports}
    rows.extend(
        PortRow(label=None, host=host, port=port, services=names)
        for (host, port), names in names_by_address.items()
        if (host, port) not in reserved
    )
    return rows


def _task_rows(
    *, alloc: AllocListStub, job: JobListStub, stats: AllocResourceUsage | None
) -> list[TaskRow]:
    usage_by_task = {
        usage.task: usage
        for usage in task_usage(
            alloc=alloc, job_names={job.id: job.name}, show_alloc=False, usage=stats
        )
    }
    rows: list[TaskRow] = []
    for name in _task_names(alloc):
        state = alloc.task_states.get(name)
        rows.append(
            TaskRow(
                name=name,
                state=task_status(state=state.state, failed=state.failed) if state else "pending",
                usage=usage_by_task.get(name),
            )
        )
    return rows
