"""The ``nd update`` command: recreate a running job from its local job file."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Annotated

import typer
from nclutils import pp

from nd.binary import NomadBinary, NomadBinaryError
from nd.commands._common import (
    ForceOption,
    VerboseOption,
    command_app,
    configure_verbosity,
    dry_run_option,
)
from nd.commands._deploy_failure import render_deploy_failure
from nd.commands._interrupt import GracefulInterrupt, InterruptRequestedError
from nd.commands._lifecycle import (
    DeployOutcome,
    compiled_job_id,
    deploy_outcome,
    is_service_job,
    stop_and_wait,
    task_lifecycle,
    watch_deploy,
)
from nd.commands._orchestration import Severity, confirm_jobs, run_outcome_rows
from nd.constants import INTERRUPTED_EXIT_CODE
from nd.jobfiles import discover_job_files, load_job_directories, match_jobs_to_files
from nd.nodes import node_names_by_id
from nd.nomad import NomadClient, NomadConfig
from nd.nomad.errors import NomadError
from nd.targets import job_file_label, select_targets
from nd.ui.links import WebUi
from nd.ui.live_panel import LiveChild
from nd.ui.prompts import FORCE_REMEDY, NAME_JOB_REMEDY
from nd.ui.scrolling_live import DEFAULT_INTERRUPT_HINT
from nd.ui.styles import muted
from nd.ui.text import plural, strip_terminal_controls

if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

    from nd.jobfiles import JobCandidate, JobFile
    from nd.nomad.models.job import JobListStub
    from nd.ui.live_panel import PanelUpdate

# The row label for a job whose recreate finished cleanly.
_DONE_LABEL = "updated"

# What the first Ctrl-C started, and what the next one does.
_INTERRUPTED_HINT = "Starting stopped jobs again · Ctrl-C to quit now"


class JobIdMismatchError(Exception):
    """Report that a file matched a running job by name but deploys another job ID."""


@dataclass(frozen=True)
class UpdateTarget:
    """A local file paired with the running jobs it may declare.

    Carries both halves the recreate needs: the ``file`` to compile and register,
    and the running ``jobs`` to stop and drain one of. Several jobs can share the file's
    name, so the ID the file compiles to picks the one to recreate.
    """

    name: str
    file: JobFile
    jobs: tuple[JobListStub, ...]

    def running_job(self, body: bytes) -> JobListStub:
        """Pick the running job that the compiled file replaces.

        Args:
            body: The compiled ``{"Job": {...}}`` JSON of this target's file.

        Returns:
            JobListStub: The job to stop.

        Raises:
            JobIdMismatchError: If the file deploys an ID that none of the jobs has.
        """
        job_id = compiled_job_id(body) or self.name
        job = next((job for job in self.jobs if job.id == job_id), None)
        if job is None:
            running_ids = " or ".join(job.id for job in self.jobs)
            msg = f"file deploys job ID {job_id}, expected running job ID {running_ids}"
            raise JobIdMismatchError(msg)
        return job


def build_update_targets(files: list[JobFile], jobs: list[JobListStub]) -> list[UpdateTarget]:
    """Pair each declared job that is currently running with its local file.

    A job running in the cluster with no local file cannot be updated (there is no
    spec to re-register), and a local job that is not running is a ``run``, not an
    update, so both are omitted.

    Args:
        files: Discovered local job files and the name each declares.
        jobs: Every job in the cluster, whatever its status.

    Returns:
        One target per file whose job is also running.
    """
    running: dict[JobCandidate, list[JobListStub]] = {}
    for match in match_jobs_to_files(jobs=jobs, files=files):
        if match.job.is_running:
            running.setdefault(match.candidate, []).append(match.job)
    return [
        UpdateTarget(name=candidate.name, file=candidate.file, jobs=tuple(matched_jobs))
        for candidate, matched_jobs in running.items()
    ]


def _with_stopped_marker(update: PanelUpdate, *, drained: int) -> PanelUpdate:
    """Wrap ``update`` so every deploy-phase refresh keeps a stopped-version marker.

    The recreate reuses one row for both halves of the job's life: the deploy rows
    that arrive during the watch replace the drain rows the user just saw. Prepending
    a persistent summary line keeps the "previous version is down" beat on screen
    instead of letting it vanish. With ``drained`` of zero (nothing was running) there
    is nothing to report, so the original callback is returned unwrapped.
    """
    if drained <= 0:
        return update

    marker = LiveChild(
        cells=[muted(f"stopped previous version · {plural(count=drained, noun='alloc')} drained")]
    )

    def wrapped(phase: str, children: Sequence[LiveChild] = ()) -> None:
        update(phase, [marker, *children])

    return wrapped


async def _update_one(  # noqa: PLR0913
    client: NomadClient,
    target: UpdateTarget,
    update: PanelUpdate,
    *,
    node_names: dict[str, str],
    nomad: NomadBinary,
    purge: bool,
    interrupt: GracefulInterrupt,
    unregistered: set[str],
) -> DeployOutcome:
    """Recreate one running job: compile, stop, re-register, and watch the rollout.

    The new spec is compiled (and thereby parsed) before the running job is stopped,
    so a bad file never tears down a healthy job. A drain that does not reach a
    terminal state aborts the recreate without re-registering; a re-register that
    fails after a clean stop is reported as the job being left down. Never raises:
    Nomad/binary failures become a terminal outcome so a sibling job is unaffected.

    After one Ctrl-C, a job that is not stopped yet keeps running, and a stopped job is
    still registered again. Only the rollout watch is skipped.

    Args:
        client: Authenticated Nomad client.
        target: The running job paired with its local file.
        update: Callback to update the live panel phase text and detail rows.
        node_names: Map of node ID to node name for the per-allocation detail rows.
        nomad: Configured ``nomad`` binary handle for the compile step.
        purge: Whether to garbage-collect the job after it drains.
        interrupt: The command's Ctrl-C state.
        unregistered: Names of the jobs that were told to stop and are not registered
            again. This job's name is in it for exactly that time.

    Returns:
        DeployOutcome: The terminal outcome for this target.
    """
    failed = partial(deploy_outcome, target.name, Severity.FAIL, done_label=_DONE_LABEL)
    try:
        update("compiling")
        body = await interrupt.run_until_requested(nomad.compile_job(target.file.path))
        lifecycle = task_lifecycle(body)
        is_service = is_service_job(body)
        # The target can match by name alone, and stopping another job cannot be undone
        job = target.running_job(body)
        # Ctrl-C can arrive after the compile finished, and the job is still up here
        if interrupt.requested:
            raise InterruptRequestedError  # noqa: TRY301
    except (NomadBinaryError, NomadError) as exc:
        return failed(detail=f"compile failed: {exc}")
    except JobIdMismatchError as exc:
        return failed(detail=str(exc))
    except InterruptRequestedError:
        return DeployOutcome(
            name=target.name,
            severity=Severity.WARN,
            label="not updated",
            detail="not updated, still running",
        )

    unregistered.add(target.name)
    # Stop and watch the drain (and optional purge) before touching the new version.
    stopped = await stop_and_wait(client, job, update=update, purge=purge, node_names=node_names)
    if not stopped.workload_stopped:
        # The job is still draining or the stop errored; leaving it untouched is safer
        # than re-registering on top of a job that has not come down.
        reason = "timeout" if stopped.severity is Severity.WARN else "failed"
        return DeployOutcome(
            name=target.name,
            severity=stopped.severity,
            label=stopped.label,
            detail=f"not re-deployed (stop {reason}): {stopped.detail}",
        )

    # Keep a durable marker for the just-completed drain so the deploy rows that
    # replace the drain rows do not erase the "previous version is down" beat.
    deploy_update = _with_stopped_marker(update, drained=stopped.drained)

    try:
        deploy_update("registering")
        resp = await client.jobs.register(body)
    except NomadError as exc:
        # The old version is already gone here, so call out that the job is down.
        return failed(detail=f"stopped but re-deploy failed: {exc}")
    unregistered.discard(target.name)

    outcome = await _watch_redeploy(
        interrupt=interrupt,
        name=target.name,
        watch=watch_deploy(
            client,
            job.id,
            node_names=node_names,
            lifecycle=lifecycle,
            update=deploy_update,
            done_label=_DONE_LABEL,
            is_service=is_service,
            since_index=resp.job_modify_index,
        ),
    )
    return replace(outcome, name=target.name, warnings=resp.warnings)


async def _watch_redeploy(
    *, interrupt: GracefulInterrupt, name: str, watch: Coroutine[object, object, DeployOutcome]
) -> DeployOutcome:
    """Follow a registered job's rollout, turning a Ctrl-C or an API error into its outcome."""
    try:
        return await interrupt.run_until_requested(watch)
    except InterruptRequestedError:
        return DeployOutcome(
            name=name,
            severity=Severity.WARN,
            label="registered",
            detail="registered again, rollout not watched",
        )
    except NomadError as exc:
        # watch_deploy polls the cluster, so a transient error here would otherwise
        # escape and crash the concurrent panel, killing every sibling job's watch.
        # The job is already registered, so report the watch failure rather than raise.
        return deploy_outcome(
            name,
            Severity.FAIL,
            done_label=_DONE_LABEL,
            detail=f"re-registered but watch failed: {exc}",
        )


