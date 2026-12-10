"""Pure logic for comparing variable spec files with the cluster and parsing command input."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003  msgspec resolves field types at runtime
from typing import TYPE_CHECKING, Literal, Protocol

import msgspec
import typer

from nd.constants import DEFAULT_NAMESPACE, WILDCARD_NAMESPACE
from nd.ui.duration import datetime_from_nanoseconds

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nd.commands.var.shared import VariableTarget
    from nd.nomad.config import NomadConfig
    from nd.nomad.models.variable import VariableMetadata
    from nd.varfiles import VariableSpec

_JOB_PATH_PREFIX = "nomad/jobs/"


class VariableState(enum.StrEnum):
    """How a variable's spec file relates to the cluster."""

    IN_SYNC = "in sync"
    DIFFERS = "differs"
    NOT_PUSHED = "not pushed"
    NO_FILE = "no file"
    UNKNOWN = "unknown"


class KeyChange(enum.StrEnum):
    """How one item key differs between the cluster and a spec file."""

    ADDED = "added"
    CHANGED = "changed"
    REMOVED = "removed"


class VariableRow(msgspec.Struct, frozen=True, kw_only=True):
    """One variable in the list output, also the element of ``list --json``."""

    path: str
    namespace: str
    state: VariableState
    keys: tuple[str, ...]
    job: str | None
    modified: datetime | None
    file: str | None


@dataclass(frozen=True)
class Assignment:
    """A ``KEY``, ``KEY=VALUE``, ``KEY=@FILE``, or ``KEY=-`` command argument."""

    key: str
    source: Literal["literal", "file", "stdin", "prompt"]
    argument: str | None


def diff_items(
    current: Mapping[str, str] | None, desired: Mapping[str, str]
) -> dict[str, KeyChange]:
    """Compare the cluster's items with a spec file's items, key by key.

    Returns:
        dict[str, KeyChange]: Each key that differs, sorted by key. Unchanged keys are absent.
            A `current` of None means the variable does not exist, so every key is added.
    """
    existing = current or {}
    changes: dict[str, KeyChange] = {}
    for key in sorted(existing.keys() | desired.keys()):
        if key not in existing:
            changes[key] = KeyChange.ADDED
        elif key not in desired:
            changes[key] = KeyChange.REMOVED
        elif existing[key] != desired[key]:
            changes[key] = KeyChange.CHANGED
    return changes


def job_for_path(path: str) -> str | None:
    """Return the job a variable belongs to under Nomad's ``nomad/jobs/`` convention.

    Returns:
        str | None: The segment after ``nomad/jobs/``, or None when the path is not under
            ``nomad/jobs/`` or that segment is empty.
    """
    if not path.startswith(_JOB_PATH_PREFIX):
        return None
    return path.removeprefix(_JOB_PATH_PREFIX).split("/", 1)[0] or None


def _classify(
    spec: VariableSpec | None,
    metadata: VariableMetadata | None,
    cluster_items: Mapping[str, str] | None,
) -> tuple[VariableState, tuple[str, ...]]:
    """Decide a variable's state and the key names to show for it.

    Returns:
        tuple[VariableState, tuple[str, ...]]: The state and the sorted key names: the spec
            file's when the variable is not in the cluster, none when its items are unknown,
            otherwise the cluster's.
    """
    if metadata is None:
        return VariableState.NOT_PUSHED, tuple(sorted(spec.items)) if spec else ()
    if cluster_items is None:
        return VariableState.UNKNOWN, ()
    keys = tuple(sorted(cluster_items))
    if spec is None:
        return VariableState.NO_FILE, keys
    in_sync = dict(cluster_items) == spec.items
    return (VariableState.IN_SYNC if in_sync else VariableState.DIFFERS), keys


def build_list_rows(
    targets: list[VariableTarget],
    items: Mapping[tuple[str, str], Mapping[str, str] | None],
) -> list[VariableRow]:
    """Build one list row per target.

    The caller passes an `items` entry, keyed by ``(namespace, path)``, for every target in
    the cluster. A None entry means the cluster refused to show the items (403), so the row is
    `UNKNOWN` with no keys.

    Returns:
        list[VariableRow]: The rows, in target order.
    """
    rows: list[VariableRow] = []
    for target in targets:
        metadata = target.metadata
        cluster_items = items[target.namespace, target.path] if metadata is not None else None
        state, keys = _classify(target.spec, metadata, cluster_items)
        rows.append(
            VariableRow(
                path=target.path,
                namespace=target.namespace,
                state=state,
                keys=keys,
                job=job_for_path(target.path),
                modified=datetime_from_nanoseconds(metadata.modify_time) if metadata else None,
                file=str(target.spec.file.absolute()) if target.spec else None,
            )
        )
    return rows


