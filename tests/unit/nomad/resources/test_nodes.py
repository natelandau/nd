"""Tests for the nodes resource."""

import httpx  # respx-bundled; used to build sequenced mock responses
import respx

from nd.constants import CLIENT_STATS_TIMEOUT_SECONDS
from tests.builders import host_stats, node_detail, node_stub, to_payload
from tests.helpers import NOMAD_TEST_ADDR, run_with_client


def test_list_paginates_and_decodes_stubs(httpx2_mock: respx.Router):
    """Verify nodes.list follows pagination and decodes every page into stubs."""
    # Given a two-page nodes listing, the first page carrying a next-token header
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/nodes").mock(
        side_effect=[
            httpx.Response(
                200, json=[to_payload(node_stub(node_id="n1"))], headers={"X-Nomad-Nexttoken": "t2"}
            ),
            httpx.Response(200, json=[to_payload(node_stub(node_id="n2"))]),
        ]
    )

    # When listing nodes
    nodes = run_with_client(lambda client: client.nodes.list())

    # Then both pages are decoded in order
    assert [n.id for n in nodes] == ["n1", "n2"]


def test_read_decodes_single_node(httpx2_mock: respx.Router):
    """Verify nodes.read decodes a single node including its metadata."""
    # Given a mocked single-node endpoint
    route = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/node/n1").respond(
        json=to_payload(node_detail(node_id="n1", meta={"role": "web"})),
    )

    # When reading the node
    node = run_with_client(lambda client: client.nodes.read("n1"))

    # Then the metadata decodes and the expected path was called
    assert node.meta == {"role": "web"}
    assert route.calls.last.request.url.path == "/v1/node/n1"


def test_host_stats_passes_node_id(httpx2_mock: respx.Router):
    """Verify nodes.host_stats asks the client stats endpoint for the node, with the stats timeout."""
    # Given a mocked client stats endpoint
    route = httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/client/stats", params={"node_id": "n1"}).respond(
        json=to_payload(host_stats(cpu_percents=[20.0, 60.0], used=4, total=10))
    )

    # When reading the host stats
    stats = run_with_client(lambda client: client.nodes.host_stats("n1"))

    # Then the node id was sent with the stats timeout and the values decode
    assert route.calls.last.request.extensions["timeout"]["read"] == CLIENT_STATS_TIMEOUT_SECONDS
    assert stats.cpu_percent == 40.0
    assert stats.memory is not None
    assert stats.memory.used == 4


def test_list_sends_resources_only_when_asked(httpx2_mock: respx.Router):
    """Verify nodes.list adds resources=true only on request."""
    # Given a mocked nodes listing
    httpx2_mock.get(f"{NOMAD_TEST_ADDR}/v1/nodes").respond(json=[])

    # When listing without and with resources
    run_with_client(lambda client: client.nodes.list())
    default_params = httpx2_mock.calls.last.request.url.params
    run_with_client(lambda client: client.nodes.list(resources=True))
    asked_params = httpx2_mock.calls.last.request.url.params

    # Then the flag is absent by default and "true" when set
    assert "resources" not in default_params
    assert asked_params["resources"] == "true"
