"""Typer wiring and async orchestration for ``nd var``."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import msgspec
import typer
from nclutils import pp

from nd.commands._common import VerboseOption, configure_verbosity
from nd.commands.var.render import render_changes, render_list, render_variable
from nd.commands.var.report import (
    build_list_rows,
    diff_items,
    parse_assignments,
    require_write_namespace,
    resolve_namespace,
)
from nd.commands.var.shared import (
    DryRunOption,
    JsonOption,
    NamespaceOption,
    VariableTarget,
    collect_targets,
    find_spec,
    load_specs,
    note_reading_job,
    reject_locked,
    target_label,
    write_with_cas,
)
from nd.constants import VARIABLE_PATH_PATTERN
from nd.nomad import NomadAuthError, NomadClient, NomadConfig
from nd.targets import resolve_targets, select_target
from nd.ui.json_output import print_json
from nd.ui.links import WebUi
from nd.ui.prompts import prompt_secret
from nd.ui.text import strip_terminal_controls

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nd.commands.var.report import Assignment
    from nd.nomad.models.variable import Variable
    from nd.varfiles import VariableSpec


class VariableDocument(msgspec.Struct, frozen=True, kw_only=True):
    """The ``get --json`` document: one variable with its items."""

    path: str
    namespace: str
    items: dict[str, str]


async def _read_items(client: NomadClient, target: VariableTarget) -> dict[str, str] | None:
    """Read one variable's items in its own namespace, or None when they cannot be read.

    A 403 or a variable deleted since it was listed both mean the items are unknown.
    """
    try:
        variable = await client.variables.read(target.path, namespace=target.namespace)
    except NomadAuthError:
        return None
    return variable.items if variable else None


def list_(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(
            help="Variable to show; matches any path or spec file name containing this."
        ),
    ] = None,
    namespace: NamespaceOption = None,
    json_output: JsonOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """List variables and how each compares with its spec file.

    Shows every variable in the cluster and every spec file in your nd config, with
    the state of each: in sync, differs, not pushed, no file, or unknown when the cluster
    refuses to show the items. Key names appear, never values. This view is read-only and
    never prompts.
    """
    configure_verbosity(ctx, verbose, json_output=json_output)
    asyncio.run(_run_list(name_arg=name, namespace_flag=namespace, json_output=json_output))


async def _run_list(*, name_arg: str | None, namespace_flag: str | None, json_output: bool) -> None:
    """Collect targets, read every cluster variable concurrently, and render the rows."""
    config = NomadConfig.resolve()
    namespace = resolve_namespace(namespace_flag, config)
    async with NomadClient(config) as client:
        targets = await collect_targets(client, namespace)
        targets = resolve_targets(
            targets, name_arg, name_of=lambda target: target.match_text
        ).candidates
        in_cluster = [target for target in targets if target.metadata is not None]
        read = await asyncio.gather(*(_read_items(client, target) for target in in_cluster))
    rows = build_list_rows(
        targets,
        items={
            (target.namespace, target.path): items
            for target, items in zip(in_cluster, read, strict=True)
        },
    )
    if json_output:
        print_json(rows)
    else:
        render_list(rows, ui=WebUi(config.ui_base))


def get(
    ctx: typer.Context,
    name: Annotated[
        str,
        typer.Argument(
            help="Variable to read; matches any path or spec file name containing this."
        ),
    ],
    key: Annotated[
        str | None,
        typer.Argument(help="Item to print. Without it, every item is shown."),
    ] = None,
    namespace: NamespaceOption = None,
    json_output: JsonOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """Read a variable from the cluster, values included.

    With KEY, writes that item's value to stdout with no trailing newline, so a script
    can capture it. Without KEY, shows every item, or prints a JSON document with --json.
    """
    if key is not None and json_output:
        msg = "KEY cannot be combined with --json; KEY prints the bare value"
        raise typer.BadParameter(msg)
    configure_verbosity(ctx, verbose, json_output=json_output)
    asyncio.run(_run_get(name_arg=name, key=key, namespace_flag=namespace, json_output=json_output))


async def _select_variable(
    client: NomadClient, name_arg: str, namespace: str
) -> tuple[VariableTarget, Variable]:
    """Select one variable that matches `name_arg` and read it from the cluster.

    Raises:
        typer.Exit: With code 0 when the user cancels, or code 1 when nothing matches or the
            selected variable is not in the cluster.

    Returns:
        tuple[VariableTarget, Variable]: The selected target, with its spec file when it has
            one, and the variable with its items.
    """
    target = await select_target(
        await collect_targets(client, namespace),
        name_arg,
        name_of=lambda target: target.match_text,
        label_of=target_label,
        prompt="Select a variable",
        miss_noun="variable",
    )
    variable = (
        await client.variables.read(target.path, namespace=target.namespace)
        if target.metadata
        else None
    )
    if variable is None:
        pp.error(f"Variable {target.shown} is not in the cluster")
        raise typer.Exit(1)
    return target, variable


async def _run_get(
    *, name_arg: str, key: str | None, namespace_flag: str | None, json_output: bool
) -> None:
    """Select a variable, then print one value, the whole document, or the table."""
    config = NomadConfig.resolve()
    namespace = resolve_namespace(namespace_flag, config)
    async with NomadClient(config) as client:
        _, variable = await _select_variable(client, name_arg, namespace)
    if key is not None:
        if key not in variable.items:
            pp.error(f"Key '{strip_terminal_controls(key)}' is not in variable {variable.shown}")
            raise typer.Exit(1)
        # Writing the value is this command's purpose, so it bypasses `pp`.
        sys.stdout.write(variable.items[key])
        sys.stdout.flush()
    elif json_output:
        print_json(
            VariableDocument(path=variable.path, namespace=variable.namespace, items=variable.items)
        )
    else:
        render_variable(variable)


def _validate_path(path: str) -> None:
    """Reject a variable path Nomad would refuse, before any request is made.

    Raises:
        typer.BadParameter: If `path` is not 1 to 128 letters, digits, or `-_~/`.
    """
    if not VARIABLE_PATH_PATTERN.fullmatch(path):
        msg = (
            f"Path '{strip_terminal_controls(path)}' is not valid; "
            "use 1 to 128 letters, digits, or the characters - _ ~ /"
        )
        raise typer.BadParameter(msg)


async def _resolve_values(assignments: list[Assignment]) -> dict[str, str]:
    """Turn each assignment into its value: a literal, a file, stdin, or a hidden prompt.

    Values are kept exactly as read, so a trailing newline in a file or on stdin is stored.

    Raises:
        typer.BadParameter: If a ``@FILE`` or stdin cannot be read as UTF-8 text.
        PromptUnavailableError: If a bare KEY needs a prompt and the session is not a terminal.

    Returns:
        dict[str, str]: The value for each key.
    """
    values: dict[str, str] = {}
    for assignment in assignments:
        match assignment.source:
            case "literal":
                values[assignment.key] = assignment.argument or ""
            case "file":
                file = Path(assignment.argument or "")
                try:
                    # Bytes, because text mode would turn CRLF line endings into LF
                    values[assignment.key] = (await asyncio.to_thread(file.read_bytes)).decode(
                        "utf-8"
                    )
                except (OSError, UnicodeDecodeError) as exc:
                    msg = f"Cannot read '{file}' for key '{assignment.key}' as UTF-8 text: {exc}"
                    raise typer.BadParameter(msg) from exc
            case "stdin":
                try:
                    values[assignment.key] = (
                        await asyncio.to_thread(sys.stdin.buffer.read)
                    ).decode("utf-8")
                except UnicodeDecodeError as exc:
                    msg = f"Cannot read stdin for key '{assignment.key}' as UTF-8 text: {exc}"
                    raise typer.BadParameter(msg) from exc
            case "prompt":
                values[assignment.key] = await prompt_secret(
                    f"Value for {assignment.key}",
                    remedy=f"pass {assignment.key}=VALUE, {assignment.key}=@FILE, or {assignment.key}=-",
                )
    return values


def _warn_if_spec_file_differs(spec: VariableSpec | None, desired: Mapping[str, str]) -> None:
    """Warn when the variable's spec file holds other items, since a push would restore them."""
    if spec is not None and dict(desired) != spec.items:
        pp.warning(
            f"The spec file {spec.file.name} holds different items; "
            "the next push of it restores them"
        )


