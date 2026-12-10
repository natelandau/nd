"""Rich rendering for ``nd var``."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from nclutils import pp

from nd.commands.var.report import KeyChange, ResultStatus, VariableState
from nd.constants import DEFAULT_NAMESPACE
from nd.ui.duration import fmt_age
from nd.ui.links import file_link
from nd.ui.panels import status_table, titled_panel
from nd.ui.styles import (
    MARK_ADDED,
    MARK_CHANGED,
    MARK_FAILED,
    MARK_NEUTRAL,
    MARK_OK,
    MARK_REMOVED,
    MARK_TO_ADD,
    MARK_TO_REMOVE,
    MARK_UNKNOWN,
    muted,
)
from nd.ui.text import untrusted_markup

if TYPE_CHECKING:
    from nd.commands.var.report import VariableResult, VariableRow
    from nd.nomad.models.variable import Variable
    from nd.ui.links import WebUi

_STATE_MARKUP: dict[VariableState, str] = {
    VariableState.IN_SYNC: MARK_OK,
    VariableState.DIFFERS: MARK_CHANGED,
    VariableState.NOT_PUSHED: MARK_TO_ADD,
    VariableState.NO_FILE: MARK_NEUTRAL,
    VariableState.UNKNOWN: MARK_UNKNOWN,
}

_CHANGE_MARKUP: dict[KeyChange, str] = {
    KeyChange.ADDED: MARK_ADDED,
    KeyChange.CHANGED: MARK_CHANGED,
    KeyChange.REMOVED: MARK_REMOVED,
}


def _modified_cell(modified: datetime | None) -> str:
    """Return the time since `modified` as a compact duration, or a dim dash when unknown."""
    if modified is None:
        return muted("-")
    return fmt_age(modified, now=datetime.now(UTC))


def render_list(rows: list[VariableRow], *, ui: WebUi) -> None:
    """Print the variables table in a titled panel.

    Shows key names only, never values. When the rows span more than one namespace, each
    path is shown as ``namespace/path``.

    Args:
        rows: The variables to show.
        ui: Builds the job links into the Nomad web UI.
    """
    if not rows:
        pp.info("No variables found.")
        return
    table = status_table("PATH", "STATE", "KEYS", "JOB", "MODIFIED", overflow="fold")
    # A NAMESPACE column would not fit 80 columns, so the namespace prefixes the path instead
    shows_namespace = len({row.namespace for row in rows}) > 1
    for row in rows:
        path = untrusted_markup(f"{row.namespace}/{row.path}" if shows_namespace else row.path)
        if row.file is not None:
            path = file_link(Path(row.file), path)
        job = (
            ui.job(row.job, row.job, namespace=row.namespace) if row.job is not None else muted("-")
        )
        table.add_row(
            path,
            _STATE_MARKUP[row.state].format(row.state.value),
            untrusted_markup(", ".join(row.keys)),
            job,
            _modified_cell(row.modified),
        )
    pp.console().print(titled_panel(table, "Variables"))


def render_changes(
    path: str,
    changes: dict[str, KeyChange],
    *,
    namespace: str = DEFAULT_NAMESPACE,
    dry_run: bool,
) -> None:
    """Print one line per changed key, naming keys only and never values.

    Args:
        path: The variable path, shown in the panel title.
        namespace: The variable namespace, shown in the title unless it is `default`.
        changes: The key changes to show.
        dry_run: Whether nothing was written, so the title says so.
    """
    lines = [
        _CHANGE_MARKUP[change].format(untrusted_markup(key)) for key, change in changes.items()
    ]
    prefix = "Would change" if dry_run else "Changes to"
    shown = path if namespace == DEFAULT_NAMESPACE else f"{namespace}/{path}"
    pp.console().print(titled_panel("\n".join(lines), f"{prefix} {untrusted_markup(shown)}"))


_RESULT_MARKUP: dict[ResultStatus, str] = {
    ResultStatus.PUSHED: MARK_OK,
    ResultStatus.DELETED: MARK_OK,
    ResultStatus.WOULD_DELETE: MARK_TO_REMOVE,
    ResultStatus.IN_SYNC: MARK_NEUTRAL,
    ResultStatus.WOULD_PUSH: MARK_TO_ADD,
    ResultStatus.FAILED: MARK_FAILED,
}


def render_results(results: list[VariableResult], *, title: str) -> None:
    """Print one row per variable with its outcome; a failure shows its message.

    Args:
        results: The outcome of each variable, in the order to show.
        title: The panel title, such as ``Push``.
    """
    table = status_table("PATH", "NAMESPACE", "RESULT", overflow="fold")
    for result in results:
        label = result.status.value
        if result.status is ResultStatus.FAILED:
            label = f"{label}: {untrusted_markup(result.error)}"
        table.add_row(
            untrusted_markup(result.path),
            untrusted_markup(result.namespace),
            _RESULT_MARKUP[result.status].format(label),
        )
    pp.console().print(titled_panel(table, title))


def render_variable(variable: Variable) -> None:
    """Print a variable's items as a KEY and VALUE table.

    Args:
        variable: The variable to show, values included.
    """
    table = status_table("KEY", "VALUE", overflow="fold")
    for key, value in variable.items.items():
        table.add_row(untrusted_markup(key), untrusted_markup(value))
    pp.console().print(titled_panel(table, untrusted_markup(variable.path)))
