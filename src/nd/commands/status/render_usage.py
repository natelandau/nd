"""Rich rendering for ``nd status --usage``: one panel per host with live CPU and memory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nclutils import pp
from rich.console import Group

from nd.commands.status.render import banner, host_styles
from nd.ui import text
from nd.ui.links import WebUi
from nd.ui.panels import status_table, titled_panel
from nd.ui.styles import STATUS_DOT, meter, usage_style
from nd.ui.units import fmt_bytes, fmt_mhz

if TYPE_CHECKING:
    from rich.console import RenderableType
    from rich.panel import Panel
    from rich.table import Table

    from nd.commands.status.report import StatusReport
    from nd.commands.status.usage import HostUsage, TaskUsage

_MISSING = "[dim]-[/]"
_MEM_LIMIT_METER_WIDTH = 8
_TITLE_METER_WIDTH = 6


def _percent(fraction: float) -> str:
    return f"{fraction * 100:.0f}%"


def _meter_with_percent(fraction: float | None, *, width: int) -> str:
    """Render a meter followed by its percentage, or a dim dash when the fraction is unknown."""
    if fraction is None:
        return _MISSING
    return f"{meter(fraction, width=width)} [{usage_style(fraction)}]{_percent(fraction)}[/]"


def _host_title(host: HostUsage, web: WebUi) -> str:
    """Build the host title from its name and the CPU and memory meters only.

    The memory total and allocated share go in the body, so a long host name with
    three-digit percentages still fits in 80 columns.
    """
    glyph_style, _ = host_styles(host.node)
    linked = (
        web.node(node_id=host.node.link_id, label=host.node.name)
        if host.node.link_id
        else text.untrusted_markup(host.node.name)
    )
    title = f"[{glyph_style}]{STATUS_DOT}[/] {linked}"
    if not host.stats_available:
        return title

    parts = [title]
    if host.cpu_percent is not None:
        parts.append(f"CPU {_meter_with_percent(host.cpu_percent / 100, width=_TITLE_METER_WIDTH)}")
    parts.append(f"MEM {_meter_with_percent(host.memory_used_fraction, width=_TITLE_METER_WIDTH)}")
    return " · ".join(parts)


def _memory_summary(host: HostUsage) -> str | None:
    """Describe the host's memory total and allocated share, or None when both are unknown."""
    parts: list[str] = []
    if host.memory_total_bytes is not None:
        parts.append(f"of {fmt_bytes(host.memory_total_bytes)}")
    if host.memory_allocated_fraction is not None:
        parts.append(f"{_percent(host.memory_allocated_fraction)} allocated")
    return f"[dim]{' · '.join(parts)}[/]" if parts else None


def _job_cell(task: TaskUsage, web: WebUi) -> str:
    job = web.job(task.job_id, task.job_name)
    # A job with one task usually names the task after the job; repeating it wraps the cell
    cell = job if task.task == task.job_name else f"{job} / {text.untrusted_markup(task.task)}"
    if task.show_alloc:
        cell += f" ({text.short_id(task.alloc_id)})"
    return cell


def _host_body(host: HostUsage, web: WebUi) -> RenderableType:
    if host.node.link_id is None:
        return "[dim]Server only, runs no jobs[/]"
    if not host.stats_available:
        return "[dim]stats unavailable[/]"
    summary = _memory_summary(host)
    tasks = _task_table(host, web) if host.tasks else "[dim]No running tasks[/]"
    return tasks if summary is None else Group(summary, tasks)


def _task_table(host: HostUsage, web: WebUi) -> Table:
    table = status_table("JOB / TASK", "CPU", "MEM", "MEM LIMIT", overflow="fold")
    for task in host.tasks:
        table.add_row(
            _job_cell(task, web),
            _MISSING if task.cpu_mhz is None else fmt_mhz(task.cpu_mhz),
            _MISSING if task.memory_bytes is None else fmt_bytes(task.memory_bytes),
            _meter_with_percent(task.memory_limit_fraction, width=_MEM_LIMIT_METER_WIDTH),
        )
    return table


def _host_panel(host: HostUsage, web: WebUi) -> Panel:
    _, border_style = host_styles(host.node)
    return titled_panel(
        _host_body(host, web), _host_title(host, web), border_style=border_style, expand=True
    )


def usage_view(
    report: StatusReport, hosts: list[HostUsage], *, footer: str | None = None
) -> RenderableType:
    """Build the usage view: the banner, an optional footer, and one panel per host.

    One column, because half of a 120-column terminal cannot hold a task row.

    Args:
        report: Cluster snapshot for the banner and web UI links.
        hosts: Host usage in display order.
        footer: Optional notice under the banner, such as a failed refresh.

    Returns:
        RenderableType: The renderable to print or to hand to a live display.
    """
    web = WebUi(report.ui_url)
    parts: list[RenderableType] = [banner(report)]
    # A live display cuts off what overflows the terminal, so the footer goes above the hosts
    if footer is not None:
        parts.append(footer)
    if hosts:
        parts.extend(_host_panel(host, web) for host in hosts)
    else:
        parts.append(titled_panel("[dim]No hosts[/]", "Hosts", expand=True))
    return Group(*parts)


def render_usage(report: StatusReport, hosts: list[HostUsage]) -> None:
    """Print the usage view through the shared console."""
    pp.console().print(usage_view(report, hosts))
