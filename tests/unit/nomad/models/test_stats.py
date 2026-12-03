"""Tests for resource usage models."""

import json

import pytest

from nd.nomad.models import decode_json
from nd.nomad.models.stats import (
    AllocatedResources,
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


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            {
                "Shared": {
                    "Ports": [{"Label": "web", "Value": 23691, "To": 8080, "HostIP": "192.0.2.91"}]
                }
            },
            [("web", 23691, "192.0.2.91")],
            id="group-ports",
        ),
        pytest.param(
            {
                "Tasks": {
                    "app": {
                        "Networks": [
                            {
                                "IP": "10.0.0.2",
                                "ReservedPorts": [{"Label": "dns", "Value": 53}],
                                "DynamicPorts": [{"Label": "web", "Value": 20001}],
                            }
                        ]
                    }
                }
            },
            [("dns", 53, "10.0.0.2"), ("web", 20001, "10.0.0.2")],
            id="task-ports",
        ),
        pytest.param(
            {
                "Shared": {"Ports": [{"Label": "g", "Value": 1, "HostIP": "10.0.0.9"}]},
                "Tasks": {
                    "app": {
                        "Networks": [
                            {"IP": "10.0.0.2", "DynamicPorts": [{"Label": "t", "Value": 2}]}
                        ]
                    }
                },
            },
            [("g", 1, "10.0.0.9"), ("t", 2, "10.0.0.2")],
            id="shared-first",
        ),
        pytest.param(
            {
                "Tasks": {
                    "web": {
                        "Networks": [
                            {
                                "IP": "192.0.2.2",
                                "DynamicPorts": [{"Label": "web-dynamic", "Value": 20001}],
                                "ReservedPorts": [{"Label": "web-reserved", "Value": 80}],
                            }
                        ]
                    },
                    "dns": {
                        "Networks": [
                            {
                                "IP": "192.0.2.3",
                                "DynamicPorts": [{"Label": "dns-dynamic", "Value": 20002}],
                                "ReservedPorts": [{"Label": "dns-reserved", "Value": 53}],
                            }
                        ]
                    },
                }
            },
            [
                ("web-reserved", 80, "192.0.2.2"),
                ("web-dynamic", 20001, "192.0.2.2"),
                ("dns-reserved", 53, "192.0.2.3"),
                ("dns-dynamic", 20002, "192.0.2.3"),
            ],
            id="several-tasks",
        ),
        pytest.param({"Shared": {"Ports": None}, "Tasks": None}, [], id="null-ports"),
        pytest.param(
            {
                "Tasks": {
                    "app": {
                        "Networks": [
                            {"IP": "10.0.0.2", "ReservedPorts": None, "DynamicPorts": None}
                        ]
                    }
                }
            },
            [],
            id="null-task-port-lists",
        ),
        pytest.param({"Tasks": {"app": {"Networks": None}}}, [], id="null-networks"),
        pytest.param({"Shared": None}, [], id="null-shared"),
    ],
)
def test_allocated_resources_ports(
    payload: dict[str, object], expected: list[tuple[str, int, str]]
):
    """Verify ports lists shared ports first, then task ports on their network IP, and reads nulls as empty."""
    # Given allocated resources decoded from the payload
    resources = decode_json(json.dumps(payload).encode(), AllocatedResources)

    # When reading the ports
    ports = [(port.label, port.value, port.host_ip) for port in resources.ports]

    # Then they match the expected order and host IPs
    assert ports == expected
