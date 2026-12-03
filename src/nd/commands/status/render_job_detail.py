"""Rich rendering for ``nd status NAME``: one panel per job with its allocations."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nclutils import pp
from rich.console import Group
from rich.padding import Padding
from rich.text import Text

from nd.commands.status.job_detail import repeated_names
from nd.ui import text
from nd.ui.duration import fmt_uptime
from nd.ui.links import WebUi, address_link, url_link
from nd.ui.panels import status_table, titled_panel
from nd.ui.styles import status_cell
from nd.ui.units import fmt_bytes, fmt_mhz

if TYPE_CHECKING:
    from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
    from rich.panel import Panel
    from rich.table import Table

    from nd.commands.status.job_detail import (
        AllocDetail,
        JobDetail,
        PortRow,
        TaskLog,
        TaskRow,
    )

NO_ALLOCATIONS_TEXT = "No current allocations"
URLS_UNKNOWN_TEXT = "URLs unknown"
URLS_INCOMPLETE_TEXT = "some URLs unknown"
LOG_UNAVAILABLE_TEXT = "log unavailable"

_MISSING = "[dim]-[/]"
_UNKNOWN = "[dim]unknown[/]"
_SECTION_INDENT = (0, 0, 0, 2)
_WRAPPED_LOG_INDENT = 2


def _usage_cells(task: TaskRow) -> tuple[str, str]:
    """Format the CPU and memory cells; a figure that is unknown or not measured is a dash."""
    usage = task.usage
    if usage is None:
        return _MISSING, _MISSING
    cpu = _MISSING if usage.cpu_mhz is None else fmt_mhz(usage.cpu_mhz)
    if usage.memory_bytes is None:
        return cpu, _MISSING
    memory = fmt_bytes(usage.memory_bytes)
    if usage.memory_limit_bytes is not None:
        memory = f"{memory} / {fmt_bytes(usage.memory_limit_bytes)}"
    return cpu, memory


def _address_cell(port: PortRow) -> Text:
    host = text.strip_terminal_controls(port.host)
    if not host:
        # A link needs a host
        address = Text.from_markup(_MISSING)
        return address.append(f":{port.port}") if port.port else address
    # Port 0 means the port is not assigned, so only the host is meaningful
    return address_link(host=port.host, port=port.port) if port.port else Text(host)


def _service_cell(services: list[str] | None) -> str:
    if services is None:
        return _UNKNOWN
    if not services:
        return _MISSING
    return ", ".join(text.untrusted_markup(service) for service in services)


def _section_table(*headers: str) -> Table:
    table = status_table(*headers, overflow="fold")
    # Without the box's edge rows, sections are separated by exactly one blank line
    table.show_edge = False
    return table


def _port_table(ports: list[PortRow]) -> RenderableType:
    table = _section_table("PORT", "ADDRESS", "SERVICE")
    for port in ports:
        label = _MISSING if port.label is None else text.untrusted_markup(port.label)
        table.add_row(label, _address_cell(port), _service_cell(port.services))
    return Padding(table, _SECTION_INDENT)


def _task_table(tasks: list[TaskRow]) -> RenderableType:
    table = _section_table("TASK", "STATE", "CPU", "MEMORY")
    for task in tasks:
        cpu, memory = _usage_cells(task)
        table.add_row(text.untrusted_markup(task.name), status_cell(task.state), cpu, memory)
    return Padding(table, _SECTION_INDENT)


@dataclass(frozen=True)
class _LogLine:
    """One log line whose wrapped rows are indented, so each entry's start stands out."""

    content: Text

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        if self.content.cell_len <= options.max_width:
            yield self.content
            return
        row_width = max(1, options.max_width - _WRAPPED_LOG_INDENT)
        first, *wrapped = self.content.wrap(console, row_width)
        yield first
        for row in wrapped:
            yield Padding(row, (0, 0, 0, _WRAPPED_LOG_INDENT))