def parse_assignments(arguments: list[str]) -> list[Assignment]:
    """Parse ``KEY``, ``KEY=VALUE``, ``KEY=@FILE``, and ``KEY=-`` arguments.

    Raises:
        typer.BadParameter: If a key is empty or repeated, a file reference has no path, or
            more than one argument reads stdin.

    Returns:
        list[Assignment]: One assignment per argument, in order.
    """
    assignments: list[Assignment] = []
    seen: set[str] = set()
    for position, argument in enumerate(arguments, start=1):
        key, separator, value = argument.partition("=")
        if not key:
            msg = f"Argument {position} has an empty key; expected KEY, KEY=VALUE, KEY=@FILE, or KEY=-"
            raise typer.BadParameter(msg)
        if key in seen:
            msg = f"Key '{key}' is given more than once; each key may appear once"
            raise typer.BadParameter(msg)
        seen.add(key)
        if not separator:
            assignments.append(Assignment(key=key, source="prompt", argument=None))
        elif value == "-":
            assignments.append(Assignment(key=key, source="stdin", argument=None))
        elif value == "@":
            msg = f"Key '{key}' names no file after '@'; expected {key}=@FILE"
            raise typer.BadParameter(msg)
        elif value.startswith("@"):
            assignments.append(Assignment(key=key, source="file", argument=value[1:]))
        else:
            assignments.append(Assignment(key=key, source="literal", argument=value))
    stdin_keys = [a.key for a in assignments if a.source == "stdin"]
    if len(stdin_keys) > 1:
        msg = f"Keys {', '.join(stdin_keys)} all read stdin with '='; only one KEY=- is allowed"
        raise typer.BadParameter(msg)
    return assignments


def resolve_namespace(flag: str | None, config: NomadConfig) -> str:
    """Pick the namespace to read from: the flag, then the config, then ``default``.

    Returns:
        str: The namespace.
    """
    return flag or config.namespace or DEFAULT_NAMESPACE


def require_write_namespace(namespace: str) -> str:
    """Refuse the wildcard namespace, which can list variables but never write them.

    Raises:
        typer.BadParameter: If `namespace` is ``*``.

    Returns:
        str: The namespace, unchanged.
    """
    if namespace == WILDCARD_NAMESPACE:
        msg = (
            f"Namespace '{namespace}' lists every namespace but cannot be written to; "
            "pass --namespace NAME"
        )
        raise typer.BadParameter(msg)
    return namespace


class ResultStatus(enum.StrEnum):
    """How pushing or deleting one variable ended."""

    PUSHED = "pushed"
    DELETED = "deleted"
    WOULD_DELETE = "would delete"
    IN_SYNC = "in sync"
    WOULD_PUSH = "would push"
    FAILED = "failed"


class NamedVariable(Protocol):
    """Anything that names one variable: a spec file, a target, or cluster metadata."""

    @property
    def namespace(self) -> str:
        """The variable's namespace."""
        ...

    @property
    def path(self) -> str:
        """The variable path."""
        ...


@dataclass(frozen=True)
class VariableResult:
    """The outcome of pushing or deleting one variable; `error` is set only when it failed."""

    path: str
    namespace: str
    status: ResultStatus
    error: str = ""

    @classmethod
    def of(cls, variable: NamedVariable, status: ResultStatus) -> VariableResult:
        """Build the result of a variable that did not fail.

        Args:
            variable: The variable the result is for.
            status: How it ended.

        Returns:
            VariableResult: The result.
        """
        return cls(path=variable.path, namespace=variable.namespace, status=status)

    @classmethod
    def failed(cls, variable: NamedVariable, error: Exception) -> VariableResult:
        """Build the failed result of a variable, with the error's message.

        Args:
            variable: The variable the result is for.
            error: Why it failed; its message must never carry a variable value.

        Returns:
            VariableResult: The failed result.
        """
        return cls(
            path=variable.path,
            namespace=variable.namespace,
            status=ResultStatus.FAILED,
            error=str(error),
        )
