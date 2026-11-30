"""Human-readable byte and frequency formatting."""

from __future__ import annotations

_BYTE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")
_DECIMAL_LIMIT = 10
_KILO = 1024
_MHZ_PER_GHZ = 1000
BYTES_PER_MIB = _KILO**2


def fmt_bytes(n: int) -> str:
    """Format a byte count in binary units, with one decimal only below 10 of a unit.

    Compares the rounded value, so a size that rounds up to 1024 moves to the next unit.
    """
    value = float(n)
    unit = 0
    while unit < len(_BYTE_UNITS) - 1 and (value >= _KILO or round(value) >= _KILO):
        value /= _KILO
        unit += 1
    if unit and round(value, 1) < _DECIMAL_LIMIT:
        return f"{value:.1f} {_BYTE_UNITS[unit]}"
    return f"{round(value)} {_BYTE_UNITS[unit]}"


def fmt_mhz(mhz: float) -> str:
    """Format a CPU frequency in MHz, or GHz once it rounds to 1000 MHz."""
    if round(mhz) >= _MHZ_PER_GHZ:
        return f"{mhz / _MHZ_PER_GHZ:.1f} GHz"
    return f"{round(mhz)} MHz"
