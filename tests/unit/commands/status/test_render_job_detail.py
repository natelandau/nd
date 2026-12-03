"""Tests for the job detail panel rendering."""

import re
from dataclasses import replace

import pytest

from nd.commands.status.job_detail import AllocDetail, JobDetail, PortRow, TaskLog, TaskRow
from nd.commands.status.render_job_detail import (
    LOG_UNAVAILABLE_TEXT,
    NO_ALLOCATIONS_TEXT,
    URLS_INCOMPLETE_TEXT,
    URLS_UNKNOWN_TEXT,
    render_job_details,
)
from tests.builders import task_usage_row
from tests.helpers import MIB, NOMAD_TEST_ADDR, capture_output


def _alloc(
    *,
    alloc_id: str = "3f9a1c2e0000",
    ports: list[PortRow] | None = None,
    tasks: list[TaskRow] | None = None,
    logs: list[TaskLog] | None = None,
) -> AllocDetail:
    return AllocDetail(
        alloc_id=alloc_id,
        group="sonarrGroup",
        node_id="node-id-1",
        node_name="node1",
        status="running",
        run_start_ns=0,
        ports=[PortRow(label="web", host="10.0.0.1", port=8080, services=["sonarr"])]
        if ports is None
        else ports,
        tasks=[TaskRow(name="sonarr-main", state="running", usage=task_usage_row())]
        if tasks is None
        else tasks,
        logs=[TaskLog(task="sonarr", stream="stdout", lines=["RSS sync starting"])]
        if logs is None
        else logs,
    )


def _job(*, allocations: list[AllocDetail] | None = None) -> JobDetail:
    return JobDetail(
        job_id="sonarr",
        namespace="default",
        name="sonarr",
        type="service",
        status="running",
        nomad_status="running",
        urls=["https://sonarr.example.org"],
        urls_complete=True,
        allocations=[_alloc()] if allocations is None else allocations,
    )


def _render(job: JobDetail, *, width: int = 80) -> str:
    console = capture_output(width=width)
    render_job_details([job], ui_url=NOMAD_TEST_ADDR)
    return console.export_text()


def test_render_shows_job_facts() -> None:
    """Verify the panel lists URL, node, address, task, usage, and log in order."""
    # Given a job with one allocation
    # When rendering
    output = _render(_job())

    # Then each fact appears, top to bottom
    positions = [
        output.index(fact)
        for fact in (
            "https://sonarr.example.org",
            "node1",
            "10.0.0.1:8080",
            "sonarr-main",
            "42 MHz",
            "RSS sync starting",
        )
    ]
    assert positions == sorted(positions)


def test_render_one_panel_per_job() -> None:
    """Verify a job with two allocations draws a single panel."""
    # Given a job with two allocations
    job = _job(allocations=[_alloc(), _alloc(alloc_id="aaaa1111bbbb")])

    # When rendering
    output = _render(job)

    # Then one panel border opens
    assert output.count("╭") == 1


def test_render_names_namespace_only_for_repeated_names() -> None:
    """Verify jobs that share a name show their namespaces, and other jobs do not."""
    # Given two jobs of one name in different namespaces, beside a job with its own name
    jobs = [
        replace(_job(allocations=[]), name=name, namespace=namespace)
        for name, namespace in (("web", "apps"), ("web", "staging"), ("db", "storage"))
    ]
    console = capture_output(width=80)

    # When rendering
    render_job_details(jobs, ui_url=NOMAD_TEST_ADDR)

    # Then only the jobs that share a name are told apart
    output = console.export_text()
    assert [name in output for name in ("apps", "staging", "storage")] == [True, True, False]


def test_render_wraps_long_log_line() -> None:
    """Verify a log line wider than the panel shows whole, across several output lines."""
    # Given a log line of 300 characters without a space to break at
    line = "x" * 300
    log = TaskLog(task="api", stream="stdout", lines=[line])

    # When rendering
    output = _render(_job(allocations=[_alloc(ports=[], tasks=[], logs=[log])]))

    # Then no character is lost, and the panel keeps its width
    assert (
        output.count("x")
        - _render(_job(allocations=[_alloc(ports=[], tasks=[], logs=[])])).count("x")
        == 300
    )
    assert max(len(row) for row in output.splitlines()) == 80


