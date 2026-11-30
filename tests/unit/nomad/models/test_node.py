"""Tests for node models."""

import msgspec

from nd.nomad.models.node import Node, NodeListStub


def test_node_list_stub_decodes():
    """Verify NodeListStub decodes a node listing stub and tolerates unknown keys."""
    # Given a node-list stub payload with an unknown extra key
    payload = b"""
    {
      "ID": "abc-123", "Datacenter": "dc1", "Name": "client-1",
      "NodeClass": "", "NodePool": "default", "Drain": false,
      "Address": "10.0.0.7",
      "SchedulingEligibility": "eligible", "Status": "ready",
      "Version": "1.9.0", "CreateIndex": 10, "ModifyIndex": 42,
      "Unknown": "ignored"
    }
    """
    # When decoding the payload
    stub = msgspec.json.decode(payload, type=NodeListStub)
    # Then the typed fields are populated
    assert stub.id == "abc-123"
    assert stub.status == "ready"
    assert stub.address == "10.0.0.7"
    assert stub.modify_index == 42


def test_node_decodes_meta():
    """Verify Node decodes the node's metadata map and tolerates unknown keys."""
    # Given a full node payload carrying keys the model does not declare
    payload = b"""
    {
      "ID": "abc-123", "Datacenter": "dc1", "Name": "client-1",
      "NodeClass": "", "NodePool": "default", "Status": "ready",
      "Drain": false, "SchedulingEligibility": "eligible",
      "HTTPAddr": "10.0.0.5:4646", "TLSEnabled": true,
      "Attributes": {"os.name": "ubuntu"}, "Meta": {"role": "web"},
      "CreateIndex": 10, "ModifyIndex": 42
    }
    """
    # When decoding the node payload
    node = msgspec.json.decode(payload, type=Node)
    # Then the shared fields and metadata decode
    assert node.id == "abc-123"
    assert node.meta == {"role": "web"}


def test_node_list_stub_decodes_resources_when_present_else_none():
    """Verify NodeListStub reads NodeResources and ReservedResources, and None without them."""
    # Given listing payloads with and without resources
    base = (
        '"ID": "n1", "Datacenter": "dc1", "Name": "c1", "NodeClass": "", "Drain": false,'
        ' "SchedulingEligibility": "eligible", "Status": "ready", "Version": "1.9.0",'
        ' "CreateIndex": 1, "ModifyIndex": 2'
    )
    with_resources = (
        "{"
        + base
        + ', "NodeResources": {"Cpu": {"CpuShares": 4000}, "Memory": {"MemoryMB": 8192}},'
        ' "ReservedResources": {"Cpu": {"CpuShares": 100}, "Memory": {"MemoryMB": 256}}}'
    )

    # When decoding both
    full = msgspec.json.decode(with_resources.encode(), type=NodeListStub)
    bare = msgspec.json.decode(("{" + base + "}").encode(), type=NodeListStub)

    # Then the capacity decodes, and is None when absent
    assert full.node_resources is not None
    assert full.node_resources.cpu.cpu_shares == 4000
    assert full.node_resources.memory.memory_mb == 8192
    assert full.reserved_resources is not None
    assert full.reserved_resources.memory.memory_mb == 256
    assert bare.node_resources is None
    assert bare.reserved_resources is None
