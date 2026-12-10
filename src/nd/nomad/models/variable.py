"""Models for the Nomad Variables endpoints."""

from __future__ import annotations

import msgspec

from nd.nomad.models import NomadModel
from nd.ui.text import strip_terminal_controls


def variable_name(namespace: str, path: str) -> str:
    """Name a variable as ``namespace/path`` with terminal controls removed, for messages.

    Args:
        namespace: The variable's namespace.
        path: The variable's path.

    Returns:
        str: The terminal-safe name.
    """
    return f"{strip_terminal_controls(namespace)}/{strip_terminal_controls(path)}"


class VariableLock(NomadModel, frozen=True, kw_only=True):
    """The lock held on a variable."""

    id: str = msgspec.field(name="ID", default="")
    ttl: str = msgspec.field(name="TTL", default="")


class VariableMetadata(NomadModel, frozen=True, kw_only=True):
    """A variable's metadata as returned by ``GET /v1/vars``; times are in nanoseconds."""

    namespace: str
    path: str
    create_index: int
    modify_index: int
    create_time: int
    modify_time: int
    lock: VariableLock | None = None

    @property
    def shown(self) -> str:
        """The terminal-safe ``namespace/path`` for messages; see `variable_name`."""
        return variable_name(namespace=self.namespace, path=self.path)


class Variable(VariableMetadata, frozen=True, kw_only=True):
    """A variable with its items, as returned by ``GET /v1/var/:path``."""

    items: dict[str, str]
