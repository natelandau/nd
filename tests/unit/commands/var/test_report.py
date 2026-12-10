"""Tests for variable state, diff, assignment, and namespace logic."""

from datetime import UTC, datetime
from pathlib import Path

import msgspec
import pytest
import typer

from nd.commands.var.report import (
    Assignment,
    KeyChange,
    VariableState,
    build_list_rows,
    diff_items,
    job_for_path,
    parse_assignments,
    require_write_namespace,
    resolve_namespace,
)
from nd.commands.var.shared import VariableTarget
from nd.nomad.config import NomadConfig
from nd.varfiles import VariableSpec
from tests.builders import variable_metadata


def _spec(path: str, items: dict[str, str], namespace: str = "default") -> VariableSpec:
    """Build a spec file for `path`.

    Returns:
        VariableSpec: The spec.
    """
    return VariableSpec(
        file=Path(f"/specs/{path.replace('/', '_')}.nv.hcl"),
        path=path,
        namespace=namespace,
        items=items,
    )


def _target(
    path: str, *, spec: VariableSpec | None, in_cluster: bool, namespace: str = "default"
) -> VariableTarget:
    """Build a target for `path`, with cluster metadata when `in_cluster` is set.

    Returns:
        VariableTarget: The target.
    """
    return VariableTarget(
        namespace=namespace,
        path=path,
        spec=spec,
        metadata=variable_metadata(path, namespace=namespace) if in_cluster else None,
    )


@pytest.mark.parametrize(
    ("current", "desired", "expected"),
    [
        ({"a": "1"}, {"a": "1", "b": "2"}, {"b": KeyChange.ADDED}),
        ({"a": "1"}, {"a": "2"}, {"a": KeyChange.CHANGED}),
        ({"a": "1", "b": "2"}, {"a": "1"}, {"b": KeyChange.REMOVED}),
        ({"a": "1"}, {"a": "1"}, {}),
        (None, {"b": "1", "a": "2"}, {"a": KeyChange.ADDED, "b": KeyChange.ADDED}),
    ],
    ids=["added", "changed", "removed", "unchanged", "no-current"],
)
def test_diff_items(
    current: dict[str, str] | None, desired: dict[str, str], expected: dict[str, KeyChange]
) -> None:
    """Verify the diff reports changed keys only, sorted by key."""
    # When diffing
    result = diff_items(current, desired)

    # Then only changed keys are present, in key order
    assert result == expected
    assert list(result) == sorted(result)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("nomad/jobs/web/app", "web"),
        ("nomad/jobs/web", "web"),
        ("nomad/jobs", None),
        ("nomad/jobs/", None),
        ("secret/x", None),
    ],
)
def test_job_for_path(path: str, expected: str | None) -> None:
    """Verify the job name is the segment after nomad/jobs/."""
    # Given a variable path
    # When resolving its job
    result = job_for_path(path)

    # Then the job is the segment after nomad/jobs/, or None
    assert result == expected


@pytest.mark.parametrize(
    ("spec_items", "in_cluster", "cluster_items", "expected_state", "expected_keys"),
    [
        pytest.param({"a": "1"}, True, {"a": "1"}, VariableState.IN_SYNC, ("a",), id="in-sync"),
        pytest.param(
            {"a": "2"}, True, {"a": "1", "b": "2"}, VariableState.DIFFERS, ("a", "b"), id="differs"
        ),
        pytest.param({"z": "1"}, False, None, VariableState.NOT_PUSHED, ("z",), id="not-pushed"),
        pytest.param(None, True, {"k": "v"}, VariableState.NO_FILE, ("k",), id="no-file"),
        pytest.param({"a": "1"}, True, None, VariableState.UNKNOWN, (), id="unknown"),
    ],
)
def test_build_list_rows_state(
    spec_items: dict[str, str] | None,
    in_cluster: bool,  # noqa: FBT001
    cluster_items: dict[str, str] | None,
    expected_state: VariableState,
    expected_keys: tuple[str, ...],
) -> None:
    """Verify each spec/cluster combination maps to one state and key list."""
    # Given one variable with a spec file, a cluster copy whose items may be unreadable, or both
    path = "s/x"
    target = _target(
        path,
        spec=_spec(path, spec_items) if spec_items is not None else None,
        in_cluster=in_cluster,
    )
    items = {("default", path): cluster_items} if in_cluster else {}

    # When building rows
    (row,) = build_list_rows([target], items)

    # Then the state and keys match
    assert row.state == expected_state
    assert row.keys == expected_keys


