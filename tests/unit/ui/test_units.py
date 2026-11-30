"""Tests for byte and frequency formatting."""

from __future__ import annotations

import pytest

from nd.ui.units import fmt_bytes, fmt_mhz


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, "0 B"),
        (512, "512 B"),
        (412 * 2**20, "412 MiB"),
        (int(3.1 * 2**30), "3.1 GiB"),
        (32 * 2**30, "32 GiB"),
        (1024, "1.0 KiB"),
        (1048523, "1.0 MiB"),
        (int(9.96 * 2**20), "10 MiB"),
    ],
)
def test_fmt_bytes_scales_to_binary_unit(size: int, expected: str) -> None:
    """Verify byte counts use binary units with a decimal only below 10."""
    # Given a byte count / When formatted / Then the unit and precision match
    assert fmt_bytes(size) == expected


@pytest.mark.parametrize(
    ("mhz", "expected"),
    [(110, "110 MHz"), (1200, "1.2 GHz"), (0, "0 MHz"), (999.6, "1.0 GHz")],
)
def test_fmt_mhz_switches_to_ghz(mhz: float, expected: str) -> None:
    """Verify frequencies of 1000 MHz or more render in GHz."""
    # Given a frequency / When formatted / Then the unit matches
    assert fmt_mhz(mhz) == expected
