"""Tests for the nd var commands."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from nd.cli import app
from nd.nomad import VariableConflictError, VariableLockedError
from nd.ui.prompts import PromptUnavailableError
from tests.builders import to_payload, variable, variable_metadata
from tests.helpers import NOMAD_TEST_ADDR, capture_output

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import respx

SECRET_VALUES = (
    "s3cret",
    "cluster-old",
    "file-new",
    "forbidden-value",
    "only-in-cluster",
    "unpushed-value",
)


@pytest.fixture
def _nomad(nomad_env: str) -> None:
    """Point the command at the mock cluster."""


@pytest.mark.usefixtures("_nomad")
def test_var_list_shows_each_state(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify list reports in sync, differs, not pushed, no file, and unknown variables."""
    # Given: spec files for three variables and a cluster with four variables, one forbidden
    variable_files("synced", "app/synced", {"api_key": "s3cret"})
    variable_files("changed", "app/changed", {"api_key": "file-new"})
    variable_files("unpushed", "app/unpushed", {"api_key": "unpushed-value"})
    cluster = {
        "app/synced": {"api_key": "s3cret"},
        "app/changed": {"api_key": "cluster-old"},
        "app/orphan": {"token": "only-in-cluster"},
    }
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata(path)) for path in [*cluster, "app/forbidden"]]
    )
    for path, items in cluster.items():
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(
            json=to_payload(variable(path, items))
        )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/forbidden").respond(403, text="denied")

    # When: listing as JSON
    result = typer_runner.invoke(app, ["var", "list", "--json"])

    # Then: each variable has its state, sorted by path, and no value is printed
    assert result.exit_code == 0
    states = [(row["path"], row["state"]) for row in json.loads(result.stdout)]
    assert states == [
        ("app/changed", "differs"),
        ("app/forbidden", "unknown"),
        ("app/orphan", "no file"),
        ("app/synced", "in sync"),
        ("app/unpushed", "not pushed"),
    ]
    assert not any(value in result.stdout for value in SECRET_VALUES)


@pytest.mark.usefixtures("_nomad")
def test_var_list_reads_each_variable_in_its_own_namespace(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify list with `*` reads each variable using the namespace the listing reported."""
    # Given: a wildcard listing that returns a variable in the "apps" namespace
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata("app/db", namespace="apps"))]
    )
    read = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/db").respond(
        json=to_payload(variable("app/db", {"k": "v"}, namespace="apps"))
    )

    # When: listing every namespace
    result = typer_runner.invoke(app, ["var", "list", "--namespace", "*", "--json"])

    # Then: the read named the variable's own namespace
    assert result.exit_code == 0
    assert read.calls.last.request.url.params["namespace"] == "apps"


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_list_name_keeps_matching_variables(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify list NAME shows only the variables whose path or spec file name matches."""
    # Given: two cluster variables
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata(path)) for path in ("app/web", "app/db")]
    )
    for path in ("app/web", "app/db"):
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(
            json=to_payload(variable(path, {"k": "v"}))
        )

    # When: naming one of them
    result = typer_runner.invoke(app, ["var", "list", "web", "--json"])

    # Then: only the match is listed
    assert result.exit_code == 0
    assert [row["path"] for row in json.loads(result.stdout)] == ["app/web"]


@pytest.fixture
def _web_variable(httpx2_mock: respx.Router) -> None:
    """Mock a cluster holding one variable, `nomad/jobs/web`."""
    path = "nomad/jobs/web"
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata(path))]
    )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(
        json=to_payload(variable(path, {"api_key": "s3cret"}))
    )


@pytest.mark.usefixtures("_nomad", "_web_variable")
def test_var_get_key_prints_raw_value(typer_runner) -> None:
    """Verify get NAME KEY writes the bare value with no trailing newline."""
    # When: getting one key
    result = typer_runner.invoke(app, ["var", "get", "web", "api_key"])

    # Then: stdout is exactly the value
    assert result.exit_code == 0
    assert result.stdout == "s3cret"


