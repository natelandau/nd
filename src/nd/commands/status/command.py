"""Typer wiring and async data collection for ``nd status``."""

from __future__ import annotations

import asyncio
import contextlib
import functools
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING, Annotated

import typer
from nclutils import pp
from nclutils.pp import Verbosity

from nd.commands._common import (
    StepLike,
    VerboseOption,
    command_app,
    configure_verbosity,
    list_volumes_or_empty,
    record_step,
)
from nd.commands.status.job_detail import (
    build_job_detail,
    fetch_detail_extras,
    repeated_names,
    shown_allocs,
)
from nd.commands.status.json_output import build_job_details_json, build_status_json
from nd.commands.status.render import render_hosts, render_report
from nd.commands.status.render_job_detail import render_job_details
from nd.commands.status.render_usage import render_usage, usage_view
from nd.commands.status.report import build_host_report, build_report
from nd.commands.status.usage import build_usage_report, fetch_usage_stats
from nd.constants import STATUS_LOG_LINES, USAGE_WATCH_INTERVAL_SECONDS
from nd.nodes import map_node_names
from nd.nomad import NomadClient, NomadConfig
from nd.nomad.errors import NomadError, StatsPermissionError
from nd.targets import match_targets, select_targets
from nd.ui.json_output import print_json
from nd.ui.prompts import NARROW_JOB_REMEDY
from nd.ui.scrolling_live import ScrollingLive
from nd.ui.text import plural, untrusted_markup

if TYPE_CHECKING:
    from nd.commands.status.job_detail import JobDetail
    from nd.commands.status.report import HostPanel, StatusReport
    from nd.commands.status.requests import RequestKind
    from nd.commands.status.usage import HostUsage, UsageStats
    from nd.nomad.models.agent import AgentMember
    from nd.nomad.models.allocation import AllocListStub
    from nd.nomad.models.deployment import Deployment
    from nd.nomad.models.evaluation import EvalListStub
    from nd.nomad.models.job import JobListStub
    from nd.nomad.models.node import NodeListStub
    from nd.nomad.models.volume import HostVolumeListStub


app = command_app()


@app.callback(invoke_without_command=True)
def status(  # noqa: PLR0913
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="Show the details of the jobs whose name contains this."),
    ] = None,
    verbose: VerboseOption = 0,
    hosts: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--hosts", help="Pivot the dashboard to one panel per host (jobs, status, uptime)."
        ),
    ] = False,
    json_output: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--json",
            help="Print a JSON object on stdout instead of the dashboard: health, cluster, servers, "
            "nodes, jobs, allocations, volumes, deployments, problem_evaluations, hosts "
            "with --hosts, and usage with --usage. With NAME, the object holds only jobs: every "
            "matching job with its URLs, allocations, ports, and tasks, without logs.",
        ),
    ] = False,
    usage: Annotated[  # noqa: FBT002
        bool,
        typer.Option("--usage", help="Show live CPU and memory use per host and task."),
    ] = False,
    watch: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--watch",
            help="With --usage, refresh a full-screen, scrollable view every few seconds "
            "until Ctrl-C.",
        ),
    ] = False,
    tail: Annotated[
        int | None,
        typer.Option(
            "--tail",
            min=0,
            help="With NAME, show this many lines of stdout and stderr for each running or failed "
            f"task (default {STATUS_LOG_LINES}). 0 hides the logs.",
        ),
    ] = None,
) -> None:
    """Show an at-a-glance overview of the Nomad cluster, or the details of the jobs NAME matches."""
    _reject_option_conflicts(
        name=name, hosts=hosts, json_output=json_output, usage=usage, watch=watch, tail=tail
    )
    verbose = configure_verbosity(ctx, verbose, json_output=json_output)
    if name is not None:
        # The JSON document has no logs
        log_lines = 0 if json_output else STATUS_LOG_LINES if tail is None else tail
        _show_job_details(name, log_lines=log_lines, json_output=json_output, verbose=verbose)
        return
    if watch:
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_watch_usage(verbose=verbose))
        return
    usage_hosts: list[HostUsage] | None = None
    host_panels: list[HostPanel] = []
    if usage:
        report, usage_hosts = asyncio.run(_collect_usage(verbose=verbose))
    else:
        report, host_panels = asyncio.run(_collect(verbose=verbose, hosts=hosts))
    if json_output:
        print_json(
            build_status_json(
                report=report,
                host_panels=host_panels if hosts else None,
                usage_hosts=usage_hosts,
            )
        )
        return
    if verbose:  # separate the progress tree from the dashboard
        pp.console().print()
    if usage_hosts is not None:
        render_usage(report, usage_hosts)
    elif hosts:
        render_hosts(report, host_panels)
    else:
        render_report(report)