@pytest.mark.parametrize(
    ("job", "expected"),
    [
        (_job(allocations=[]), NO_ALLOCATIONS_TEXT),
        (replace(_job(), urls=None, urls_complete=False), URLS_UNKNOWN_TEXT),
        (replace(_job(), urls_complete=False), URLS_INCOMPLETE_TEXT),
        (
            _job(allocations=[_alloc(logs=[TaskLog(task="sonarr", stream="stdout", lines=None)])]),
            LOG_UNAVAILABLE_TEXT,
        ),
    ],
    ids=["no-allocations", "urls-unknown", "urls-incomplete", "log-unreadable"],
)
def test_render_states_missing_data(job: JobDetail, expected: str) -> None:
    """Verify missing data reads as unknown rather than as empty."""
    # When rendering
    output = _render(job)

    # Then the panel says what is missing
    assert expected in output


@pytest.mark.parametrize(
    ("cpu_mhz", "memory_bytes", "memory_limit_bytes", "expected"),
    [
        pytest.param(42.0, 310 * MIB, None, ["42 MHz", "310 MiB"], id="no-memory-limit"),
        pytest.param(42.0, None, 1024 * MIB, ["42 MHz", "-"], id="memory-unknown"),
        pytest.param(None, 310 * MIB, None, ["-", "310 MiB"], id="cpu-unknown"),
    ],
)
def test_render_shows_known_part_of_usage(
    cpu_mhz: float | None,
    memory_bytes: int | None,
    memory_limit_bytes: int | None,
    expected: list[str],
) -> None:
    """Verify an unknown usage figure reads as a dash and leaves the known ones in place."""
    # Given a running task that lacks one of its figures
    usage = replace(
        task_usage_row(),
        cpu_mhz=cpu_mhz,
        memory_bytes=memory_bytes,
        memory_limit_bytes=memory_limit_bytes,
    )
    tasks = [TaskRow(name="sonarr-main", state="running", usage=usage)]

    # When rendering
    output = _render(_job(allocations=[_alloc(tasks=tasks)]))

    # Then the CPU and memory cells end the task's row with what is known
    row = next(line for line in output.splitlines() if "sonarr-main" in line)
    assert re.split(r"\s{2,}", row.strip("│ "))[-2:] == expected


def test_render_indents_wrapped_log_rows() -> None:
    """Verify only the first row of a log line starts at the log margin."""
    # Given a line that wraps, followed by a short one
    log = TaskLog(task="api", stream="stdout", lines=["first " + "y" * 150, "second"])

    # When rendering
    output = _render(_job(allocations=[_alloc(ports=[], tasks=[], logs=[log])]))

    # Then both entries start in one column, and every wrapped row starts further right
    rows = [row.strip("│") for row in output.splitlines()]
    margin = next(row.index("first") for row in rows if "first" in row)
    assert next(row.index("second") for row in rows if "second" in row) == margin
    wrapped = [row.index("y") for row in rows if row.strip().startswith("y")]
    assert wrapped
    assert min(wrapped) > margin


def test_render_tells_log_streams_apart() -> None:
    """Verify a stderr block is headed as such, below the stdout block of the same task."""
    # Given a task with a line on each stream
    logs = [
        TaskLog(task="sonarr", stream="stdout", lines=["ready"]),
        TaskLog(task="sonarr", stream="stderr", lines=["disk full"]),
    ]

    # When rendering
    output = _render(_job(allocations=[_alloc(logs=logs)]))

    # Then only the second line stands below a heading that names stderr
    assert output.index("ready") < output.index("stderr") < output.index("disk full")


def test_render_omits_empty_blocks() -> None:
    """Verify no ports and an empty log leave out their headings."""
    # Given an allocation with no ports and an empty log
    log = TaskLog(task="sonarr", stream="stdout", lines=[])

    # When rendering
    output = _render(_job(allocations=[_alloc(ports=[], logs=[log])]))

    # Then neither the port table nor the log heading appears
    assert "ADDRESS" not in output
    assert "LOGS" not in output


def test_render_fits_long_task_name_on_one_line() -> None:
    """Verify a 28-character task name does not wrap at 80 columns."""
    # Given a task with a long name
    name = "audiobookshelf_ezbak_sidecar"
    tasks = [TaskRow(name=name, state="running", usage=task_usage_row(name))]

    # When rendering
    output = _render(_job(allocations=[_alloc(tasks=tasks)]))

    # Then the name, state, and usage share a line
    row = next(line for line in output.splitlines() if name in line)
    assert "running" in row
    assert "42 MHz" in row


