"""Tests for shared UI status styles."""

from __future__ import annotations

import pytest
from rich.text import Text

from nd.ui.styles import meter, status_cell, usage_style


@pytest.mark.parametrize(
    ("status", "stopping", "expected"),
    [
        pytest.param("running", False, "✓ running", id="healthy"),
        pytest.param("mystery", False, "• mystery", id="unknown-is-neutral"),
        pytest.param("complete", True, "✓ stopped", id="stopping-terminal-reads-stopped"),
        pytest.param("running", True, "• running", id="stopping-running-is-pending"),
        pytest.param("pending", True, "• pending", id="stopping-pending-is-pending"),
        pytest.param("failed", True, "✗ failed", id="stopping-failed-stays-failure"),
        pytest.param("lost", True, "✗ lost", id="stopping-lost-stays-failure"),
    ],
)
def test_status_cell_glyph_and_label(status: str, *, stopping: bool, expected: str) -> None:
    """Verify a status cell's glyph and label, which invert to "stopped" during a stop."""
    # When rendering the status cell and stripping its markup
    cell = Text.from_markup(status_cell(status, stopping=stopping)).plain

    # Then the person sees the expected glyph and label
    assert cell == expected


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.5, "green"), (0.79, "green"), (0.8, "yellow"), (0.94, "yellow"), (0.95, "red")],
)
def test_usage_style_escalates_at_thresholds(fraction: float, expected: str) -> None:
    """Verify the usage color escalates at the warn and critical fractions."""
    # Given a usage fraction / When styled / Then the color matches the threshold
    assert usage_style(fraction) == expected


@pytest.mark.parametrize(
    ("fraction", "filled"),
    [(0.0, 0), (0.5, 5), (1.5, 9)],
)
def test_meter_fills_rounded_clamped_cells(fraction: float, filled: int) -> None:
    """Verify the meter fills a rounded, clamped share of its cells."""
    # Given a usage fraction / When rendered / Then the filled cell count matches
    plain = Text.from_markup(meter(fraction)).plain
    assert plain.count("█") == filled
    assert plain.count("█") + plain.count("░") == 9