@pytest.mark.usefixtures("_nomad", "_web_variable")
def test_var_get_json_prints_path_namespace_and_items(typer_runner) -> None:
    """Verify get --json prints the variable's path, namespace, and items."""
    # When: getting the whole variable as JSON
    result = typer_runner.invoke(app, ["var", "get", "web", "--json"])

    # Then: the document has the documented shape
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "path": "nomad/jobs/web",
        "namespace": "default",
        "items": {"api_key": "s3cret"},
    }


@pytest.mark.usefixtures("_nomad", "_web_variable")
def test_var_get_missing_key_exits_1(typer_runner) -> None:
    """Verify get with an absent key exits 1 and prints nothing on stdout."""
    # When: asking for a key the variable lacks
    result = typer_runner.invoke(app, ["var", "get", "web", "nope"])

    # Then: it fails with a clean exit
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stdout == ""


@pytest.mark.usefixtures("_nomad")
def test_var_get_key_with_json_is_a_usage_error(typer_runner) -> None:
    """Verify get NAME KEY --json exits 2 before any request, since KEY prints a raw value."""
    # When: no route is mocked, so any request would raise
    result = typer_runner.invoke(app, ["var", "get", "web", "api_key", "--json"])

    # Then
    assert result.exit_code == 2


@pytest.mark.usefixtures("_nomad")
def test_var_get_wildcard_reads_in_the_variables_namespace(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify get with `*` reads the variable in the namespace the listing reported."""
    # Given: a wildcard listing with one variable in the "apps" namespace
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata("app/db", namespace="apps"))]
    )
    read = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/db").respond(
        json=to_payload(variable("app/db", {"k": "v"}, namespace="apps"))
    )

    # When
    result = typer_runner.invoke(app, ["var", "get", "db", "k", "--namespace", "*"])

    # Then
    assert result.exit_code == 0
    assert result.stdout == "v"
    assert read.calls.last.request.url.params["namespace"] == "apps"


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_get_cancelled_selection_reads_nothing(
    httpx2_mock: respx.Router, interactive_session, typer_runner
) -> None:
    """Verify cancelling the selection prompt exits 0 without reading a variable."""
    # Given: two variables that match, and a user who cancels the prompt
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata(path)) for path in ("app/web", "app/db")]
    )
    read = httpx2_mock.get(url__regex=rf"{NOMAD_TEST_ADDR}/v1/var/.*").respond(json={})
    interactive_session.choice = None

    # When
    result = typer_runner.invoke(app, ["var", "get", "app/"])

    # Then
    assert result.exit_code == 0
    assert not read.called


@pytest.mark.usefixtures("_nomad")
def test_var_get_without_match_exits_1(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify get with a name that matches nothing exits 1."""
    # Given: a cluster with one variable
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata("nomad/jobs/web"))]
    )

    # When: naming an unknown variable
    result = typer_runner.invoke(app, ["var", "get", "zzz"])

    # Then: it fails with a clean exit
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)