app = command_app()


@app.callback(invoke_without_command=True)
def update(
    ctx: typer.Context,
    job: Annotated[
        str | None,
        typer.Argument(
            help="Running job to update; matches any running job whose name contains "
            "this and has a local file. Omit to pick from a list."
        ),
    ] = None,
    no_purge: Annotated[  # noqa: FBT002
        bool,
        typer.Option(
            "--no-purge",
            help="Stop without garbage-collecting the job (keeps its version history).",
        ),
    ] = False,
    force: ForceOption = False,  # noqa: FBT002
    dry_run: Annotated[  # noqa: FBT002
        bool, dry_run_option("Resolve and validate without recreating.")
    ] = False,
    verbose: VerboseOption = 0,
) -> None:
    """Recreate one or more running jobs from their local job files.

    Each selected job is compiled and validated, then stopped, drained, purged (unless
    --no-purge), re-registered, and watched to a terminal deploy state. Use this to
    roll out a changed job file or to force a fresh version (e.g. re-pull a docker
    image); whether an image is actually re-pulled depends on the job's docker driver
    config (force_pull), not on nd.
    """
    configure_verbosity(ctx, verbose)
    exit_code = asyncio.run(_run(job_arg=job, no_purge=no_purge, force=force, dry_run=dry_run))
    if exit_code != 0:
        raise typer.Exit(exit_code)


