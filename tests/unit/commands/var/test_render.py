"""Tests for variable rendering."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from nd.commands.var.render import render_list
from nd.commands.var.report import VariableRow, VariableState
from nd.ui.links import WebUi
from tests.helpers import NOMAD_TEST_ADDR, capture_output


def test_render_list_shows_each_row() -> None:
    """Verify each row's path, state, and key names appear in the table."""
    # Given: rows in different states, one with a file and job, one without
    rows = [
        VariableRow(
            path="nomad/jobs/web",
            namespace="default",
            state=VariableState.IN_SYNC,
            keys=("api_key", "db_url"),
            job="web",
            modified=datetime(2026, 1, 1, tzinfo=UTC),
            file=str(Path("/vars/web.nv.hcl")),
        ),
        VariableRow(
            path="shared/config",
            namespace="default",
            state=VariableState.NO_FILE,
            keys=("token",),
            job=None,
            modified=None,
            file=None,
        ),
    ]
    console = capture_output()

    # When: rendering the list
    render_list(rows, ui=WebUi(NOMAD_TEST_ADDR))

    # Then: every row's path, state text, and key names are shown
    text = console.export_text()
    for expected in (
        "nomad/jobs/web",
        "in sync",
        "api_key",
        "db_url",
        "shared/config",
        "no file",
        "token",
    ):
        assert expected in text


@pytest.mark.parametrize(
    ("namespaces", "expected_paths"),
    [
        pytest.param(("default", "default"), ("app/a", "app/b"), id="one-namespace"),
        pytest.param(("apps", "default"), ("apps/app/a", "default/app/b"), id="many-namespaces"),
    ],
)
def test_render_list_names_the_namespace_when_rows_span_several(
    namespaces: tuple[str, str], expected_paths: tuple[str, str]
) -> None:
    """Verify the path cell starts with the namespace only when rows span several namespaces."""
    # Given: two rows, in one namespace or in two
    rows = [
        VariableRow(
            path=path,
            namespace=namespace,
            state=VariableState.NO_FILE,
            keys=("k",),
            job=None,
            modified=None,
            file=None,
        )
        for path, namespace in zip(("app/a", "app/b"), namespaces, strict=True)
    ]
    console = capture_output(width=80)

    # When
    render_list(rows, ui=WebUi(NOMAD_TEST_ADDR))

    # Then: each row's path cell is shown as expected, on one line
    lines = console.export_text().splitlines()
    for expected in expected_paths:
        assert any(line.split()[1:2] == [expected] for line in lines if len(line.split()) > 1)
