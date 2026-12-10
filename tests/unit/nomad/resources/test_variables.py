"""Tests for the variables resource."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal

import httpx  # respx-bundled; used to build sequenced mock responses
import pytest

from nd.nomad import VariableConflictError, VariableLockedError
from tests.builders import to_payload, variable, variable_metadata
from tests.helpers import NOMAD_TEST_ADDR, run_with_client

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import respx

    from nd.nomad import NomadClient


def test_variables_list_paginates_and_sends_prefix(httpx2_mock: respx.Router):
    """Verify variables.list follows pagination and sends the prefix."""
    # Given a two-page listing
    route = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/vars").mock(
        side_effect=[
            httpx.Response(
                200,
                json=[to_payload(variable_metadata("nomad/jobs/a"))],
                headers={"X-Nomad-Nexttoken": "t2"},
            ),
            httpx.Response(200, json=[to_payload(variable_metadata("nomad/jobs/b"))]),
        ]
    )

    # When listing with a prefix
    result = run_with_client(lambda client: client.variables.list(prefix="nomad/jobs"))

    # Then both pages decode and the prefix is URL-encoded in the request
    assert [v.path for v in result] == ["nomad/jobs/a", "nomad/jobs/b"]
    assert "prefix=nomad%2Fjobs" in str(route.calls[0].request.url)


def test_variables_read_returns_none_when_absent(httpx2_mock: respx.Router):
    """Verify variables.read returns None on a 404."""
    # Given a missing variable
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(404, text="variable not found")

    # When reading it
    result = run_with_client(lambda client: client.variables.read("p", namespace="default"))

    # Then nothing is returned
    assert result is None


def test_variables_read_decodes_items(httpx2_mock: respx.Router):
    """Verify variables.read decodes items and the optional lock."""
    # Given one plain and one locked variable
    locked = to_payload(variable("l", {"k": "v"})) | {"Lock": {"ID": "abc", "TTL": "15s"}}
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(
        json=to_payload(variable("p", {"k": "v"}))
    )
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/l").respond(json=locked)

    # When reading both
    plain = run_with_client(lambda client: client.variables.read("p", namespace="default"))
    lock_row = run_with_client(lambda client: client.variables.read("l", namespace="default"))

    # Then items decode and the lock appears only on the locked one
    assert plain is not None
    assert plain.items == {"k": "v"}
    assert plain.lock is None
    assert lock_row is not None
    assert lock_row.lock is not None
    assert lock_row.lock.id == "abc"


def test_variables_write_sends_cas_and_namespace(httpx2_mock: respx.Router):
    """Verify variables.write sends cas, namespace, and the variable body."""
    # Given a mocked write endpoint
    route = httpx2_mock.put(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(
        json=to_payload(variable("p", {"k": "v"}, namespace="apps"))
    )

    # When writing with cas=0
    result = run_with_client(
        lambda client: client.variables.write("p", {"k": "v"}, namespace="apps", cas=0)
    )

    # Then the query and body match and the stored variable is returned
    request = route.calls.last.request
    assert request.url.params["cas"] == "0"
    assert request.url.params["namespace"] == "apps"
    assert json.loads(request.content) == {"Namespace": "apps", "Path": "p", "Items": {"k": "v"}}
    assert result.namespace == "apps"


def test_variables_delete_sends_cas(httpx2_mock: respx.Router):
    """Verify variables.delete sends the cas index and namespace."""
    # Given a mocked delete endpoint
    route = httpx2_mock.delete(f"{NOMAD_TEST_ADDR}/v1/var/p").respond(204)

    # When deleting with cas=7
    run_with_client(lambda client: client.variables.delete("p", namespace="default", cas=7))

    # Then the request carries both query parameters
    url = route.calls.last.request.url
    assert url.path == "/v1/var/p"
    assert dict(url.params) == {"cas": "7", "namespace": "default"}


async def _write(client: NomadClient) -> object:
    return await client.variables.write("p", {"k": "new"}, namespace="default", cas=10)


async def _delete(client: NomadClient) -> object:
    return await client.variables.delete("p", namespace="default", cas=10)


@pytest.mark.parametrize(
    ("method", "call", "reread", "expected"),
    [
        pytest.param("PUT", _write, "locked", VariableLockedError, id="write-locked"),
        pytest.param("PUT", _write, "unlocked", VariableConflictError, id="write-changed"),
        pytest.param("PUT", _write, "forbidden", VariableConflictError, id="write-reread-fails"),
        pytest.param("DELETE", _delete, "locked", VariableLockedError, id="delete-locked"),
        pytest.param("DELETE", _delete, "unlocked", VariableConflictError, id="delete-changed"),
    ],
)
def test_variables_conflict_names_a_lock_or_a_change(
    httpx2_mock: respx.Router,
    method: str,
    call: Callable[[NomadClient], Awaitable[object]],
    reread: Literal["locked", "unlocked", "forbidden"],
    expected: type[Exception],
):
    """Verify a 409 re-reads the variable to report a lock or a change, never its items."""
    # Given: a 409 whose body holds a secret, and a re-read that shows a lock, none, or fails
    httpx2_mock.route(method=method, url=f"{NOMAD_TEST_ADDR}/v1/var/p").respond(
        409, json=to_payload(variable("p", {"k": "s3cret"}))
    )
    current = to_payload(variable("p", {"k": "s3cret"}, modify_index=11))
    if reread == "locked":
        current["Lock"] = {"ID": "abc", "TTL": "15s"}
    reread_route = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/var/p")
    if reread == "forbidden":
        reread_route.respond(403, text="Permission denied")
    else:
        reread_route.respond(json=current)

    # When: the write or delete runs
    with pytest.raises(expected) as exc_info:
        run_with_client(call)

    # Then: the error names the variable and none of its values
    assert "default/p" in str(exc_info.value)
    assert "s3cret" not in str(exc_info.value)
