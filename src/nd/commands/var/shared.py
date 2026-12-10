"""Options, target discovery, and write helpers that the ``nd var`` commands share."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

import typer
from nclutils import pp

from nd.commands._common import dry_run_option
from nd.commands.var.report import job_for_path
from nd.constants import WILDCARD_NAMESPACE
from nd.nomad import VariableLockedError
from nd.nomad.models.variable import variable_name
from nd.ui.text import strip_terminal_controls
from nd.varfiles import discover_variable_files, load_variable_directories

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nd.nomad import NomadClient
    from nd.nomad.models.variable import Variable, VariableMetadata
    from nd.varfiles import VariableSpec

NamespaceOption = Annotated[
    str | None,
    typer.Option(
        "--namespace",
        help="Namespace of the variables. Defaults to the configured namespace, then 'default'. "
        "Use '*' to read every namespace.",
    ),
]
DryRunOption = Annotated[
    bool,
    dry_run_option("Show the keys that would change without writing the variable."),
]
JsonOption = Annotated[
    bool,
    typer.Option("--json", help="Print a JSON document on stdout instead of the table."),
]


@dataclass(frozen=True)
class VariableTarget:
    """A variable that a spec file, the cluster, or both name."""

    namespace: str
    path: str
    spec: VariableSpec | None
    metadata: VariableMetadata | None

    @property
    def match_text(self) -> str:
        """The text a NAME argument is matched against; see `target_match_text`."""
        return target_match_text(self.path, self.spec)

    @property
    def shown(self) -> str:
        """The terminal-safe ``namespace/path`` for messages."""
        return variable_name(namespace=self.namespace, path=self.path)


def target_match_text(path: str, spec: VariableSpec | None) -> str:
    """Return the text a NAME argument is matched against: the path and any spec file name.

    Args:
        path: The variable path.
        spec: The variable's spec file, when it has one.

    Returns:
        str: The path, followed by the spec file name on its own line.
    """
    return f"{path}\n{spec.file.name}" if spec else path


def variable_label(*, path: str, namespace: str, spec: VariableSpec | None) -> str:
    """Label a variable in a prompt with its namespace and, when it has one, its spec file.

    Args:
        path: The variable path.
        namespace: The variable's namespace.
        spec: The variable's spec file, when it has one.

    Returns:
        str: The label.
    """
    label = f"{path}  [{namespace}]"
    return f"{label}  ({spec.file.name})" if spec else label


def target_label(target: VariableTarget) -> str:
    """Label a target in a prompt; see `variable_label`.

    Args:
        target: The variable to label.

    Returns:
        str: The label.
    """
    return variable_label(path=target.path, namespace=target.namespace, spec=target.spec)


async def load_specs(namespace: str | None) -> list[VariableSpec]:
    """Discover the variable spec files in the configured directories, in one namespace or all.

    Args:
        namespace: Keep only spec files in this namespace; None or ``*`` keeps every one.

    Returns:
        list[VariableSpec]: The spec files, sorted by namespace and path.
    """
    specs = await asyncio.to_thread(discover_variable_files, load_variable_directories())
    if namespace in (None, WILDCARD_NAMESPACE):
        return specs
    return [spec for spec in specs if spec.namespace == namespace]


def find_spec(specs: list[VariableSpec], *, namespace: str, path: str) -> VariableSpec | None:
    """Return the spec file for the variable at `namespace` and `path`, if there is one.

    Args:
        specs: The spec files to search.
        namespace: The variable's namespace.
        path: The variable path.

    Returns:
        VariableSpec | None: The spec file, or None when no file defines the variable.
    """
    return next((spec for spec in specs if (spec.namespace, spec.path) == (namespace, path)), None)


async def collect_targets(client: NomadClient, namespace: str) -> list[VariableTarget]:
    """Join spec files and cluster variables by ``(namespace, path)``.

    Args:
        client: The Nomad client.
        namespace: The namespace to list. A concrete namespace keeps only spec files in it;
            ``*`` keeps every spec file.

    Returns:
        list[VariableTarget]: One target per variable, sorted by namespace and path.
    """
    specs, listed = await asyncio.gather(
        load_specs(namespace), client.variables.list(namespace=namespace)
    )
    specs_by_id = {(spec.namespace, spec.path): spec for spec in specs}
    cluster = {(meta.namespace, meta.path): meta for meta in listed}
    return [
        VariableTarget(
            namespace=identity[0],
            path=identity[1],
            spec=specs_by_id.get(identity),
            metadata=cluster.get(identity),
        )
        for identity in sorted(specs_by_id.keys() | cluster.keys())
    ]


def note_reading_job(path: str) -> None:
    """Tell the user which job reads this variable, since its templates re-render after a change.

    Args:
        path: The variable path that changed.
    """
    if (job := job_for_path(path)) is not None:
        pp.info(
            f"Job '{strip_terminal_controls(job)}' reads this variable; "
            "its templates re-render per their change_mode"
        )


def reject_locked(current: VariableMetadata | None) -> None:
    """Fail when the variable is held by a lock, which nd never writes through or deletes.

    Args:
        current: The variable as read or listed, or None when it does not exist.

    Raises:
        VariableLockedError: If `current` has a lock.
    """
    if current is not None and current.lock is not None:
        msg = f"Variable {current.shown} is held by a lock; nd cannot change it"
        raise VariableLockedError(msg)


async def write_with_cas(
    client: NomadClient,
    *,
    namespace: str,
    path: str,
    current: Variable | None,
    desired: Mapping[str, str],
) -> Variable:
    """Write a variable only if it is unchanged since `current` was read.

    Args:
        client: The Nomad client.
        namespace: The variable's namespace.
        path: The variable path.
        current: The variable as read, or None when it did not exist.
        desired: The complete items to store.

    Returns:
        Variable: The variable as stored.
    """
    return await client.variables.write(
        path, desired, namespace=namespace, cas=current.modify_index if current else 0
    )
