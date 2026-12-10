"""The ``nd var push`` and ``nd var delete`` commands, which change the cluster to match a decision."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Annotated

import typer
from nclutils import pp

from nd.commands._common import ForceOption, VerboseOption, configure_verbosity
from nd.commands.var.render import render_changes, render_results
from nd.commands.var.report import (
    KeyChange,
    ResultStatus,
    VariableResult,
    diff_items,
    require_write_namespace,
    resolve_namespace,
)
from nd.commands.var.shared import (
    DryRunOption,
    NamespaceOption,
    VariableTarget,
    collect_targets,
    load_specs,
    note_reading_job,
    reject_locked,
    target_label,
    target_match_text,
    variable_label,
    write_with_cas,
)
from nd.nomad import NomadClient, NomadConfig, NomadError, VariableLockedError
from nd.nomad.models.variable import variable_name
from nd.targets import select_targets
from nd.ui.prompts import FORCE_REMEDY, confirm
from nd.ui.text import strip_terminal_controls

if TYPE_CHECKING:
    from nd.nomad.models.variable import Variable, VariableMetadata
    from nd.varfiles import VariableSpec

AllOption = Annotated[bool, typer.Option("--all", help="Push every spec file without a prompt.")]
_NAME_SPEC_REMEDY = "pass --all, or name a variable"


def delete(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(
            help="Variable to delete; matches any path or spec file name containing this."
        ),
    ] = None,
    namespace: NamespaceOption = None,
    force: ForceOption = False,  # noqa: FBT002
    dry_run: DryRunOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """Delete variables from the cluster.

    Deleting is irreversible, so it confirms first unless --force is given. A spec file
    for a deleted variable stays on disk, and `nd var push` recreates the variable from it.
    """
    configure_verbosity(ctx, verbose)
    exit_code = asyncio.run(
        _run_delete(name_arg=name, namespace_flag=namespace, force=force, dry_run=dry_run)
    )
    if exit_code:
        raise typer.Exit(exit_code)


async def _delete_with_cas(client: NomadClient, metadata: VariableMetadata) -> VariableResult:
    """Delete a variable only if it is unlocked and unchanged since it was listed.

    A Nomad failure, including a lock or a conflict, becomes the variable's failed result, so
    the other deletes still run.
    """
    try:
        reject_locked(metadata)
        await client.variables.delete(
            metadata.path, namespace=metadata.namespace, cas=metadata.modify_index
        )
    except NomadError as exc:
        return VariableResult.failed(metadata, exc)
    return VariableResult.of(metadata, ResultStatus.DELETED)


async def _run_delete(
    *, name_arg: str | None, namespace_flag: str | None, force: bool, dry_run: bool
) -> int:
    """Select variables that exist in the cluster, confirm, and delete each one.

    Returns:
        int: 1 if any delete failed, otherwise 0.
    """
    config = NomadConfig.resolve()
    namespace = require_write_namespace(resolve_namespace(namespace_flag, config))
    async with NomadClient(config) as client:
        existing = [
            target
            for target in await collect_targets(client, namespace)
            if target.metadata is not None
        ]
        if not existing:
            pp.info("No variables in the cluster to delete.")
            return 0
        selected = await select_targets(
            existing,
            name_arg,
            name_of=lambda target: target.match_text,
            label_of=target_label,
            prompt="Select variables to delete",
            miss_noun="variable",
            remedy="name a variable",
        )
        if not dry_run and not force and not await _confirm_delete(selected):
            pp.info("Aborted")
            return 0
        if dry_run:
            results = [VariableResult.of(target, ResultStatus.WOULD_DELETE) for target in selected]
        else:
            results = list(
                await asyncio.gather(
                    *(
                        _delete_with_cas(client, metadata)
                        for target in selected
                        if (metadata := target.metadata) is not None
                    )
                )
            )
    render_results(results, title="Delete")
    for target, result in zip(selected, results, strict=True):
        if result.status is ResultStatus.DELETED:
            note_reading_job(target.path)
        if target.spec is not None and result.status is not ResultStatus.FAILED:
            pp.warning(
                f"Spec file {target.spec.file.name} stays on disk; "
                f"`nd var push` recreates {target.shown} from it"
            )
    return int(any(result.status is ResultStatus.FAILED for result in results))


async def _confirm_delete(selected: list[VariableTarget]) -> bool:
    """Ask the user to confirm deleting the selected variables."""
    paths = ", ".join(target.shown for target in selected)
    return await confirm(
        f"Delete {len(selected)} variable(s) ({paths})? This cannot be undone.",
        remedy=FORCE_REMEDY,
    )


@dataclass(frozen=True)
class _PendingPush:
    """A spec file whose variable differs from the cluster and so needs a write."""

    spec: VariableSpec
    current: Variable | None
    changes: dict[str, KeyChange]

    @cached_property
    def removed_keys(self) -> list[str]:
        """The terminal-safe names of the keys the push removes from the variable."""
        return [
            strip_terminal_controls(key)
            for key, change in self.changes.items()
            if change is KeyChange.REMOVED
        ]


def push(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="Spec file to push; matches any path or file name containing this."),
    ] = None,
    all_: AllOption = False,  # noqa: FBT002
    namespace: Annotated[
        str | None,
        typer.Option(
            "--namespace",
            help="Only push spec files in this namespace. Each file writes to its own "
            "namespace. '*' or no value means every spec file.",
        ),
    ] = None,
    force: ForceOption = False,  # noqa: FBT002
    dry_run: DryRunOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """Write spec file variables to the cluster.

    A push makes the variable hold exactly the file's items, so keys the file lacks are
    removed. It confirms first when keys would be removed, unless --force is given. A
    spec file without a namespace writes to `default`. Only key names are shown, never
    values. Exits 1 if any variable fails to write.
    """
    configure_verbosity(ctx, verbose)
    if all_ and name is not None:
        msg = "--all cannot be combined with a NAME"
        raise typer.BadParameter(msg)
    exit_code = asyncio.run(
        _run_push(
            name_arg=name, select_all=all_, namespace_filter=namespace, force=force, dry_run=dry_run
        )
    )
    if exit_code:
        raise typer.Exit(exit_code)


async def _select_specs(
    *, name_arg: str | None, select_all: bool, namespace_filter: str | None
) -> list[VariableSpec]:
    """Choose the spec files to push; an empty list means there are none to choose from."""
    specs = await load_specs(namespace_filter)
    if not specs:
        pp.info("No variable spec files found.")
        return []
    if select_all:
        return specs
    return await select_targets(
        specs,
        name_arg,
        name_of=lambda spec: target_match_text(spec.path, spec),
        label_of=lambda spec: variable_label(path=spec.path, namespace=spec.namespace, spec=spec),
        prompt="Select variables to push",
        miss_noun="variable spec file",
        remedy=_NAME_SPEC_REMEDY,
    )


async def _read_current(client: NomadClient, spec: VariableSpec) -> Variable | NomadError | None:
    """Read the spec's variable in the spec's own namespace; return the error when it fails."""
    try:
        return await client.variables.read(spec.path, namespace=spec.namespace)
    except NomadError as exc:
        return exc


def _plan_push(
    specs: list[VariableSpec], reads: list[Variable | NomadError | None]
) -> list[VariableResult | _PendingPush]:
    """Decide each spec in order: a settled result (in sync or failed) or a pending write."""
    plan: list[VariableResult | _PendingPush] = []
    for spec, current in zip(specs, reads, strict=True):
        if isinstance(current, NomadError):
            plan.append(VariableResult.failed(spec, current))
            continue
        try:
            reject_locked(current)
        except VariableLockedError as exc:
            plan.append(VariableResult.failed(spec, exc))
            continue
        changes = diff_items(current.items if current else {}, spec.items)
        if changes:
            plan.append(_PendingPush(spec=spec, current=current, changes=changes))
        else:
            plan.append(VariableResult.of(spec, ResultStatus.IN_SYNC))
    return plan


async def _confirm_removals(pending: list[_PendingPush]) -> bool:
    """Ask the user to confirm a push that removes keys, naming the keys and never values."""
    lines = [
        f"{variable_name(namespace=item.spec.namespace, path=item.spec.path)} ({', '.join(item.removed_keys)})"
        for item in pending
        if item.removed_keys
    ]
    return await confirm(
        f"Push removes keys from {len(lines)} variable(s): {'; '.join(lines)}. Continue?",
        remedy=FORCE_REMEDY,
    )


async def _write_spec(client: NomadClient, item: _PendingPush) -> VariableResult:
    """Write one spec's items exactly; a Nomad failure becomes this spec's failed result."""
    spec = item.spec
    try:
        await write_with_cas(
            client,
            namespace=spec.namespace,
            path=spec.path,
            current=item.current,
            desired=spec.items,
        )
    except NomadError as exc:
        return VariableResult.failed(spec, exc)
    return VariableResult.of(spec, ResultStatus.PUSHED)


async def _settle(
    client: NomadClient, entry: VariableResult | _PendingPush, *, dry_run: bool
) -> VariableResult:
    """Turn one planned entry into its result, writing a pending push unless this is a dry run."""
    if isinstance(entry, VariableResult):
        return entry
    if dry_run:
        return VariableResult.of(entry.spec, ResultStatus.WOULD_PUSH)
    return await _write_spec(client, entry)


async def _run_push(
    *,
    name_arg: str | None,
    select_all: bool,
    namespace_filter: str | None,
    force: bool,
    dry_run: bool,
) -> int:
    """Select spec files, show the key changes, confirm removals, and write concurrently.

    Returns:
        int: 1 if any variable failed, otherwise 0.
    """
    specs = await _select_specs(
        name_arg=name_arg, select_all=select_all, namespace_filter=namespace_filter
    )
    if not specs:
        return 0
    config = NomadConfig.resolve()
    async with NomadClient(config) as client:
        reads = await asyncio.gather(*(_read_current(client, spec) for spec in specs))
        plan = _plan_push(specs, list(reads))
        pending = [entry for entry in plan if isinstance(entry, _PendingPush)]
        for item in pending:
            render_changes(
                item.spec.path, item.changes, namespace=item.spec.namespace, dry_run=dry_run
            )
        if (
            not dry_run
            and not force
            and any(item.removed_keys for item in pending)
            and not await _confirm_removals(pending)
        ):
            pp.info("Aborted")
            return 0
        results = list(
            await asyncio.gather(*(_settle(client, entry, dry_run=dry_run) for entry in plan))
        )
    for result in results:
        if result.status is ResultStatus.PUSHED:
            note_reading_job(result.path)
    render_results(results, title="Push")
    return int(any(result.status is ResultStatus.FAILED for result in results))
