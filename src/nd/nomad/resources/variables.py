"""Variables resource for the Nomad API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from nd.nomad.errors import (
    NomadConflictError,
    NomadError,
    NomadNotFoundError,
    VariableConflictError,
    VariableLockedError,
)
from nd.nomad.models.variable import Variable, VariableMetadata, variable_name
from nd.nomad.resources.base import BaseResource

if TYPE_CHECKING:
    import builtins
    from collections.abc import Mapping


class VariablesResource(BaseResource):
    """Read and write access to Nomad variables.

    Requests that address one variable leave a 409 response body out of error messages, because
    it holds the variable with its decrypted items. Other errors keep Nomad's text, such as the
    reason a write was refused.
    """

    async def list(
        self, *, prefix: str | None = None, namespace: str | None = None
    ) -> builtins.list[VariableMetadata]:
        """List variable metadata (``GET /v1/vars``), following pagination.

        Args:
            prefix: Only list paths that start with this value.
            namespace: Namespace to list; None uses the configured namespace.
        """
        params: dict[str, str] = {}
        if prefix is not None:
            params["prefix"] = prefix
        if namespace is not None:
            params["namespace"] = namespace
        return await self._paginate_list(
            path="/vars", item_type=VariableMetadata, params=params or None
        )

    async def read(self, path: str, *, namespace: str) -> Variable | None:
        """Read a variable with its items (``GET /v1/var/:path``).

        Returns:
            Variable | None: The variable, or None when it does not exist.
        """
        try:
            response = await self._transport.request(
                method="GET",
                path=f"/var/{path}",
                params={"namespace": namespace},
                redact_conflict_body=True,
            )
        except NomadNotFoundError:
            return None
        return self._decode(response=response, type_=Variable)

    async def write(
        self, path: str, items: Mapping[str, str], *, namespace: str, cas: int
    ) -> Variable:
        """Create or update a variable (``PUT /v1/var/:path?cas=N``).

        Args:
            path: Variable path.
            items: Complete set of items; replaces any existing items.
            namespace: Namespace of the variable.
            cas: Modify index the variable must have; 0 creates only when absent.

        Returns:
            Variable: The variable as stored.

        Raises:
            VariableLockedError: If Nomad refuses the write because a lock holds the variable.
            VariableConflictError: If the variable changed since `cas` was read.
        """
        try:
            response = await self._transport.request(
                method="PUT",
                path=f"/var/{path}",
                params={"cas": cas, "namespace": namespace},
                json={"Namespace": namespace, "Path": path, "Items": dict(items)},
                redact_conflict_body=True,
            )
        except NomadConflictError:
            raise await self._conflict_error(path, namespace=namespace, read_by="read") from None
        return self._decode(response=response, type_=Variable)

    async def delete(self, path: str, *, namespace: str, cas: int) -> None:
        """Delete a variable (``DELETE /v1/var/:path?cas=N``).

        Raises:
            VariableLockedError: If Nomad refuses the delete because a lock holds the variable.
            VariableConflictError: If the variable changed since `cas` was listed.
        """
        try:
            await self._transport.request(
                method="DELETE",
                path=f"/var/{path}",
                params={"cas": cas, "namespace": namespace},
                redact_conflict_body=True,
            )
        except NomadConflictError:
            raise await self._conflict_error(path, namespace=namespace, read_by="listed") from None

    async def _conflict_error(
        self, path: str, *, namespace: str, read_by: Literal["read", "listed"]
    ) -> VariableLockedError | VariableConflictError:
        """Tell a lock from a changed variable after a 409, since Nomad answers 409 for both.

        The 409 body holds the conflicting variable's items, so the error is raised without
        chaining it. A failed re-read still reports the conflict, naming why nd cannot tell which.
        """
        name = variable_name(namespace=namespace, path=path)
        try:
            current = await self.read(path, namespace=namespace)
        except NomadError as exc:
            return VariableConflictError(
                f"Variable {name} changed or is held by a lock since nd {read_by} it; "
                f"reading it again failed: {exc}"
            )
        if current is not None and current.lock is not None:
            return VariableLockedError(f"Variable {name} is held by a lock; nd cannot change it")
        return VariableConflictError(
            f"Variable {name} changed since nd {read_by} it; run the command again"
        )
