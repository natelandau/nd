"""Tests for resource usage models."""

import pytest

from nd.nomad.models import decode_json
from nd.nomad.models.stats import (
    AllocResourceUsage,
    HostStats,
    MemoryStats,
    ResourceUsage,
    TaskResourceUsage,
)


@pytest.mark.parametrize(
    ("measured", "rss", "usage", "expected"),
    [
        ('["RSS", "Cache"]', 100, 900, 100),
        ('["Usage", "Cache"]', 0, 900, 900),
        ("null", 0, 900, 900),
    ],
)
def test_memory_stats_used_bytes_reads_measured_field(
    measured: str, rss: int, usage: int, expected: int
):
    """Verify used_bytes reports RSS only when the driver measured it, else Usage."""
    # Given memory stats with the given measured counters
    data = f'{{"RSS": {rss}, "Usage": {usage}, "Measured": {measured}}}'.encode()

    # When decoding them
    stats = decode_json(data, MemoryStats)

    # Then the figure follows the measured counters
    assert stats.used_bytes == expected


def test_alloc_resource_usage_decodes_null_tasks():
    """Verify a null Tasks object reads as no tasks."""
    # Given an allocation stats payload with null Tasks
    data = b'{"ResourceUsage": {"CpuStats": {"TotalTicks": 5.0}}, "Tasks": null}'

    # When decoding it
    usage = decode_json(data, AllocResourceUsage)

    # Then there are no tasks
    assert usage.tasks == {}
    assert usage.resource_usage is not None
    assert usage.resource_usage.cpu_stats is not None
    assert usage.resource_usage.cpu_stats.total_ticks == 5.0


def test_host_stats_cpu_percent_averages_cores():
    """Verify cpu_percent is the mean over cores and None without cores."""
    # Given host stats with two cores and one with null CPU
    two = b'{"Memory": {"Total": 10, "Used": 4}, "CPU": [{"CPU": "cpu0", "Total": 20.0}, {"CPU": "cpu1", "Total": 60.0}]}'
    none = b'{"Memory": {"Total": 10, "Used": 4}, "CPU": null}'
    empty_list = b'{"Memory": {"Total": 10, "Used": 4}, "CPU": []}'

    # When decoding them
    averaged = decode_json(two, HostStats)
    empty = decode_json(none, HostStats)
    no_cores = decode_json(empty_list, HostStats)

    # Then the mean is returned, or None
    assert averaged.cpu_percent == 40.0
    assert empty.cpu_percent is None
    assert no_cores.cpu_percent is None


@pytest.mark.parametrize(
    ("model", "data", "read_field"),
    [
        (
            ResourceUsage,
            b'{"CpuStats": null, "MemoryStats": null}',
            lambda m: (m.cpu_stats, m.memory_stats),
        ),
        (TaskResourceUsage, b'{"ResourceUsage": null}', lambda m: (m.resource_usage,)),
        (AllocResourceUsage, b'{"ResourceUsage": null}', lambda m: (m.resource_usage,)),
        (HostStats, b'{"Memory": null}', lambda m: (m.memory,)),
    ],
)
def test_stats_models_decode_explicit_null_nested_structs(model, data, read_field):
    """Verify an explicit null for a nested struct decodes to None instead of failing."""
    # Given a payload whose nested structs are null

    # When decoding it
    decoded = decode_json(data, model)

    # Then every nested field is None
    assert all(value is None for value in read_field(decoded))