@pytest.mark.usefixtures("_nomad")
def test_var_get_spec_only_target_exits_1(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify get on a spec file whose variable is not in the cluster exits 1."""
    # Given: a spec file and an empty cluster
    variable_files("web", "nomad/jobs/web", {"api_key": "s3cret"})
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(json=[])

    # When: getting it
    result = typer_runner.invoke(app, ["var", "get", "web", "api_key"])

    # Then: it fails and prints no value
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "s3cret" not in result.stdout


def test_var_help_lists_subcommands(typer_runner) -> None:
    """Verify nd var --help lists its subcommands."""
    # When: asking for help
    result = typer_runner.invoke(app, ["var", "--help"])

    # Then: each subcommand is listed
    assert result.exit_code == 0
    assert all(name in result.stdout for name in ("list", "get", "set", "unset", "delete", "push"))


def _mock_read(httpx2_mock: respx.Router, path: str, items: dict[str, str] | None) -> None:
    """Mock the variable read: a 404 when `items` is None."""
    route = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}")
    if items is None:
        route.respond(404)
    else:
        route.respond(json=to_payload(variable(path, items)))


def _mock_write(httpx2_mock: respx.Router, path: str, items: dict[str, str]) -> respx.Route:
    """Mock the variable write and return its route."""
    return httpx2_mock.put(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(
        json=to_payload(variable(path, items, modify_index=11))
    )


def _sent(route: respx.Route) -> tuple[dict[str, str], str]:
    """Return the items and cas of the last request to `route`."""
    request = route.calls.last.request
    return json.loads(request.content)["Items"], request.url.params["cas"]


@pytest.mark.usefixtures("_nomad")
def test_var_set_merges_and_sends_cas(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify set merges into the current items and writes with the read ModifyIndex."""
    # Given: an existing variable at modify index 10
    _mock_read(httpx2_mock, "p", {"a": "1", "b": "2"})
    route = _mock_write(httpx2_mock, "p", {})

    # When: setting one key
    result = typer_runner.invoke(app, ["var", "set", "p", "a=9"])

    # Then: the other key is kept and cas is the read index
    assert result.exit_code == 0
    assert _sent(route) == ({"a": "9", "b": "2"}, "10")


@pytest.mark.usefixtures("_nomad")
def test_var_set_creates_with_cas_zero(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify set on a missing variable writes with cas 0."""
    # Given: no variable at the path
    _mock_read(httpx2_mock, "p", None)
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a=1"])

    # Then
    assert result.exit_code == 0
    assert _sent(route) == ({"a": "1"}, "0")


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_set_dry_run_shows_keys_and_writes_nothing(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify set --dry-run names the changed key, never prints its value, and never writes."""
    # Given
    _mock_read(httpx2_mock, "p", {"apikey": "1"})
    route = _mock_write(httpx2_mock, "p", {})
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "apikey=s3cret", "--dry-run"])

    # Then
    assert result.exit_code == 0
    assert not route.called
    text = console.export_text()
    assert "apikey" in text
    assert "s3cret" not in text
    assert "s3cret" not in result.output


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_set_unchanged_writes_nothing(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify set with values equal to the current ones sends no write."""
    # Given
    _mock_read(httpx2_mock, "p", {"a": "1"})
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a=1"])

    # Then
    assert result.exit_code == 0
    assert not route.called


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_set_locked_variable_fails_before_write(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify set on a locked variable raises VariableLockedError and sends no PUT."""
    # Given: a read that returns a lock
    payload = to_payload(variable("p", {"a": "1"}))
    payload["Lock"] = {"ID": "abc", "TTL": "15s"}
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(json=payload)
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a=2"])

    # Then
    assert result.exit_code == 1
    assert isinstance(result.exception, VariableLockedError)
    assert not route.called


@pytest.mark.usefixtures("_nomad")
def test_var_set_conflict_reports_path_without_values(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify a 409 is reported with the path and none of the conflicting items."""
    # Given: a write that conflicts and returns the other writer's items
    _mock_read(httpx2_mock, "p", {"a": "1"})
    httpx2_mock.put(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(
        409, json=to_payload(variable("p", {"a": "s3cret"}))
    )

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a=2"])

    # Then
    assert result.exit_code == 1
    assert isinstance(result.exception, VariableConflictError)
    assert "default/p" in str(result.exception)
    assert "s3cret" not in str(result.exception)


@pytest.mark.usefixtures("_nomad")
def test_var_set_bare_key_without_terminal_errors(typer_runner) -> None:
    """Verify a bare KEY off a terminal fails instead of writing an empty value."""
    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a"])

    # Then
    assert result.exit_code == 1
    assert isinstance(result.exception, PromptUnavailableError)


@pytest.mark.parametrize(
    ("argv", "env"),
    [
        (["var", "set", "p", "a=1", "--namespace", "*"], {}),
        (["var", "set", "p", "a=1"], {"NOMAD_NAMESPACE": "*"}),
        (["var", "set", "bad path!", "a=1"], {}),
        (["var", "unset", "p", "a", "--namespace", "*"], {}),
        (["var", "unset", "p", "a"], {"NOMAD_NAMESPACE": "*"}),
        (["var", "delete", "p", "--force", "--namespace", "*"], {}),
        (["var", "delete", "p", "--force"], {"NOMAD_NAMESPACE": "*"}),
    ],
)
@pytest.mark.usefixtures("_nomad")
def test_var_change_rejects_invalid_target_before_any_request(
    argv: list[str], env: dict[str, str], monkeypatch: pytest.MonkeyPatch, typer_runner
) -> None:
    """Verify set, unset, and delete exit 2 with no request for `*` or an invalid path."""
    # Given: the namespace may come from the environment
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    # When: no route is mocked, so any request would raise
    result = typer_runner.invoke(app, argv)

    # Then
    assert result.exit_code == 2


@pytest.mark.usefixtures("_nomad")
def test_var_set_reads_value_from_file(
    httpx2_mock: respx.Router, tmp_path: Path, typer_runner
) -> None:
    """Verify KEY=@FILE stores the file's text unchanged, line endings included."""
    # Given
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"line\r\nend\n")
    _mock_read(httpx2_mock, "p", None)
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", f"a=@{secret}"])

    # Then
    assert result.exit_code == 0
    assert _sent(route)[0] == {"a": "line\r\nend\n"}


@pytest.mark.usefixtures("_nomad")
def test_var_set_reads_value_from_stdin(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify KEY=- stores stdin exactly as read."""
    # Given
    _mock_read(httpx2_mock, "p", None)
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "set", "p", "a=-"], input="v\n")

    # Then
    assert result.exit_code == 0
    assert _sent(route)[0] == {"a": "v\n"}


@pytest.fixture
def _stored_variable(httpx2_mock: respx.Router) -> None:
    """Serve one cluster variable `p` with keys a and b."""
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(json=[to_payload(variable_metadata("p"))])
    _mock_read(httpx2_mock, "p", {"a": "1", "b": "2"})


@pytest.mark.usefixtures("_nomad", "_stored_variable")
def test_var_unset_removes_keys(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify unset writes the remaining items with the read ModifyIndex."""
    # Given
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "unset", "p", "a"])

    # Then
    assert result.exit_code == 0
    assert _sent(route) == ({"b": "2"}, "10")