async def _apply_items(
    client: NomadClient,
    *,
    namespace: str,
    path: str,
    current: Variable | None,
    desired: Mapping[str, str],
    spec: VariableSpec | None,
    dry_run: bool,
) -> None:
    """Show the key changes, then write them unless this is a dry run or nothing changes.

    `spec` is the variable's spec file, if any, so the user learns when the change makes the
    cluster differ from it.
    """
    reject_locked(current)
    changes = diff_items(current.items if current else {}, desired)
    if not changes:
        pp.info(f"Nothing to change in {strip_terminal_controls(path)}")
        return
    render_changes(path, changes, namespace=namespace, dry_run=dry_run)
    _warn_if_spec_file_differs(spec, desired)
    if dry_run:
        return
    await write_with_cas(client, namespace=namespace, path=path, current=current, desired=desired)
    note_reading_job(path)


def set_(
    ctx: typer.Context,
    path: Annotated[str, typer.Argument(help="Variable path, such as nomad/jobs/web.")],
    assignments: Annotated[
        list[str],
        typer.Argument(
            metavar="KEY[=VALUE]...",
            help="Keys to set. KEY=VALUE sets a literal, KEY=@FILE reads a file, KEY=- reads "
            "stdin, and a bare KEY prompts without echo.",
        ),
    ],
    namespace: NamespaceOption = None,
    dry_run: DryRunOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """Set keys in a variable, creating it when it does not exist.

    Other keys in the variable are kept. KEY=@FILE and KEY=- store the text exactly as
    read, so a trailing newline is kept, as `nomad var put` does. Only key names are
    shown, never values. The write fails if the variable changed since nd read it.
    """
    configure_verbosity(ctx, verbose)
    asyncio.run(
        _run_set(
            path=path,
            assignment_arguments=assignments,
            namespace_flag=namespace,
            dry_run=dry_run,
        )
    )


async def _run_set(
    *, path: str, assignment_arguments: list[str], namespace_flag: str | None, dry_run: bool
) -> None:
    """Validate the input, merge the new values into the current variable, and write."""
    config = NomadConfig.resolve()
    namespace = require_write_namespace(resolve_namespace(namespace_flag, config))
    _validate_path(path)
    values = await _resolve_values(parse_assignments(assignment_arguments))
    async with NomadClient(config) as client:
        current = await client.variables.read(path, namespace=namespace)
        specs = await load_specs(namespace)
        desired = {**(current.items if current else {}), **values}
        await _apply_items(
            client,
            namespace=namespace,
            path=path,
            current=current,
            desired=desired,
            spec=find_spec(specs, namespace=namespace, path=path),
            dry_run=dry_run,
        )


def unset(
    ctx: typer.Context,
    name: Annotated[
        str,
        typer.Argument(
            help="Variable to change; matches any path or spec file name containing this."
        ),
    ],
    keys: Annotated[list[str], typer.Argument(metavar="KEY...", help="Keys to remove.")],
    namespace: NamespaceOption = None,
    dry_run: DryRunOption = False,  # noqa: FBT002
    verbose: VerboseOption = 0,
) -> None:
    """Remove keys from a variable in the cluster.

    Fails without writing if a key is absent. Nomad rejects a variable with no items, so
    removing every key fails; use `nd var delete` instead.
    """
    configure_verbosity(ctx, verbose)
    asyncio.run(_run_unset(name_arg=name, keys=keys, namespace_flag=namespace, dry_run=dry_run))


async def _run_unset(
    *, name_arg: str, keys: list[str], namespace_flag: str | None, dry_run: bool
) -> None:
    """Select a variable, check every key exists, and write it without them."""
    config = NomadConfig.resolve()
    namespace = require_write_namespace(resolve_namespace(namespace_flag, config))
    async with NomadClient(config) as client:
        target, current = await _select_variable(client, name_arg, namespace)
        missing = [key for key in keys if key not in current.items]
        if missing:
            shown = ", ".join(f"'{strip_terminal_controls(key)}'" for key in missing)
            pp.error(f"Key {shown} is not in variable {current.shown}")
            raise typer.Exit(1)
        desired = {k: v for k, v in current.items.items() if k not in keys}
        if not desired:
            pp.error(f"Removing every key would leave {current.shown} empty; use nd var delete")
            raise typer.Exit(1)
        await _apply_items(
            client,
            namespace=current.namespace,
            path=current.path,
            current=current,
            desired=desired,
            spec=target.spec,
            dry_run=dry_run,
        )