def test_build_list_rows_details() -> None:
    """Verify each row carries its job, modified time, and spec file."""
    # Given a file-only variable and a cluster-only variable in another namespace
    spec = _spec("nomad/jobs/web", {"a": "1"})
    cluster_only = _target("nomad/jobs/api/x", spec=None, in_cluster=True, namespace="apps")
    targets = [cluster_only, _target(spec.path, spec=spec, in_cluster=False)]
    items = {("apps", "nomad/jobs/api/x"): {"k": "v"}}

    # When building rows
    rows = build_list_rows(targets, items)

    # Then each row has its job, modified time, and file
    assert [r.job for r in rows] == ["api", "web"]
    assert cluster_only.metadata is not None
    assert rows[0].modified == datetime.fromtimestamp(
        cluster_only.metadata.modify_time / 1e9, tz=UTC
    )
    assert rows[0].file is None
    assert rows[1].modified is None
    assert rows[1].file == str(spec.file)


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["a=1"], [Assignment(key="a", source="literal", argument="1")]),
        (["a=@f"], [Assignment(key="a", source="file", argument="f")]),
        (["a=-"], [Assignment(key="a", source="stdin", argument=None)]),
        (["a"], [Assignment(key="a", source="prompt", argument=None)]),
        (["a=x=y"], [Assignment(key="a", source="literal", argument="x=y")]),
    ],
)
def test_parse_assignments(arguments: list[str], expected: list[Assignment]) -> None:
    """Verify each argument form maps to its value source."""
    # Given command-line assignment arguments
    # When parsing them
    result = parse_assignments(arguments)

    # Then each has the expected key and source
    assert result == expected


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        pytest.param(["=secret"], "Argument 1", id="empty-key"),
        pytest.param(["apikey=secret", "apikey=2"], "apikey", id="repeat"),
        pytest.param(["apikey=-", "token=-"], "token", id="two-stdin"),
        pytest.param(["apikey=@"], "apikey", id="empty-file"),
    ],
)
def test_parse_assignments_rejects_invalid(arguments: list[str], named: str) -> None:
    """Verify invalid assignments raise a usage error that names the argument, never a value."""
    # Given an invalid assignment list
    # When parsing it
    with pytest.raises(typer.BadParameter) as exc_info:
        parse_assignments(arguments)

    # Then the message names the offending argument and omits the value
    assert named in exc_info.value.message
    assert "secret" not in exc_info.value.message


@pytest.mark.parametrize(
    ("flag", "config_namespace", "expected"),
    [("web", "cfg", "web"), (None, "cfg", "cfg"), (None, None, "default")],
)
def test_resolve_namespace(flag: str | None, config_namespace: str | None, expected: str) -> None:
    """Verify the flag wins over config, which wins over the default."""
    config = NomadConfig(namespace=config_namespace)
    assert resolve_namespace(flag, config) == expected


def test_require_write_namespace_rejects_wildcard() -> None:
    """Verify a wildcard namespace is refused and a named one is returned."""
    assert require_write_namespace("web") == "web"
    with pytest.raises(typer.BadParameter, match="pass --namespace NAME"):
        require_write_namespace("*")


def test_variable_row_encodes_to_json() -> None:
    """Verify a row encodes to JSON with the file as text."""
    # Given a row built from a spec file
    spec = _spec("s/x", {"a": "1"})
    (row,) = build_list_rows([_target(spec.path, spec=spec, in_cluster=False)], {})

    # When encoding it
    document = msgspec.json.decode(msgspec.json.encode(row))

    # Then the file is the absolute path as text
    assert document["file"] == str(spec.file.absolute())