@pytest.mark.usefixtures("_nomad", "_stored_variable")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_unset_missing_key_exits_1(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify unset of an absent key exits 1 and writes nothing."""
    # Given
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "unset", "p", "a", "zzz"])

    # Then
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not route.called


@pytest.mark.usefixtures("_nomad", "_stored_variable")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_unset_last_key(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify removing every key exits 1 before any write, since Nomad rejects empty items."""
    # Given
    route = _mock_write(httpx2_mock, "p", {})

    # When
    result = typer_runner.invoke(app, ["var", "unset", "p", "a", "b"])

    # Then
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not route.called


@pytest.mark.parametrize(
    ("argv", "file_items", "expect_warning"),
    [
        pytest.param(["set", "p", "b=9"], {"a": "1"}, True, id="set-differs-from-file"),
        pytest.param(["set", "p", "b=9"], {"a": "1", "b": "9"}, False, id="set-matches-file"),
        pytest.param(["unset", "p", "b"], {"a": "1", "b": "2"}, True, id="unset-differs-from-file"),
        pytest.param(["unset", "p", "b"], {"a": "1"}, False, id="unset-matches-file"),
    ],
)
@pytest.mark.usefixtures("_nomad", "_stored_variable")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_change_warns_only_when_result_differs_from_spec_file(
    argv: list[str],
    file_items: dict[str, str],
    expect_warning: bool,  # noqa: FBT001
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify set and unset warn about a spec file only when the result differs from it."""
    # Given: the variable p holds a=1 and b=2, and a spec file defines p
    variable_files("pfile", "p", file_items)
    _mock_write(httpx2_mock, "p", {})
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", *argv])

    # Then
    assert result.exit_code == 0
    assert ("pfile.nv.hcl" in console.export_text()) is expect_warning


@pytest.mark.usefixtures("_nomad", "_stored_variable")
def test_var_unset_warns_once_about_an_unreadable_spec_file(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify unset discovers spec files once, so a bad file's warning prints once."""
    # Given: an unparsable spec file next to the variable's directory
    directory = variable_files("ok", "other", {"a": "1"}).parent
    (directory / "broken.nv.hcl").write_text("path = = {\n", encoding="utf-8")
    _mock_write(httpx2_mock, "p", {})
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "unset", "p", "b"])

    # Then
    assert result.exit_code == 0
    assert console.export_text().count("broken.nv.hcl") == 1


