"""A live display that scrolls when its content is taller than the terminal.

Rich crops a live frame at the terminal height, and cropped lines never reach the
scrollback. This display shows such content full screen, reads the scroll keys itself,
and prints the whole content to the normal screen when it ends.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Self

from nclutils import pp
from rich.console import RenderHook
from rich.control import Control
from rich.live import Live
from rich.segment import Segment, SegmentLines
from rich.text import Text

from nd.constants import LIVE_FRAME_INTERVAL_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from rich.console import (
        Console,
        ConsoleDimensions,
        ConsoleRenderable,
        RenderableType,
    )

DEFAULT_INTERRUPT_HINT = "Ctrl-C to quit"

_KEY_PATTERN = re.compile(rb"\x1b[\[O][0-9;]*[A-Za-z~]|.", re.DOTALL)
_LINE_KEYS = {b"\x1b[A": -1, b"\x1bOA": -1, b"k": -1, b"\x1b[B": 1, b"\x1bOB": 1, b"j": 1}
_PAGE_KEYS = {b"\x1b[5~": -1, b"b": -1, b"\x1b[6~": 1, b" ": 1}
_HOME_KEYS = frozenset({b"\x1b[H", b"\x1bOH", b"\x1b[1~", b"g"})
_END_KEYS = frozenset({b"\x1b[F", b"\x1bOF", b"\x1b[4~", b"G"})

# Makes the mouse wheel send arrow keys in full screen, in terminals that support it. The
# user's own setting is saved first, because it also applies to later full-screen programs.
_WHEEL_SENDS_ARROWS = "\x1b[?1007s\x1b[?1007h"
_RESTORE_WHEEL = "\x1b[?1007r"


def _in_background(descriptor: int) -> bool:
    """Report whether the shell runs this process as a background job of the terminal.

    The kernel stops a background process that reads the terminal or changes its settings.
    """
    if sys.platform == "win32":
        return False
    try:
        return os.tcgetpgrp(descriptor) != os.getpgrp()
    except OSError:  # not the terminal that controls this process, so no job control applies
        return False


@dataclass
class _HeldMessages(RenderHook):
    """Hold what a console prints while the live display would erase it."""

    console: Console
    messages: list[ConsoleRenderable] = field(default_factory=list)

    def process_renderables(self, renderables: list[ConsoleRenderable]) -> list[ConsoleRenderable]:
        """Let cursor and screen control codes through and keep everything else."""
        self.messages += [item for item in renderables if not isinstance(item, Control)]
        return [item for item in renderables if isinstance(item, Control)]

    def release(self) -> None:
        """Stop holding and print the held messages."""
        self.console.pop_render_hook()
        for message in self.messages:
            self.console.print(message)


class ScrollingLive:
    """Show content that changes, and let the user scroll it when it is too tall.

    Use it inside a running event loop. Content that fits stays inline below the prompt
    unless ``full_screen`` is set. Once content outgrows the terminal, the display goes
    full screen and stays there. Leaving the block, also after Ctrl-C or an error, prints
    the last content in full on the normal screen.

    Args:
        content: What to show first.
        console: The console to draw on.
        animated: Redraw on every tick, for content that has spinners or changes in
            place. Such content needs no `update` call to show a change.
        full_screen: Start full screen even when the content fits.
        interrupt_hint: Say what Ctrl-C does at this moment. The status line shows it in
            full screen, and a line below the content shows it inline.
    """

    def __init__(
        self,
        content: RenderableType,
        *,
        console: Console,
        animated: bool = False,
        full_screen: bool = False,
        interrupt_hint: Callable[[], str] | None = None,
    ) -> None:
        self._content = content
        self._console = console
        self._animated = animated
        self._full_screen = full_screen
        self._interrupt_hint = interrupt_hint
        self._notice: str | None = None
        self._lines: list[list[Segment]] = []
        self._drawn_size: ConsoleDimensions | None = None
        self._offset = 0
        self._input: int | None = None  # the terminal that delivers keys, once read
        self._live: Live | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._cleanup = ExitStack()
        self._held: list[_HeldMessages] = []

    def __enter__(self) -> Self:
        """Start drawing, unless the output is not an interactive terminal."""
        if self._console.is_interactive:
            try:
                # Rich moves only its own console's messages above an inline frame; one
                # from another console lands inside the frame and is drawn over
                err_console = pp.err_console()
                if err_console is not self._console and err_console.is_terminal:
                    self._hold_messages(err_console)
                self._start_live()
                self._draw()
                self._schedule_tick()
            except BaseException:
                self._stop()
                raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Restore the terminal and print the last content in full."""
        self._stop()
        self._console.print(self._content)
        if self._notice is not None:
            self._console.print(self._notice)

    def update(self, content: RenderableType, *, notice: str | None = None) -> None:
        """Replace the content, keeping the scroll position.

        Args:
            content: What to show from now on, and to print when the display ends.
            notice: Rich markup for a message such as a failed refresh. The full-screen
                status line shows its start wherever the user has scrolled, and the
                whole message is printed below the content when the display ends.
        """
        self._content = content
        self._notice = notice
        if self._live is not None:
            self._draw()

    def _hold_messages(self, console: Console) -> None:
        held = _HeldMessages(console)
        console.push_render_hook(held)
        self._held.append(held)

    def _start_live(self) -> None:
        if self._full_screen and all(held.console is not self._console for held in self._held):
            self._hold_messages(self._console)
        self._live = Live(
            Text(""),
            console=self._console,
            auto_refresh=False,
            screen=self._full_screen,
            transient=True,
        )
        self._live.start()
        if self._full_screen:
            self._console.file.write(_WHEEL_SENDS_ARROWS)
            self._handle_suspend()
            # Only in full screen: text typed during an inline display is for the shell
            self._read_keys()

    def _stop_live(self) -> None:
        if self._live is not None:
            if self._full_screen:
                self._console.file.write(_RESTORE_WHEEL)
            # Live prints its last frame uncropped as it stops, so leave it nothing tall
            self._live.update(Text(""))
            self._live.stop()
            self._live = None

    def _stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        try:
            self._cleanup.close()
        finally:
            self._stop_live()
            while self._held:
                self._held.pop().release()

    def _handle_suspend(self) -> None:
        """Leave full screen when Ctrl-Z stops the process, so the shell stays usable."""
        # A shell without job control ignores the signal, and that choice must stand
        if sys.platform == "win32" or signal.getsignal(signal.SIGTSTP) != signal.SIG_DFL:
            return
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTSTP, self._suspend)
        self._cleanup.callback(loop.remove_signal_handler, signal.SIGTSTP)

    def _suspend(self) -> None:
        """Give the terminal back, stop the process, and draw again once it continues."""
        if sys.platform == "win32":
            return
        self._cleanup.close()  # also removes the signal handler, so the signal stops the process
        self._stop_live()
        signal.raise_signal(signal.SIGTSTP)
        # Continued in the background, where full screen would cover the shell
        while self._input is not None and _in_background(self._input):
            signal.raise_signal(signal.SIGSTOP)
        self._start_live()
        self._draw()

    def _read_keys(self) -> None:
        """Deliver key presses to `_on_keys` when standard input is a terminal."""
        # Python sets `stdin` to None when the process starts with it closed
        if sys.platform == "win32" or sys.stdin is None or not sys.stdin.isatty():
            return
        import termios  # noqa: PLC0415  # not available on Windows
        import tty  # noqa: PLC0415

        descriptor = sys.stdin.fileno()
        if _in_background(descriptor):
            return
        loop = asyncio.get_running_loop()
        try:
            loop.add_reader(descriptor, self._on_keys, descriptor)
        except OSError:  # macOS cannot watch /dev/tty, which `xargs -o` makes standard input
            return
        self._cleanup.callback(loop.remove_reader, descriptor)
        saved = termios.tcgetattr(descriptor)

        def restore_settings() -> None:
            # The shell has set its own settings if it moved this process to the background
            if not _in_background(descriptor):
                termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)

        self._cleanup.callback(restore_settings)
        tty.setcbreak(descriptor)  # keeps Ctrl-C working as an interrupt
        self._input = descriptor

    def _on_keys(self, descriptor: int) -> None:
        if _in_background(descriptor):  # the keys are for the shell
            return
        try:
            data = os.read(descriptor, 1024)
        except OSError:  # the terminal is gone
            data = b""
        if not data:  # end of input; a closed terminal would otherwise call back forever
            asyncio.get_running_loop().remove_reader(descriptor)
            return
        page = self._page_height()
        for key in _KEY_PATTERN.findall(data):
            if key in _HOME_KEYS:
                self._offset = 0
            elif key in _END_KEYS:
                self._offset = len(self._lines)
            else:
                self._offset += _LINE_KEYS.get(key, 0) + _PAGE_KEYS.get(key, 0) * page
            self._clamp_offset()
        self._show()

    def _schedule_tick(self) -> None:
        self._timer = asyncio.get_running_loop().call_later(LIVE_FRAME_INTERVAL_SECONDS, self._tick)

    def _tick(self) -> None:
        if self._animated or self._console.size != self._drawn_size:
            self._draw()
        self._schedule_tick()

    def _page_height(self) -> int:
        return max(self._console.size.height - 1, 1)  # the last line is the status line

    def _clamp_offset(self) -> None:
        self._offset = max(0, min(self._offset, len(self._lines) - self._page_height()))

    def _draw(self) -> None:
        """Render the content, going full screen once it outgrows the terminal."""
        self._drawn_size = self._console.size
        self._lines = self._console.render_lines(self._content, pad=False)
        inline_height = len(self._lines) + (self._interrupt_hint is not None)
        if not self._full_screen and inline_height > self._drawn_size.height:
            self._stop_live()
            self._full_screen = True
            self._start_live()
        self._clamp_offset()
        self._show()

    def _show(self) -> None:
        """Put the visible part of the rendered lines on screen."""
        if self._live is None:
            return
        lines = self._lines
        if self._full_screen:
            height = self._page_height()
            lines = lines[self._offset : self._offset + height]
            padding: list[list[Segment]] = [[] for _ in range(height - len(lines))]
            lines = [*lines, *padding, self._status_line()]
        elif self._interrupt_hint is not None:
            lines = [*lines, self._dim_line(self._interrupt_hint())]
        self._live.update(SegmentLines(lines, new_lines=True), refresh=True)

    def _status_line(self) -> list[Segment]:
        total = len(self._lines)
        # First, because a narrow terminal cuts off the end of the line
        parts = [self._interrupt_hint() if self._interrupt_hint else DEFAULT_INTERRUPT_HINT]
        if total > self._page_height():
            last = min(self._offset + self._page_height(), total)
            parts.append(f"lines {self._offset + 1}-{last} of {total}")
        if self._notice is not None:
            parts.append(" ".join(self._notice.splitlines()))
        if total > self._page_height() and self._input is not None:
            parts.append("↑↓ PgUp PgDn Home End to scroll")
        return self._dim_line(" · ".join(parts))

    def _dim_line(self, markup: str) -> list[Segment]:
        """Render markup as one dim line, cut off at the terminal width."""
        line = Text.from_markup(markup, style="dim", overflow="ellipsis")
        line.no_wrap = True
        return self._console.render_lines(line, pad=False)[0]
