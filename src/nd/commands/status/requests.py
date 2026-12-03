"""Send the status views' per-target requests, a bounded number at a time."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import TYPE_CHECKING, Literal

from nclutils import pp

from nd.constants import USAGE_STATS_CONCURRENCY
from nd.nomad import (
    NomadAuthError,
    NomadConnectionError,
    NomadDecodeError,
    NomadHTTPError,
)
from nd.ui.text import strip_terminal_controls

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

type RequestKind = Literal["stats", "services", "logs"]

# Every kind, in the order a message names them
_REQUEST_KINDS: tuple[RequestKind, ...] = ("stats", "services", "logs")


class BoundedRequests:
    """Sends requests that may fail without failing the view, at most a fixed number at once.

    Share one instance across everything a view fetches, so that all its requests count
    against the same limit.
    """

    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(USAGE_STATS_CONCURRENCY)
        # How many requests of each kind Nomad refused with HTTP 403
        self.refused: Counter[RequestKind] = Counter()

    @property
    def refused_kinds(self) -> list[RequestKind]:
        """The kinds of request Nomad refused at least once, in a fixed order."""
        return [kind for kind in _REQUEST_KINDS if self.refused[kind]]

    async def fetch[T](
        self, send: Callable[[], Awaitable[T]], *, kind: RequestKind, target: str
    ) -> T | None:
        """Send one request when its turn comes, reading a failure as unknown data.

        Args:
            send: Starts the request. It is called only when the request may run, because a
                coroutine created earlier and then cancelled prints a warning.
            kind: What the request reads, to count refusals by.
            target: What the request reads it from, for the debug output.

        Returns:
            T | None: The response, or None when the request failed.
        """
        async with self._semaphore:
            try:
                return await send()
            except (NomadHTTPError, NomadConnectionError, NomadDecodeError) as error:
                debug_failed_request(error, kind=kind, target=target)
                if isinstance(error, NomadAuthError):
                    self.refused[kind] += 1
                return None


def debug_failed_request(error: Exception, *, kind: RequestKind, target: str) -> None:
    """Show at ``-v`` why a request that the view can do without failed.

    Args:
        error: The failure.
        kind: What the request reads.
        target: What the request reads it from.
    """
    pp.debug(f"Request for {kind} of {target} failed: {strip_terminal_controls(str(error))}")
