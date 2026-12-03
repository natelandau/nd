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
    configure_verbosity,
    list_volumes_or_empty,
    record_step,
)
from nd.commands.status.json_output import build_status_json
from nd.commands.status.render import render_hosts, render_report
from nd.commands.status.render_usage import render_usage, usage_view
from nd.commands.status.report import build_host_report, build_report
from nd.commands.status.usage import build_usage_report, fetch_usage_stats
from nd.constants import USAGE_WATCH_INTERVAL_SECONDS
from nd.nomad import NomadClient, NomadConfig
from nd.nomad.errors import NomadError, StatsPermissionError
from nd.ui.json_output import print_json
from nd.ui.scrolling_live import ScrollingLive
from nd.ui.text import plural, untrusted_markup

if TYPE_CHECKING:
    from nd.commands.status.report import HostPanel, StatusReport
    from nd.commands.status.usage import HostUsage, UsageStats
    from nd.nomad.models.agent import AgentMember
    from nd.nomad.models.allocation import AllocListStub
    from nd.nomad.models.deployment import Deployment
    from nd.nomad.models.evaluation import EvalListStub
    from nd.nomad.models.job import JobListStub
    from nd.nomad.models.node import NodeListStub
    from nd.nomad.models.volume import HostVolumeListStub


app = typer.Typer()


@app.callback(invoke_without_command=True)
def status(
    ctx: typer.Context,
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
            "with --hosts, and usage with --usage.",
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
) -> None:
    """Show an at-a-glance overview of the Nomad cluster."""
    if usage and hosts:
        msg = "--usage and --hosts are separate views; pass one."
        raise typer.BadParameter(msg, param_hint="--usage")
    if watch and not usage:
        msg = "--watch refreshes the usage view; pass --usage with it."
        raise typer.BadParameter(msg, param_hint="--watch")
    if watch and json_output:
        msg = "--watch redraws the terminal and cannot be combined with --json."
        raise typer.BadParameter(msg, param_hint="--watch")
    verbose = configure_verbosity(ctx, verbose, json_output=json_output)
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


def _query_step(verbose: int) -> contextlib.AbstractContextManager[StepLike | None]:
    """Open the ``-v`` progress tree of requests, or nothing in the default view.

    ``-vv`` adds each response's item count and elapsed time.
    """
    return pp.step("Querying Nomad cluster") if verbose else contextlib.nullcontext(None)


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
        elapsed = (
            f" → {(perf_counter() - start) * 1000:.0f}ms" if verbose >= Verbosity.TRACE else ""
        )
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
