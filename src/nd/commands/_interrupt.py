"""Ctrl-C handling for a command that must not stop halfway through a change."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Generator
    from types import FrameType


class InterruptRequestedError(Exception):
    """Report that Ctrl-C ended work that is safe to abandon."""


class GracefulInterrupt:
    """Let work that must finish continue after the first Ctrl-C, and cancel it on the second.

    Run abandonable work through `run_until_requested`. Await everything else directly, and
    check `requested` before starting a step that must not be left half done.

    Args:
        on_request: Called in the event loop on the first Ctrl-C, to tell the user about it.
    """

    def __init__(self, *, on_request: Callable[[], None] | None = None) -> None:
        self._on_request = on_request
        self._request = asyncio.Event()
        self._presses = 0

    @property
    def requested(self) -> bool:
        """Whether Ctrl-C was pressed at least once."""
        return self._presses > 0

    @property
    def forced(self) -> bool:
        """Whether Ctrl-C was pressed again, which cancels the task that called `handle`."""
        return self._presses > 1

    @contextlib.contextmanager
    def handle(self) -> Generator[None]:
        """Take over Ctrl-C for the current task until the block ends."""
        previous = signal.getsignal(signal.SIGINT)
        # An ignored signal is the choice of whatever started the process
        if previous == signal.SIG_IGN:
            yield
            return
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        cancellation: asyncio.Handle | None = None

        def on_interrupt(_signal_number: int, _frame: FrameType | None) -> None:
            nonlocal cancellation
            self._presses += 1
            if self._presses == 1:
                loop.call_soon_threadsafe(self._request.set)
                if self._on_request is not None:
                    loop.call_soon_threadsafe(self._on_request)
            elif self._presses == 2 and task is not None:  # noqa: PLR2004
                cancellation = loop.call_soon_threadsafe(task.cancel)
            else:
                raise KeyboardInterrupt

        # Not `loop.add_signal_handler`: it is missing on Windows, and removing its handler
        # does not bring back the one that `asyncio.run` installed
        signal.signal(signal.SIGINT, on_interrupt)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)
            # A cancellation that has not run yet would hit the caller's code after the block
            if cancellation is not None:
                cancellation.cancel()

    async def run_until_requested[T](self, work: Coroutine[object, object, T]) -> T:
        """Run work that the first Ctrl-C can abandon.

        Args:
            work: The coroutine to run. It is cancelled on Ctrl-C.

        Returns:
            T: What the work returned.

        Raises:
            InterruptRequestedError: If Ctrl-C came before the work finished.
        """
        if self.requested:
            work.close()
            raise InterruptRequestedError
        work_task = asyncio.create_task(work)
        request_task = asyncio.create_task(self._request.wait())
        try:
            await asyncio.wait({work_task, request_task}, return_when=asyncio.FIRST_COMPLETED)
            # Ctrl-C also reaches a subprocess the work runs, so its failure is not reported
            if self.requested:
                raise InterruptRequestedError
            return work_task.result()
        finally:
            work_task.cancel()
            request_task.cancel()
            await asyncio.gather(work_task, request_task, return_exceptions=True)
