"""Tests for the scrolling live display."""

from __future__ import annotations

import asyncio
import io
import os
import signal
import sys
import termios
from typing import TYPE_CHECKING

import pytest
from nclutils import pp
from rich.console import Console
from rich.text import Text

from nd.ui.scrolling_live import ScrollingLive
from tests.helpers import capture_output

if TYPE_CHECKING:
    from collections.abc import Iterator

_ALT_SCREEN_ON = "\x1b[?1049h"
_ALT_SCREEN_OFF = "\x1b[?1049l"


@pytest.fixture
def keyboard(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """Make standard input a terminal; yield the descriptor that types into it."""
    typing_end, terminal_end = os.openpty()
    with os.fdopen(terminal_end) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        yield typing_end
    os.close(typing_end)


def _content(count: int) -> Text:
    return Text("\n".join(f"row{n:02}" for n in range(count)))


def _visible_rows(console: Console) -> list[str]:
    """Return the content rows of the frames drawn since the last call."""
    return [line.strip() for line in console.export_text().splitlines() if "row" in line]


@pytest.mark.parametrize(
    ("keys", "first_row"),
    [
        pytest.param(b"\x1b[B", 1, id="down"),
        pytest.param(b"\x1b[B\x1b[B\x1b[A", 1, id="several-keys-in-one-read"),
        pytest.param(b"\x1bOB", 1, id="application-mode-down"),
        pytest.param(b"\x1b[A", 0, id="up-stops-at-the-top"),
        pytest.param(b"\x1b[6~", 9, id="page-down"),
        pytest.param(b"\x1b[F", 21, id="end"),
        pytest.param(b"\x1b[F\x1b[B\x1b[A", 20, id="down-stops-at-the-end"),
        pytest.param(b"\x1b[F\x1b[H", 0, id="home"),
        pytest.param(b"x\x1b[C", 0, id="other-keys-do-nothing"),
    ],
)
def test_scrolling_live_scrolls_with_keys(keyboard: int, keys: bytes, first_row: int) -> None:
    """Verify keys move the visible rows, and a content update keeps the position."""
    # Given thirty rows on a 10-line terminal, where one line is the status line
    console = capture_output(width=80, height=10)
    frames: list[list[str]] = []

    async def scroll() -> None:
        with ScrollingLive(_content(30), console=console) as live:
            console.export_text()
            # When typing the keys, then replacing the content
            os.write(keyboard, keys)
            while not frames or not frames[-1]:
                await asyncio.sleep(0)
                frames.append(_visible_rows(console))
            live.update(_content(30))
            frames.append(_visible_rows(console))

    asyncio.run(scroll())

    # Then both frames show the same nine rows
    expected = [f"row{n:02}" for n in range(first_row, first_row + 9)]
    assert frames[-2] == expected
    assert frames[-1] == expected


def test_scrolling_live_restores_terminal_and_prints_everything_after_error(
    keyboard: int,
) -> None:
    """Verify an error leaves line input working and the whole content on the normal screen."""
    # Given a terminal and content taller than it
    console = capture_output(width=80, height=10)
    during: list[int] = []

    def line_input_flags() -> int:
        return termios.tcgetattr(sys.stdin.fileno())[3] & (termios.ICANON | termios.ECHO)

    before = line_input_flags()

    async def fail() -> None:
        with ScrollingLive(_content(30), console=console):
            during.append(line_input_flags())
            console.export_text()
            msg = "boom"
            raise RuntimeError(msg)

    # When the block fails
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(fail())

    # Then the terminal settings are back and every row is printed
    assert during == [0]
    assert line_input_flags() == before != 0
    assert _visible_rows(console) == [f"row{n:02}" for n in range(30)]


def test_scrolling_live_gives_terminal_back_while_suspended(
    keyboard: int,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Ctrl-Z leaves full screen with line input on, and continuing returns to it."""
    # Given a full-screen display, and a suspend that returns at once, as after `fg`
    console = capture_output(width=80, height=10)
    suspended: list[tuple[str, int]] = []
    continued = asyncio.Event()

    def line_input_flags() -> int:
        return termios.tcgetattr(sys.stdin.fileno())[3] & (termios.ICANON | termios.ECHO)

    def record_suspend(_signal: int) -> None:
        suspended.append((capfd.readouterr().out, line_input_flags()))
        continued.set()

    before = line_input_flags()
    monkeypatch.setattr("nd.ui.scrolling_live.signal.raise_signal", record_suspend)

    async def suspend() -> tuple[str, int]:
        with ScrollingLive(_content(30), console=console):
            capfd.readouterr()
            # When the terminal sends the suspend signal
            os.kill(os.getpid(), signal.SIGTSTP)
            await continued.wait()
            return capfd.readouterr().out, line_input_flags()

    output, flags = asyncio.run(suspend())

    # Then the shell gets the normal screen and line input, and the display comes back
    assert _ALT_SCREEN_OFF in suspended[0][0]
    assert suspended[0][1] == before
    assert _ALT_SCREEN_ON in output
    assert flags == 0


def test_scrolling_live_prints_warnings_at_once_to_redirected_stderr() -> None:
    """Verify a log file on stderr gets each warning when it happens, on one line."""
    # Given a live display with stderr sent to a file
    console = capture_output(width=80, height=10)
    log = io.StringIO()
    pp.set_default(
        pp.Emitter(console=console, err_console=Console(theme=pp.THEME, file=log, width=80))
    )
    message = "purge failed " * 10
    during: list[str] = []

    async def warn() -> None:
        with ScrollingLive(_content(5), console=console):
            # When printing a warning wider than the terminal
            pp.warning(message)
            during.append(log.getvalue())

    asyncio.run(warn())

    # Then the file already has all of it on one line
    assert message.strip() in during[0]
    assert log.getvalue() == during[0]


def test_scrolling_live_goes_full_screen_only_when_content_outgrows_terminal(
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Verify content that fits stays inline, and full screen starts once it does not fit."""
    # Given content that fits a 10-line terminal
    console = capture_output(width=80, height=10)
    output: list[str] = []

    async def grow() -> None:
        with ScrollingLive(_content(5), console=console) as live:
            output.append(capfd.readouterr().out)
            # When it grows past the terminal height
            live.update(_content(30))
            output.append(capfd.readouterr().out)

    asyncio.run(grow())

    # Then only the taller content is full screen, and the end returns to the normal screen
    assert _ALT_SCREEN_ON not in output[0]
    assert _ALT_SCREEN_ON in output[1]
    assert _ALT_SCREEN_OFF in capfd.readouterr().out


@pytest.mark.parametrize(
    ("rows", "info_held"),
    [pytest.param(30, True, id="full-screen"), pytest.param(5, False, id="inline")],
)
def test_scrolling_live_never_loses_messages(rows: int, *, info_held: bool) -> None:
    """Verify each message prints once, held until the end when the display would erase it."""
    # Given a live display, with warnings on their own stderr console as in a real run
    console = capture_output(width=80, height=10)
    err_console = Console(theme=pp.THEME, record=True, force_terminal=True, width=80)
    pp.set_default(pp.Emitter(console=console, err_console=err_console))
    during: list[str] = []

    async def print_messages() -> None:
        with ScrollingLive(_content(rows), console=console):
            # When printing messages
            pp.warning("purge failed")
            pp.info("purged job")
            during.extend((err_console.export_text(clear=False), console.export_text(clear=False)))

    asyncio.run(print_messages())

    # Then the warning waits for the end, and info waits only in full screen
    assert "purge failed" not in during[0]
    assert ("purged job" not in during[1]) is info_held
    assert err_console.export_text().count("purge failed") == 1
    assert console.export_text().count("purged job") == 1


def test_scrolling_live_notice_keeps_scroll_position_and_prints_in_full_on_exit(
    keyboard: int,
) -> None:
    """Verify a long notice never moves the visible rows, and its end prints on exit."""
    # Given a display scrolled to the end
    console = capture_output(width=80, height=10)
    frames: list[str] = []

    async def fail_refresh() -> None:
        with ScrollingLive(_content(30), console=console) as live:
            console.export_text()
            os.write(keyboard, b"\x1b[F")
            scrolled = ""
            while not scrolled:
                await asyncio.sleep(0)
                scrolled = console.export_text()
            # When an update brings a notice with many lines
            live.update(_content(30), notice="refresh failed\n" + "detail\n" * 20 + "last line")
            frames.append(console.export_text())

    asyncio.run(fail_refresh())

    # Then the same rows stay visible beside the start of the notice
    rows = [line.strip() for line in frames[0].splitlines() if line.startswith("row")]
    assert rows == [f"row{n:02}" for n in range(21, 30)]
    assert "refresh failed" in frames[0]
    assert "last line" not in frames[0]
    # And the exit output has all of it
    assert "last line" in console.export_text()


def test_scrolling_live_leaves_typed_text_for_the_shell_while_inline(keyboard: int) -> None:
    """Verify a command typed during an inline display is still there after it ends."""
    # Given content that fits the terminal
    console = capture_output(width=80, height=10)

    async def type_ahead() -> None:
        with ScrollingLive(_content(5), console=console):
            # When typing a command while the display runs
            os.write(keyboard, b"nd status\n")
            for _ in range(5):
                await asyncio.sleep(0.01)

    asyncio.run(type_ahead())

    # Then the next reader of the terminal gets it
    os.set_blocking(sys.stdin.fileno(), False)
    assert os.read(sys.stdin.fileno(), 100) == b"nd status\n"
