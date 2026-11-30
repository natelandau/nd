"""Nodes resource for the Nomad API."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import builtins

from nd.constants import CLIENT_STATS_TIMEOUT_SECONDS
from nd.nomad.models.node import Node, NodeListStub
from nd.nomad.models.stats import HostStats
from nd.nomad.resources.base import BaseResource


class NodesResource(BaseResource):
    """Read access to Nomad client nodes."""

    async def list(self, *, resources: bool = False) -> builtins.list[NodeListStub]:
        """List all nodes (``GET /v1/nodes``), following pagination.

        Args:
            resources: Also fetch each node's total and reserved capacity, which the usage
                view needs to turn live use into a percentage.
        """
        params = {"resources": "true"} if resources else None
        return await self._paginate_list(path="/nodes", item_type=NodeListStub, params=params)

    async def host_stats(self, node_id: str) -> HostStats:
        """Read a node's live CPU and memory use.

        ``GET /v1/client/stats?node_id=``. Nomad forwards the request to the node, so it
        fails for a node that is down or unreachable. The request waits at most
        ``CLIENT_STATS_TIMEOUT_SECONDS``.

        Args:
            node_id: Node to read.

        Returns:
            HostStats: Host memory and per-core CPU utilization.
        """
        response = await self._transport.request(
            method="GET",
            path="/client/stats",
            params={"node_id": node_id},
            request_timeout=CLIENT_STATS_TIMEOUT_SECONDS,
        )
        return self._decode(response=response, type_=HostStats)

    async def read(self, node_id: str) -> Node:
        """Read a single node (``GET /v1/node/:id``)."""
        response = await self._transport.request(method="GET", path=f"/node/{node_id}")
        return self._decode(response=response, type_=Node)