@pytest.mark.parametrize(
    ("path", "expected_job_names"), [("nomad/jobs/web", ["web"]), ("secret/x", [])]
)
@pytest.mark.usefixtures("_nomad")
def test_var_set_names_the_job_that_reads_the_variable(
    path: str,
    expected_job_names: list[str],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify a write under nomad/jobs/ names its job and any other path names none."""
    # Given
    _mock_read(httpx2_mock, path, None)
    _mock_write(httpx2_mock, path, {})
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "set", path, "a=1"])

    # Then
    assert result.exit_code == 0
    text = console.export_text()
    assert [name for name in ("web",) if f"Job '{name}'" in text] == expected_job_names


@pytest.mark.usefixtures("_nomad")
def test_var_push_writes_to_default_when_file_has_no_namespace(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
    typer_runner,
) -> None:
    """Verify push writes a spec without a namespace to `default`, not the configured one."""
    # Given: a configured namespace "apps" and a spec file that sets none
    monkeypatch.setenv("NOMAD_NAMESPACE", "apps")
    variable_files("web", "app/web", {"a": "1"})
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(404)
    route = _mock_write(httpx2_mock, "app/web", {})

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--force"])

    # Then: the write targets the default namespace with cas 0
    assert result.exit_code == 0
    assert route.calls.last.request.url.params["namespace"] == "default"
    assert _sent(route) == ({"a": "1"}, "0")


@pytest.mark.parametrize(
    ("arguments", "answer", "expected_write"),
    [
        pytest.param(["--force"], None, ({"a": "2"}, "10"), id="force"),
        pytest.param([], True, ({"a": "2"}, "10"), id="confirmed"),
        pytest.param([], False, None, id="declined"),
    ],
)
@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_push_removing_keys_needs_force_or_confirmation(
    arguments: list[str],
    answer: bool | None,  # noqa: FBT001
    expected_write: tuple[dict[str, str], str] | None,
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    request: pytest.FixtureRequest,
    typer_runner,
) -> None:
    """Verify a push that removes keys writes exactly the file's items only when allowed."""
    # Given: a cluster variable with a key the file lacks, and a terminal user only when one
    # answers the confirmation
    variable_files("web", "app/web", {"a": "2"})
    _mock_read(httpx2_mock, "app/web", {"a": "1", "old": "x"})
    route = _mock_write(httpx2_mock, "app/web", {})
    if answer is not None:
        request.getfixturevalue("interactive_session").choice = answer

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", *arguments])

    # Then: the write holds exactly the file's items, or nothing is written
    assert result.exit_code == 0
    if expected_write is None:
        assert not route.called
    else:
        assert _sent(route) == expected_write


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_push_skips_in_sync(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify push sends no write for a variable that already matches its file."""
    # Given
    variable_files("web", "app/web", {"a": "1"})
    _mock_read(httpx2_mock, "app/web", {"a": "1"})
    route = _mock_write(httpx2_mock, "app/web", {})

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--force"])

    # Then
    assert result.exit_code == 0
    assert not route.called


@pytest.mark.usefixtures("_nomad")
def test_var_push_one_failure_exits_1_and_others_write(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify a failed write exits 1 without stopping the other writes."""
    # Given: two new variables, one of which Nomad rejects
    variable_files("bad", "app/bad", {"a": "1"})
    variable_files("good", "app/good", {"a": "1"})
    for path in ("app/bad", "app/good"):
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(404)
    httpx2_mock.put(f"{NOMAD_TEST_ADDR}/v1/var/app/bad").respond(500, text="boom")
    good = _mock_write(httpx2_mock, "app/good", {})

    # When
    result = typer_runner.invoke(app, ["var", "push", "--all"])

    # Then
    assert result.exit_code == 1
    assert good.called


@pytest.mark.usefixtures("_nomad")
def test_var_push_all_without_prompt(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify --all writes every spec file without a terminal."""
    # Given: two new variables
    variable_files("one", "app/one", {"a": "1"})
    variable_files("two", "app/two", {"a": "1"})
    routes = []
    for path in ("app/one", "app/two"):
        httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/{path}").respond(404)
        routes.append(_mock_write(httpx2_mock, path, {}))

    # When
    result = typer_runner.invoke(app, ["var", "push", "--all"])

    # Then
    assert result.exit_code == 0
    assert all(route.called for route in routes)


@pytest.mark.usefixtures("_nomad")
def test_var_push_all_with_name_is_a_usage_error(typer_runner) -> None:
    """Verify --all together with NAME exits 2."""
    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--all"])

    # Then
    assert result.exit_code == 2


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_push_dry_run_writes_nothing(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify push --dry-run sends no write."""
    # Given
    variable_files("web", "app/web", {"a": "2"})
    _mock_read(httpx2_mock, "app/web", {"a": "1"})
    route = _mock_write(httpx2_mock, "app/web", {})

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--dry-run"])

    # Then
    assert result.exit_code == 0
    assert not route.called


@pytest.fixture
def _listed_variable(httpx2_mock: respx.Router) -> None:
    """Mock the cluster listing with the variable `app/web`."""
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata("app/web"))]
    )


