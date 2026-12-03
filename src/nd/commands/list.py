"""The ``nd list`` command: list known job files against live cluster state."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

import msgspec
import typer
from nclutils import pp

from nd.commands._common import (
    VerboseOption,
    command_app,
    configure_verbosity,
)
from nd.jobfiles import discover_job_files, load_job_directories, match_jobs_to_files
from nd.nomad import NomadClient, NomadConfig
from nd.ui.json_output import print_json
from nd.ui.links import WebUi
from nd.ui.panels import status_table, titled_panel
from nd.ui.styles import status_cell
from nd.ui.text import untrusted_markup

if TYPE_CHECKING:
    from nd.jobfiles import JobFile
    from nd.nomad.models.job import JobListStub

# Cluster-status label for a job file whose name is not present in Nomad at all.
NOT_DEPLOYED = "not deployed"


@dataclass(frozen=True)
class ListRow:
    """One rendered row: a job file's name, path, and cluster status."""

    # None when the file's job name is an unresolved interpolation.
    job_name: str | None
    path: str
    cluster_status: str
    # Nomad job ID for the web UI link, or None when the job is not deployed.
    link_id: str | None
    # The deployed job's namespace, or None when the job is not deployed.
    namespace: str | None


class ListJsonRow(msgspec.Struct, frozen=True, kw_only=True):
    """One job file row in ``nd list --json`` output."""

    job: str | None
    status: str
    file: str


def list_json_rows(rows: list[ListRow]) -> list[ListJsonRow]:
    """Convert table rows into the documented JSON shape for scripts and agents.

    Args:
        rows: Rows from `build_rows`.

    Returns:
        list[ListJsonRow]: One JSON row per table row, in the same order.
    """
    return [ListJsonRow(job=r.job_name, status=r.cluster_status, file=r.path) for r in rows]


def build_rows(
    files: list[JobFile], jobs: list[JobListStub], *, hide_running: bool = False
) -> list[ListRow]:
    """Join discovered job files to cluster jobs, classifying each.

    A file with no resolved job name still appears (with no name, shown as ``?``) so unresolved
    interpolated names are visible rather than silently dropped. A deployed job
    carries its Nomad ID so its name can be linked to the web UI.

    Args:
        files: Discovered job files to classify.
        jobs: Live cluster jobs to join against.
        hide_running: When True, omit jobs whose cluster status is ``running`` so
            only dead and not-deployed files remain.

    Returns:
        Sorted list of rows, one per file.
    """
    jobs_by_file = {
        match.candidate.file: match.job for match in match_jobs_to_files(jobs=jobs, files=files)
    }
    rows: list[ListRow] = []
    for jf in files:
        job = jobs_by_file.get(jf)
        if hide_running and job is not None and job.is_running:
            continue
        rows.append(
            ListRow(
                job_name=jf.job_name,
                path=str(jf.path),
                cluster_status=job.status if job else NOT_DEPLOYED,
                link_id=job.id if job else None,
                namespace=job.namespace if job else None,
            )
        )
    return sorted(rows, key=lambda r: r.job_name or "")


def _render(rows: list[ListRow], ui_base: str) -> None:
    """Print the job-file table inside a titled panel, linking deployed jobs to the web UI."""
    if not rows:
        pp.info("No job files found; set [jobs] directories in your nd config.")
        return
    web = WebUi(ui_base)
    table = status_table("JOB", "STATUS", "FILE")
    for row in rows:
        label = row.job_name or "?"
        name = (
            web.job(job_id=row.link_id, label=label, namespace=row.namespace)
            if row.link_id
            else untrusted_markup(label)
        )
        # "not deployed" is not a Nomad status, so style it muted rather than via status_cell.
        cell = (
            status_cell(row.cluster_status)
            if row.cluster_status != NOT_DEPLOYED
            else f"[dim]• {NOT_DEPLOYED}[/]"
        )
        table.add_row(name, cell, untrusted_markup(row.path))
    pp.console().print(titled_panel(table, "Job files"))


app = command_app()


@app.callback(invoke_without_command=True)
def list_(
    ctx: typer.Context,
    hide_running: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--hide-running",
            "-R",
            help="Hide jobs that are currently running, leaving only dead and not-deployed files.",
        ),
    ] = False,
    verbose: VerboseOption = 0,
    json_output: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--json",
            help="Print a JSON array of {job, status, file} on stdout instead of the table. "
            'Status is the Nomad job status, or "not deployed".',
        ),
    ] = False,
) -> None:
    """List known job files and whether each is running, dead, or not deployed."""
    configure_verbosity(ctx, verbose, json_output=json_output)
    rows, ui_base = asyncio.run(_collect(hide_running=hide_running))
    if json_output:
        print_json(list_json_rows(rows))
    else:
        _render(rows, ui_base)


async def _collect(*, hide_running: bool = False) -> tuple[list[ListRow], str]:
    """Discover job files and join them to cluster jobs.

    Returns:
        tuple[list[ListRow], str]: The joined rows and the web UI base URL for links.
    """
    directories = load_job_directories()
    files = discover_job_files(directories)
    pp.debug(f"Discovered {len(files)} job file(s) in {len(directories)} dir(s)")
    config = NomadConfig.resolve()
    async with NomadClient(config) as client:
        jobs = await client.jobs.list()
    return build_rows(files, jobs, hide_running=hide_running), config.ui_base