def test_render_port_zero_shows_only_host() -> None:
    """Verify a port 0 row shows the host without a port."""
    # Given a port row with port 0
    ports = [PortRow(label=None, host="10.0.0.9", port=0, services=None)]

    # When rendering
    output = _render(_job(allocations=[_alloc(ports=ports)]))

    # Then the host shows without ":0" and services read unknown
    assert "10.0.0.9" in output
    assert "10.0.0.9:0" not in output
    assert "unknown" in output


@pytest.mark.parametrize(
    ("port", "expected"),
    [pytest.param(53, " -:53 ", id="with-port"), pytest.param(0, " - ", id="port-zero")],
)
def test_render_empty_host_shows_missing_mark(port: int, expected: str) -> None:
    """Verify an address without a host shows a dash for it and opens nothing."""
    # Given a port row whose host Nomad did not report
    ports = [PortRow(label="dns", host="", port=port, services=["resolver"])]
    console = capture_output(width=80)

    # When rendering
    render_job_details([_job(allocations=[_alloc(ports=ports)])], ui_url=NOMAD_TEST_ADDR)

    # Then the row shows the dash, and no link targets the port
    row = next(line for line in console.export_text(clear=False).splitlines() if "resolver" in line)
    assert expected in row
    assert f':{port}"' not in console.export_html()


@pytest.mark.parametrize(
    ("status", "run_start_ns", "shown"),
    [
        pytest.param("running", 10**9, True, id="running"),
        pytest.param("running", 0, False, id="running-without-start"),
        pytest.param("running", 10**20, False, id="start-ahead-of-local-clock"),
        pytest.param("pending", 10**9, False, id="pending"),
        pytest.param("failed", 10**9, False, id="failed"),
    ],
)
def test_render_shows_uptime_only_while_running(
    status: str, run_start_ns: int, *, shown: bool
) -> None:
    """Verify only a running allocation with a known start reads as up."""
    # Given an allocation in the given state
    alloc = replace(_alloc(), status=status, run_start_ns=run_start_ns)

    # When rendering
    output = _render(_job(allocations=[alloc]))

    # Then the uptime shows only when the allocation is up
    assert ("· up " in output) is shown


def test_render_keeps_links_in_table() -> None:
    """Verify the URL and the port address stay clickable in the rendered output."""
    # Given a job with a URL and a port
    console = capture_output(width=80)

    # When rendering
    render_job_details([_job()], ui_url=NOMAD_TEST_ADDR)

    # Then the recorded HTML links both targets, and only the visible text is part of the link
    html = console.export_html()
    links = dict(re.findall(r'<a [^>]*href="([^"]+)"[^>]*>([^<]*)</a>', html))
    assert links["https://sonarr.example.org"] == "https://sonarr.example.org"
    assert links["http://10.0.0.1:8080"] == "10.0.0.1:8080"
    assert f'href="{NOMAD_TEST_ADDR}/ui/clients/node-id-1"' in html


_UNTRUSTED = "[red]x[/red]\x1b[2J"


@pytest.mark.parametrize(
    "field", ["job", "group", "node", "task", "service", "port_label", "address", "log"]
)
def test_render_prints_cluster_text_literally(field: str) -> None:
    """Verify markup and escape sequences in any cluster-supplied text cannot act."""
    # Given one field holding markup and a clear-screen sequence
    job = _job()
    alloc = job.allocations[0]
    if field == "job":
        job = replace(job, name=_UNTRUSTED)
    elif field == "group":
        alloc = replace(alloc, group=_UNTRUSTED)
    elif field == "node":
        alloc = replace(alloc, node_name=_UNTRUSTED)
    elif field == "task":
        alloc = replace(alloc, tasks=[TaskRow(name=_UNTRUSTED, state="running", usage=None)])
    elif field == "service":
        alloc = replace(
            alloc, ports=[PortRow(label="web", host="h", port=80, services=[_UNTRUSTED])]
        )
    elif field == "port_label":
        alloc = replace(alloc, ports=[PortRow(label=_UNTRUSTED, host="h", port=80, services=None)])
    elif field == "log":
        log = TaskLog(task="sonarr", stream="stdout", lines=[_UNTRUSTED])
        alloc = replace(alloc, logs=[log])
    else:
        # Port 0 is drawn without address_link, which strips escapes itself
        alloc = replace(alloc, ports=[PortRow(label="web", host=_UNTRUSTED, port=0, services=None)])
    job = replace(job, allocations=[alloc])

    # When rendering
    output = _render(job)

    # Then the markup shows literally and the escape character is gone
    assert "[red]x[/red]" in output
    assert "\x1b" not in output