def _log_block(log: TaskLog) -> RenderableType | None:
    """Draw one stream's heading and lines; an empty log draws nothing."""
    if log.lines is not None and not log.lines:
        return None
    heading = f"LOGS {text.untrusted_markup(log.task)}"
    if log.stream == "stderr":
        heading += " stderr"
    if log.lines is None:
        return Group(f"[bold]{heading}[/]", f"[dim]{LOG_UNAVAILABLE_TEXT}[/]")
    lines = [
        _LogLine(Text(text.strip_terminal_controls(line).expandtabs(), overflow="fold"))
        for line in log.lines
    ]
    return Group(f"[bold]{heading}[/]", *lines)


def _alloc_heading(alloc: AllocDetail, web: WebUi, now_s: float) -> Text:
    parts = [
        text.untrusted_markup(alloc.group),
        text.short_id(alloc.alloc_id),
        web.node(node_id=alloc.node_id, label=alloc.node_name),
    ]
    if alloc.status != "running":
        parts.append(status_cell(alloc.status))
    # A node's clock can run ahead of this one, and a start in the future has no uptime
    elif 0 < alloc.run_start_ns <= now_s * 10**9:
        parts.append(f"up {fmt_uptime(submit_time_ns=alloc.run_start_ns, now_s=now_s)}")
    # Crop rather than wrap, so a long group or node name keeps the heading on one line
    heading = Text.from_markup(f"[bold]{' · '.join(parts)}[/]")
    heading.no_wrap = True
    heading.overflow = "crop"
    return heading


def _alloc_sections(alloc: AllocDetail, web: WebUi, now_s: float) -> list[RenderableType]:
    sections: list[RenderableType] = [_alloc_heading(alloc=alloc, web=web, now_s=now_s)]
    if alloc.ports:
        sections.append(_port_table(alloc.ports))
    if alloc.tasks:
        sections.append(_task_table(alloc.tasks))
    for log in alloc.logs:
        block = _log_block(log)
        if block is not None:
            sections.append(Padding(block, _SECTION_INDENT))
    return sections


def _job_body(job: JobDetail, web: WebUi, now_s: float) -> RenderableType:
    sections: list[RenderableType] = []
    if job.urls is None:
        sections.append(f"[dim]{URLS_UNKNOWN_TEXT}[/]")
    elif job.urls:
        urls: list[RenderableType] = [url_link(url) for url in job.urls]
        if not job.urls_complete:
            urls.append(f"[dim]{URLS_INCOMPLETE_TEXT}[/]")
        sections.append(Group(*urls))
    if not job.allocations:
        sections.append(f"[dim]{NO_ALLOCATIONS_TEXT}[/]")
    for alloc in job.allocations:
        sections.extend(_alloc_sections(alloc=alloc, web=web, now_s=now_s))
    # One blank line between sections, none after the last
    spaced = [part for section in sections for part in ("", section)][1:]
    return Group(*spaced)


def _job_panel(job: JobDetail, web: WebUi, now_s: float, *, show_namespace: bool) -> Panel:
    namespace = f" ({text.untrusted_markup(job.namespace)})" if show_namespace else ""
    name = web.job(job_id=job.job_id, label=job.name, namespace=job.namespace)
    title = f"{name}{namespace} · {text.untrusted_markup(job.type)} · {status_cell(job.status)}"
    return titled_panel(body=_job_body(job=job, web=web, now_s=now_s), title=title, expand=True)


def render_job_details(jobs: list[JobDetail], *, ui_url: str) -> None:
    """Print one panel per job with its URLs, allocations, tasks, and recent logs.

    Args:
        jobs: The jobs to show, in display order.
        ui_url: Base URL of the Nomad web UI, for job and node links.
    """
    web = WebUi(ui_url)
    now_s = time.time()
    repeated = repeated_names(job.name for job in jobs)
    for job in jobs:
        panel = _job_panel(job=job, web=web, now_s=now_s, show_namespace=job.name in repeated)
        pp.console().print(panel)