@pytest.mark.usefixtures("_nomad", "_listed_variable")
def test_var_delete_confirms_and_sends_cas(
    httpx2_mock: respx.Router, interactive_session, typer_runner
) -> None:
    """Verify delete asks first, then deletes with the listed ModifyIndex."""
    # Given: a user who answers Yes
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)
    interactive_session.choice = True

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web"])

    # Then
    assert result.exit_code == 0
    assert route.calls.last.request.url.params["cas"] == "10"


@pytest.mark.parametrize(
    ("arguments", "answer", "deleted"),
    [
        pytest.param(["--force"], None, True, id="force"),
        pytest.param([], False, False, id="declined"),
    ],
)
@pytest.mark.usefixtures("_nomad", "_listed_variable")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_delete_needs_force_or_confirmation(
    arguments: list[str],
    answer: bool | None,  # noqa: FBT001
    deleted: bool,  # noqa: FBT001
    httpx2_mock: respx.Router,
    request: pytest.FixtureRequest,
    typer_runner,
) -> None:
    """Verify --force deletes without a terminal and answering No deletes nothing."""
    # Given: a terminal user only when one answers the confirmation
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)
    if answer is not None:
        request.getfixturevalue("interactive_session").choice = answer

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web", *arguments])

    # Then
    assert result.exit_code == 0
    assert route.called is deleted


@pytest.mark.usefixtures("_nomad", "_listed_variable")
def test_var_delete_keeps_spec_file(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify deleting a variable leaves its spec file on disk."""
    # Given
    spec_file = variable_files("web", "app/web", {"a": "1"})
    httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web", "--force"])

    # Then
    assert result.exit_code == 0
    assert spec_file.exists()


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_delete_ignores_variables_missing_from_cluster(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify a spec file with no cluster variable gives nothing to delete and exits 0."""
    # Given: only a spec file
    variable_files("web", "app/web", {"a": "1"})
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(json=[])
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web", "--force"])

    # Then
    assert result.exit_code == 0
    assert not route.called


@pytest.mark.usefixtures("_nomad")
def test_var_delete_one_failure_exits_1_and_others_delete(
    httpx2_mock: respx.Router, interactive_session, typer_runner
) -> None:
    """Verify a conflicting delete exits 1 without stopping the next one, and shows no value."""
    # Given: two cluster variables, the first of which changed since it was listed
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(
        json=[to_payload(variable_metadata(path)) for path in ("app/a", "app/b")]
    )
    httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/a").respond(
        409, json=to_payload(variable("app/a", {"k": "s3cret"}))
    )
    _mock_read(httpx2_mock, "app/a", {"k": "s3cret"})
    second = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/b").respond(204)
    console = capture_output()
    interactive_session.choices = None

    # When: selecting both variables
    result = typer_runner.invoke(app, ["var", "delete", "app/", "--force"])

    # Then: the second delete was sent, the exit code is 1, and no value is shown
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert second.called
    assert "failed" in console.export_text()
    assert "s3cret" not in console.export_text()