def _reject_option_conflicts(
    *,
    name: str | None,
    hosts: bool,
    json_output: bool,
    usage: bool,
    watch: bool,
    tail: int | None,
) -> None:
    """Fail with a usage error when options do not work together.

    Raises:
        typer.BadParameter: Two options conflict, or one lacks the option or name it needs.
    """
    if name is not None and (hosts or usage or watch):
        msg = "--hosts, --usage, and --watch show the whole cluster; pass them without a job name."
        raise typer.BadParameter(msg, param_hint="NAME")
    if tail is not None and name is None:
        msg = "--tail sets the log lines of a job; pass a job name with it."
        raise typer.BadParameter(msg, param_hint="--tail")
    if tail is not None and json_output:
        msg = "--json omits logs and cannot be combined with --tail."
        raise typer.BadParameter(msg, param_hint="--tail")
    if usage and hosts:
        msg = "--usage and --hosts are separate views; pass one."
        raise typer.BadParameter(msg, param_hint="--usage")
    if watch and not usage:
        msg = "--watch refreshes the usage view; pass --usage with it."
        raise typer.BadParameter(msg, param_hint="--watch")
    if watch and json_output:
        msg = "--watch redraws the terminal and cannot be combined with --json."
        raise typer.BadParameter(msg, param_hint="--watch")


def _show_job_details(name: str, *, log_lines: int, json_output: bool, verbose: int) -> None:
    """Print the details of the jobs a name matches, as panels or as a JSON document."""
    config = _resolve_config()
    jobs, refused = asyncio.run(
        _collect_job_details(
            name,
            config=config,
            log_lines=log_lines,
            json_output=json_output,
            verbose=verbose,
        )
    )
    if refused:
        pp.warning(f"Nomad refused to return {', '.join(refused)} (HTTP 403)")
    if json_output:
        print_json(build_job_details_json(jobs))
        return
    if verbose:  # separate the progress tree from the panels
        pp.console().print()
    render_job_details(jobs, ui_url=config.ui_base)


@dataclass(frozen=True, kw_only=True)
class ClusterSnapshot:
    """Every list the status views read, fetched in one concurrent round."""

    nodes: list[NodeListStub]
    jobs: list[JobListStub]
    allocs: list[AllocListStub]
    members: list[AgentMember]
    leader: str
    deployments: list[Deployment]
    evals: list[EvalListStub]
    volumes: list[HostVolumeListStub]


def _resolve_config() -> NomadConfig:
    """Resolve the Nomad connection settings and log them at ``-v``."""
    config = NomadConfig.resolve()
    pp.debug(
        "Resolved Nomad config",
        details=[
            f"address={config.address}",
            f"region={config.region}",
            f"namespace={config.namespace}",
        ],
    )
    return config


def _elapsed_suffix(start: float, *, verbose: int) -> str:
    """Format the time since a ``perf_counter`` reading at ``-vv``, or nothing below it."""
    if verbose < Verbosity.TRACE:
        return ""
    return f" → {(perf_counter() - start) * 1000:.0f}ms"


def _query_step(
    verbose: int, *, title: str = "Querying Nomad cluster"
) -> contextlib.AbstractContextManager[StepLike | None]:
    """Open the ``-v`` progress tree of requests, or nothing in the default view.

    ``-vv`` adds each response's item count and elapsed time.
    """
    return pp.step(title) if verbose else contextlib.nullcontext(None)