async def _run(*, job_arg: str | None, no_purge: bool, force: bool, dry_run: bool) -> int:
    """Resolve running targets with local files, confirm, then recreate them.

    Returns the exit code: 0 on clean success, 1 on any failure. The new spec for
    every target is validated up front, before any job is stopped.
    """
    files = discover_job_files(load_job_directories())
    config = NomadConfig.resolve()
    async with NomadClient(config) as client:
        targets_all = build_update_targets(files=files, jobs=await client.jobs.list())
        if not targets_all:
            pp.info("No running jobs have a local job file to update.")
            return 0

        targets = await select_targets(
            targets_all,
            job_arg,
            name_of=lambda t: t.name,
            label_of=lambda t: job_file_label(name=t.name, path=t.file.path),
            prompt="Select jobs to update",
            miss_noun="running job with a local file",
            remedy=NAME_JOB_REMEDY,
        )

        purge = not no_purge
        if not force and not await _confirm(targets, purge=purge):
            pp.info("Aborted")
            return 0

        try:
            nomad = NomadBinary.create(config)
            await nomad.validate_all(t.file.path for t in targets)
        except NomadBinaryError as exc:
            pp.error(str(exc))
            return 1

        if dry_run:
            return await _report_dry_run(targets=targets, nomad=nomad)

        return await _recreate(client, targets, nomad=nomad, purge=purge, ui=WebUi(config.ui_base))