_LOCK = {"ID": "abc", "TTL": "15s"}


@pytest.mark.usefixtures("_nomad")
def test_var_delete_locked_variable_reports_the_lock(
    httpx2_mock: respx.Router, typer_runner
) -> None:
    """Verify deleting a variable listed with a lock fails its row and says a lock holds it."""
    # Given: a variable locked before it was listed
    listed = to_payload(variable_metadata("app/web"))
    listed["Lock"] = _LOCK
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").respond(json=[listed])
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web", "--force"])

    # Then: the row fails and names the lock
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "held by a lock" in console.export_text()


@pytest.mark.usefixtures("_nomad", "_listed_variable")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_delete_dry_run_sends_no_delete(httpx2_mock: respx.Router, typer_runner) -> None:
    """Verify delete --dry-run sends no DELETE and needs no confirmation."""
    # Given
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)

    # When
    result = typer_runner.invoke(app, ["var", "delete", "web", "--dry-run"])

    # Then
    assert result.exit_code == 0
    assert not route.called


@pytest.mark.usefixtures("_nomad", "_listed_variable")
def test_var_delete_selects_by_spec_file_name(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify NAME matches a spec file name as well as the variable path."""
    # Given: a spec file named "frontend" for the variable app/web
    variable_files("frontend", "app/web", {"a": "1"})
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(204)

    # When: the name is only in the file name
    result = typer_runner.invoke(app, ["var", "delete", "frontend", "--force"])

    # Then
    assert result.exit_code == 0
    assert route.called


@pytest.mark.usefixtures("_nomad")
def test_var_push_conflict_fails_the_row_without_values(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify a 409 on push fails that variable and never prints the conflicting items."""
    # Given: a write that conflicts and returns another writer's secret
    variable_files("web", "app/web", {"a": "2"})
    _mock_read(httpx2_mock, "app/web", {"a": "1"})
    httpx2_mock.put(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(
        409, json=to_payload(variable("app/web", {"a": "s3cret"}))
    )
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--force"])

    # Then
    assert result.exit_code == 1
    assert "failed" in console.export_text()
    assert "s3cret" not in console.export_text()


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_push_namespace_only_filters_specs(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify --namespace selects which specs are pushed; each writes to its own namespace."""
    # Given: one spec in the default namespace and one in apps
    plain_file = variable_files("plain", "app/plain", {"a": "1"})
    (plain_file.parent / "scoped.nv.hcl").write_text(
        'path = "app/scoped"\nnamespace = "apps"\nitems {\n  a = "1"\n}\n', encoding="utf-8"
    )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/scoped").respond(404)
    route = _mock_write(httpx2_mock, "app/scoped", {})
    other = _mock_write(httpx2_mock, "app/plain", {})

    # When
    result = typer_runner.invoke(app, ["var", "push", "--namespace", "apps", "--all", "--force"])

    # Then
    assert result.exit_code == 0
    assert route.calls.last.request.url.params["namespace"] == "apps"
    assert not other.called


@pytest.mark.usefixtures("_nomad")
@pytest.mark.httpx2(assert_all_called=False)
def test_var_push_locked_variable_fails_its_row(
    variable_files: Callable[[str, str, dict[str, str]], Path],
    httpx2_mock: respx.Router,
    typer_runner,
) -> None:
    """Verify a locked variable fails its row, exits 1, and is never written."""
    # Given: a read that returns a lock
    variable_files("web", "app/web", {"a": "2"})
    payload = to_payload(variable("app/web", {"a": "1"}))
    payload["Lock"] = {"ID": "abc", "TTL": "15s"}
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/app/web").respond(json=payload)
    route = _mock_write(httpx2_mock, "app/web", {})
    console = capture_output()

    # When
    result = typer_runner.invoke(app, ["var", "push", "web", "--force"])

    # Then
    assert result.exit_code == 1
    assert not route.called
    assert "held by a lock" in console.export_text()