async def _fetch_cluster(
    client: NomadClient, *, step: StepLike | None, verbose: int, resources: bool
) -> ClusterSnapshot:
    """Fetch all cluster endpoints concurrently so every view shares one round trip.

    Args:
        client: Open Nomad client.
        step: The progress step that records each request, or None to record nothing.
        verbose: The effective verbosity.
        resources: Ask Nomad to include resource reservations on nodes and allocations.

    Returns:
        ClusterSnapshot: The decoded lists.
    """
    fetch = functools.partial(record_step, step=step, verbose=verbose, count_items=True)
    # Two gathers of four, because the typed overloads of `asyncio.gather` stop at six
    (nodes, jobs, allocs, members), (leader, deployments, evals, volumes) = await asyncio.gather(
        asyncio.gather(
            fetch(client.nodes.list(resources=resources), method="GET", path="/nodes"),
            fetch(client.jobs.list(), method="GET", path="/jobs"),
            fetch(client.allocations.list(resources=resources), method="GET", path="/allocations"),
            fetch(client.agent.members(), method="GET", path="/agent/members"),
        ),
        asyncio.gather(
            fetch(client.status.leader(), method="GET", path="/status/leader"),
            fetch(client.deployments.list(), method="GET", path="/deployments"),
            fetch(client.evaluations.list(), method="GET", path="/evaluations"),
            fetch(list_volumes_or_empty(client), method="GET", path="/volumes"),
        ),
    )
    return ClusterSnapshot(
        nodes=nodes,
        jobs=jobs,
        allocs=allocs,
        members=members,
        leader=leader,
        deployments=deployments,
        evals=evals,
        volumes=volumes,
    )


async def _fetch_report(
    client: NomadClient,
    *,
    config: NomadConfig,
    step: StepLike | None,
    verbose: int,
    resources: bool,
) -> tuple[StatusReport, ClusterSnapshot]:
    """Fetch the cluster and build the status report every view starts from.

    Returns:
        tuple[StatusReport, ClusterSnapshot]: The report and the lists it was built from.
    """
    snapshot = await _fetch_cluster(client, step=step, verbose=verbose, resources=resources)
    report = build_report(
        nodes=snapshot.nodes,
        jobs=snapshot.jobs,
        allocs=snapshot.allocs,
        config=config,
        members=snapshot.members,
        leader=snapshot.leader,
        deployments=snapshot.deployments,
        evals=snapshot.evals,
        volumes=snapshot.volumes,
    )
    return report, snapshot


async def _fetch_stats(
    client: NomadClient, *, snapshot: ClusterSnapshot, step: StepLike | None, verbose: int
) -> UsageStats:
    """Fetch live stats for the snapshot's running allocations and ready nodes.

    Records one line for the whole fan-out on the progress step, since it is many requests.

    Raises:
        StatsPermissionError: The token is refused on every stats request.
    """
    start = perf_counter()
    stats = await fetch_usage_stats(client, allocs=snapshot.allocs, nodes=snapshot.nodes)
    if step is not None:
        allocations = plural(len(stats.alloc_stats), "allocation")
        nodes = plural(len(stats.host_stats), "node")
        elapsed = _elapsed_suffix(start, verbose=verbose)
        step.sub(f"client stats ({allocations}, {nodes}){elapsed}")
    return stats


async def _usage_frame(
    client: NomadClient, *, config: NomadConfig, step: StepLike | None, verbose: int
) -> tuple[StatusReport, list[HostUsage]]:
    """Fetch the cluster with reservations plus live stats and build one usage view.

    Raises:
        StatsPermissionError: The token is refused on every stats request.
    """
    report, snapshot = await _fetch_report(
        client, config=config, step=step, verbose=verbose, resources=True
    )
    stats = await _fetch_stats(client, snapshot=snapshot, step=step, verbose=verbose)
    hosts = build_usage_report(
        nodes=snapshot.nodes,
        jobs=snapshot.jobs,
        allocs=snapshot.allocs,
        servers=report.servers,
        stats=stats,
    )
    return report, hosts


async def _collect_usage(*, verbose: int) -> tuple[StatusReport, list[HostUsage]]:
    """Connect and build the usage view once, for a snapshot or a JSON document.

    Raises:
        StatsPermissionError: The token is refused on every stats request.
    """
    config = _resolve_config()
    async with NomadClient(config) as client:
        with _query_step(verbose) as step:
            return await _usage_frame(client, config=config, step=step, verbose=verbose)


