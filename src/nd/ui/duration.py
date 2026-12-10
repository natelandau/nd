"""Shared duration formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from nd.ui.text import plural


def datetime_from_nanoseconds(nanoseconds: int) -> datetime | None:
    """Turn a Nomad timestamp in nanoseconds since the epoch into a UTC time.

    Args:
        nanoseconds: The timestamp; 0 or less means Nomad gave none.

    Returns:
        datetime | None: The time, or None when Nomad gave none.
    """
    if nanoseconds <= 0:
        return None
    # Integer math, because a float of unix nanoseconds cannot hold every microsecond
    seconds, remainder = divmod(nanoseconds, 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=UTC).replace(microsecond=remainder // 1000)


def fmt_elapsed(seconds: float) -> str:
    """Format an elapsed duration as ``H:MM:SS`` for live panels."""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def summary_title(verb: str, done: int, total: int, seconds: float) -> str:
    """Build a final live-panel title like ``Deployed 2 jobs · 5s``.

    Shows ``N of M jobs`` when only some of the work succeeded so a partial result
    reads clearly. Shared by the commands that end on a live panel.
    """
    noun = plural(count=done, noun="job") if done == total else f"{done} of {total} jobs"
    return f"{verb} {noun} · {int(seconds)}s"


def fmt_uptime(submit_time_ns: int, now_s: float) -> str:
    """Format a job's time-since-submit as a compact human duration.

    Collapses to the two most significant units (``2d 3h``, ``5m``, ``12s``) and
    renders ``-`` when the submit time is missing or in the future.
    """
    if submit_time_ns <= 0:
        return "-"
    return _fmt_compact(int(now_s - submit_time_ns / 1_000_000_000))


def fmt_age(since: datetime, *, now: datetime) -> str:
    """Format the time from `since` to `now` as a compact duration, as `fmt_uptime` does.

    Args:
        since: The earlier moment, such as when a variable was last modified.
        now: The current time; aware when `since` is aware.

    Returns:
        str: The duration, or ``-`` when `since` is in the future.
    """
    return _fmt_compact(int((now - since).total_seconds()))


def _fmt_compact(seconds: int) -> str:
    """Collapse a duration to its two most significant units, or ``-`` when it is negative."""
    if seconds < 0:
        return "-"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"
