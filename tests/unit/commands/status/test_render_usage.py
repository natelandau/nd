"""Tests for the resource usage view rendering."""

import pytest

from nd.commands.status.render_usage import render_usage, usage_view
from nd.commands.status.report import StatusReport, build_report
from nd.commands.status.usage import HostUsage, TaskUsage
from tests.builders import alloc_stub, job_stub, node_row, node_stub, nomad_config
from tests.helpers import GIB, capture_output


def _report() -> StatusReport:
    return build_report(
        nodes=[node_stub("nas01"), node_stub("pi")],
        jobs=[job_stub("sonarr")],
        allocs=[alloc_stub()],
        config=nomad_config(),
    )


def _host(name: str, *, tasks: list[TaskUsage] | None = None, available: bool = True) -> HostUsage:
    return HostUsage(
        node=node_row(name),
        stats_available=available,
        cpu_percent=42.0 if available else None,
        cpu_capacity_mhz=8000,
        memory_used_bytes=8 * GIB if available else None,
        memory_total_bytes=16 * GIB if available else None,
        memory_allocated_fraction=0.5 if available else None,
        tasks=tasks or [],
    )


def _task(
    task: str = "app",
    *,
    job: str = "sonarr",
    memory: int | None = 2 * GIB,
    limit: int | None = 4 * GIB,
) -> TaskUsage:
    return TaskUsage(
        job_id=job,
        job_name=job,
        alloc_id="abcdef123456",
        task=task,
        show_alloc=False,
        cpu_mhz=1200.0 if memory is not None else None,
        memory_bytes=memory,
        memory_limit_bytes=limit,
    )


def test_render_usage_shows_unavailable_host() -> None:
    """Verify a host without stats shows a notice and no tasks."""
    # Given a host whose stats failed but which still lists a task
    console = capture_output(width=80)

    # When rendering
    render_usage(_report(), [_host("nas01", tasks=[_task("hidden")], available=False)])

    # Then the notice shows and the task does not
    text = console.export_text()
    assert "stats unavailable" in text
    assert "hidden" not in text


def test_render_usage_shows_dash_for_missing_task_stats() -> None:
    """Verify a task without stats renders dashes rather than zero."""
    # Given a task with no usage figures
    console = capture_output(width=80)
    task = _task(memory=None, limit=None)

    # When rendering
    render_usage(_report(), [_host("nas01", tasks=[task])])

    # Then its row shows dashes
    line = next(line for line in console.export_text().splitlines() if "sonarr / app" in line)
    assert line.count("-") >= 3


def test_render_usage_row_fits_80_columns() -> None:
    """Verify a task row with GiB values stays on one line at 80 columns."""
    # Given a task with GiB-range memory
    console = capture_output(width=80)
    task = _task("app", memory=3 * GIB, limit=4 * GIB)

    # When rendering
    render_usage(_report(), [_host("nas01", tasks=[task])])

    # Then job, CPU, MEM, and percentage share one line
    line = next(line for line in console.export_text().splitlines() if "sonarr / app" in line)
    assert "1.2 GHz" in line
    assert "3.0 GiB" in line
    assert "75%" in line


def test_render_usage_shows_server_only_and_idle_hosts() -> None:
    """Verify a server-only host and an idle client get their own notices."""
    # Given a server-only host and a client with no tasks
    console = capture_output(width=80)
    server = HostUsage(
        node=node_row("srv", link_id=None),
        stats_available=False,
        cpu_percent=None,
        cpu_capacity_mhz=None,
        memory_used_bytes=None,
        memory_total_bytes=None,
        memory_allocated_fraction=None,
        tasks=[],
    )

    # When rendering
    render_usage(_report(), [_host("nas01"), server])

    # Then both notices appear
    text = console.export_text()
    assert "No running tasks" in text
    assert "Server only, runs no jobs" in text


def test_render_usage_shows_footer_above_hosts() -> None:
    """Verify the footer renders above the host panels, where a short terminal still shows it."""
    # Given a view with a footer
    console = capture_output(width=80)

    # When printing it
    console.print(usage_view(_report(), [_host("nas01")], footer="refresh failed"))

    # Then the footer shows before the first host
    text = console.export_text()
    assert text.index("refresh failed") < text.index("nas01")


def test_render_usage_full_host_figures_fit_80_columns() -> None:
    """Verify a long host name with three-digit percentages keeps every figure at 80 columns."""
    # Given a 14-character host at full CPU, 99% of 128 GiB, and fully allocated
    console = capture_output(width=80)
    host = HostUsage(
        node=node_row("worker-node-03"),
        stats_available=True,
        cpu_percent=100.0,
        cpu_capacity_mhz=8000,
        memory_used_bytes=int(128 * GIB * 0.99),
        memory_total_bytes=128 * GIB,
        memory_allocated_fraction=1.0,
        tasks=[_task()],
    )

    # When rendering
    render_usage(_report(), [host])

    # Then the percentages, total, and allocated share are all intact
    text = console.export_text()
    assert "100%" in text
    assert "99%" in text
    assert "128 GiB" in text
    assert "100% allocated" in text


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        pytest.param(_task("app", job="plex"), "plex / app", id="different-names"),
        pytest.param(_task("plex", job="plex"), "plex ", id="same-name"),
    ],
)
def test_render_usage_job_cell_names_task_only_when_it_differs(
    task: TaskUsage, expected: str
) -> None:
    """Verify a task named after its job shows the name once."""
    # Given a host running the task
    console = capture_output(width=80)

    # When rendering
    render_usage(_report(), [_host("nas01", tasks=[task])])

    # Then the cell reads as expected and never repeats the job
    text = console.export_text()
    assert expected in text
    assert "plex / plex" not in text


def test_render_usage_shows_markup_in_job_and_task_names_literally() -> None:
    """Verify job and task names that look like Rich markup print as written."""
    # Given a task and job whose names contain markup
    console = capture_output(width=80)
    task = _task("[red]task", job="[red]job")

    # When rendering
    render_usage(_report(), [_host("nas01", tasks=[task])])

    # Then both names show with their brackets
    text = console.export_text()
    assert "[red]job / [red]task" in text