async def _watch_usage(*, verbose: int) -> None:
    """Redraw the usage view full screen every few seconds until interrupted.

    One client serves every refresh, so connections stay open between frames. The first
    fetch runs before the view opens, so its ``-v`` request tree stays in the scrollback.
    A refresh that fails keeps the last good frame on screen with a notice. A failure of
    the first fetch, or a permission error, ends the watch.
    """
    config = _resolve_config()
    async with NomadClient(config) as client:
        with _query_step(verbose) as step:
            report, hosts = await _usage_frame(client, config=config, step=step, verbose=verbose)
        with ScrollingLive(
            usage_view(report, hosts), console=pp.console(), full_screen=True
        ) as live:
            while True:
                await asyncio.sleep(USAGE_WATCH_INTERVAL_SECONDS)
                try:
                    report, hosts = await _usage_frame(
                        client, config=config, step=None, verbose=verbose
                    )
                except StatsPermissionError:
                    # Caught before NomadError: a refused token stays refused, so retrying is futile
                    raise
                except NomadError as exc:
                    live.update(
                        usage_view(report, hosts),
                        notice=f"[yellow]Last refresh failed: {untrusted_markup(str(exc))}[/]",
                    )
                else:
                    live.update(usage_view(report, hosts))


async def _collect(*, verbose: int, hosts: bool = False) -> tuple[StatusReport, list[HostPanel]]:
    """Fetch all cluster endpoints concurrently and build the report and host panels.

    Both views share one fetch: the default dashboard consumes the `StatusReport`, and
    ``--hosts`` also consumes the per-host panels, which are built only when ``hosts``
    is set.
    """
    config = _resolve_config()
    async with NomadClient(config) as client:
        with _query_step(verbose) as step:
            report, snapshot = await _fetch_report(
                client, config=config, step=step, verbose=verbose, resources=False
            )
    host_panels = (
        build_host_report(
            nodes=snapshot.nodes,
            jobs=snapshot.jobs,
            allocs=snapshot.allocs,
            servers=report.servers,
        )
        if hosts
        else []
    )
    return report, host_panels


async def _collect_job_details(
    name: str, *, config: NomadConfig, log_lines: int, json_output: bool, verbose: int
) -> tuple[list[JobDetail], list[RequestKind]]:
    """Select the jobs a name matches and fetch what the detail view shows of them.

    Args:
        name: The job name substring.
        config: The Nomad connection settings.
        log_lines: Lines to read per log stream; 0 reads no logs.
        json_output: Select every match, since a prompt would break a pipeline.
        verbose: The effective verbosity.

    Returns:
        tuple[list[JobDetail], list[RequestKind]]: The jobs, and the kinds of request that
            Nomad refused.
    """
    async with NomadClient(config) as client:
        # The step closes before the selection, so its tree cannot draw over a prompt
        with _query_step(verbose) as step:
            fetch = functools.partial(record_step, step=step, verbose=verbose, count_items=True)
            jobs, allocs, nodes = await asyncio.gather(
                fetch(client.jobs.list(), method="GET", path="/jobs"),
                fetch(client.allocations.list(resources=True), method="GET", path="/allocations"),
                fetch(client.nodes.list(), method="GET", path="/nodes"),
            )
        if json_output:
            selected = match_targets(jobs, name, name_of=lambda j: j.name, miss_noun="job")
        else:
            repeated = repeated_names(job.name for job in jobs)
            selected = await select_targets(
                jobs,
                name,
                name_of=lambda j: j.name,
                label_of=lambda j: f"{j.name} ({j.namespace})" if j.name in repeated else j.name,
                prompt="Select jobs to show",
                miss_noun="job",
                remedy=NARROW_JOB_REMEDY,
            )
        shown = [alloc for job in selected for alloc in shown_allocs(job=job, allocs=allocs)]
        with _query_step(verbose, title="Querying job details") as step:
            start = perf_counter()
            extras = await fetch_detail_extras(client, allocs=shown, log_lines=log_lines)
            if step is not None:
                requests = "stats, services, logs" if log_lines else "stats, services"
                allocations = plural(len(shown), "allocation")
                step.sub(f"{requests} ({allocations}){_elapsed_suffix(start, verbose=verbose)}")
    node_names = map_node_names(nodes)
    details = [
        build_job_detail(job=job, allocs=allocs, node_names=node_names, extras=extras)
        for job in selected
    ]
    return details, extras.refused