async def _report_dry_run(*, targets: list[UpdateTarget], nomad: NomadBinary) -> int:
    """Print what a real update would do for each target, including the ones it would refuse.

    Returns the exit code: 0 when every target would be recreated, otherwise 1.
    """

    async def refusal(target: UpdateTarget) -> str | None:
        try:
            target.running_job(await nomad.compile_job(target.file.path))
        except (NomadBinaryError, NomadError) as exc:
            return f"compile failed: {exc}"
        except JobIdMismatchError as exc:
            return str(exc)
        return None

    refusals = await asyncio.gather(*(refusal(target) for target in targets))
    for target, reason in zip(targets, refusals, strict=True):
        if reason is None:
            pp.dryrun(f"would recreate {target.name} ({target.file.path})")
        else:
            pp.error(
                f"would not recreate {target.name} ({target.file.path})",
                details=[strip_terminal_controls(reason)],
            )
    return 1 if any(reason is not None for reason in refusals) else 0


async def _recreate(
    client: NomadClient,
    targets: list[UpdateTarget],
    *,
    nomad: NomadBinary,
    purge: bool,
    ui: WebUi,
) -> int:
    """Recreate the targets under one live panel, so that Ctrl-C leaves no job down unreported.

    Returns the exit code: 0 on clean success, 1 on any failure, 130 after Ctrl-C.
    """
    node_names = await node_names_by_id(client)
    unregistered: set[str] = set()

    def warn_without_live_view() -> None:
        # The live view shows the hint, but it draws nothing on a pipe or a dumb terminal
        if not pp.console().is_interactive:
            pp.warning(_INTERRUPTED_HINT)

    interrupt = GracefulInterrupt(on_request=warn_without_live_view)

    def interrupt_hint() -> str:
        return _INTERRUPTED_HINT if interrupt.requested else DEFAULT_INTERRUPT_HINT

    try:
        with interrupt.handle():
            exit_code = await run_outcome_rows(
                targets,
                partial(
                    _update_one,
                    client,
                    node_names=node_names,
                    nomad=nomad,
                    purge=purge,
                    interrupt=interrupt,
                    unregistered=unregistered,
                ),
                label_of=lambda t: t.name,
                initial_phase="compiling",
                running_title=f"Updating {len(targets)} job(s)",
                done_verb="Updated",
                fail_verb="update",
                explain_failure=partial(render_deploy_failure, ui=ui),
                interrupt_hint=interrupt_hint,
            )
    except (asyncio.CancelledError, KeyboardInterrupt):
        if not interrupt.forced:
            raise
        # Outside `handle`, where one more Ctrl-C cannot cut the report short
        _report_forced_quit(unregistered)
        return INTERRUPTED_EXIT_CODE
    return INTERRUPTED_EXIT_CODE if interrupt.requested else exit_code


def _report_forced_quit(unregistered: set[str]) -> None:
    """Name the jobs that a forced quit can leave down, and how to start them."""
    if not unregistered:
        pp.warning("Quit before the update finished")
        return
    pp.error(
        "Quit before these jobs were started again. Once each has stopped, run:",
        details=[f"nd run {strip_terminal_controls(name)}" for name in sorted(unregistered)],
    )


async def _confirm(targets: list[UpdateTarget], *, purge: bool) -> bool:
    """Ask the user to confirm recreating the resolved jobs."""
    verb = "Stop, PURGE and re-deploy" if purge else "Stop and re-deploy"
    return await confirm_jobs([t.name for t in targets], verb=verb, remedy=FORCE_REMEDY)
