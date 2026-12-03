"""Models for Nomad resource usage, allocated resources, and node capacity."""

from __future__ import annotations

import msgspec

from nd.nomad.models import NomadModel


class CpuStats(NomadModel, frozen=True, kw_only=True):
    """CPU use of a task or allocation."""

    total_ticks: float = 0.0
    percent: float = 0.0


class MemoryStats(NomadModel, frozen=True, kw_only=True):
    """Memory use of a task or allocation, in bytes."""

    rss: int = msgspec.field(name="RSS", default=0)
    usage: int = 0
    # Names the counters the driver measured. On cgroups v2 RSS is not among them and
    # reads 0, so ``usage`` is the figure to show. Nomad may send null.
    measured_raw: list[str] | None = msgspec.field(name="Measured", default=None)

    @property
    def used_bytes(self) -> int:
        """Memory in use: ``rss`` when the driver measured it, else ``usage``."""
        if "RSS" in (self.measured_raw or []):
            return self.rss
        return self.usage


class ResourceUsage(NomadModel, frozen=True, kw_only=True):
    """CPU and memory use together; Nomad can send either as null."""

    cpu_stats: CpuStats | None = None
    memory_stats: MemoryStats | None = None


class TaskResourceUsage(NomadModel, frozen=True, kw_only=True):
    """Resource use of one task; None when Nomad sent no usage."""

    resource_usage: ResourceUsage | None = None


class AllocResourceUsage(NomadModel, frozen=True, kw_only=True):
    """An allocation's live usage as returned by ``GET /v1/client/allocation/:id/stats``."""

    resource_usage: ResourceUsage | None = None
    tasks_raw: dict[str, TaskResourceUsage] | None = msgspec.field(name="Tasks", default=None)

    @property
    def tasks(self) -> dict[str, TaskResourceUsage]:
        """Per-task usage, with Nomad's null read as empty."""
        return self.tasks_raw or {}


class HostCpuStats(NomadModel, frozen=True, kw_only=True):
    """Utilization of one host CPU core."""

    cpu: str = msgspec.field(name="CPU")
    total: float = 0.0


class HostMemoryStats(NomadModel, frozen=True, kw_only=True):
    """Host memory in bytes."""

    total: int = 0
    used: int = 0


class HostStats(NomadModel, frozen=True, kw_only=True):
    """A node's live usage as returned by ``GET /v1/client/stats``."""

    memory: HostMemoryStats | None = None
    cpu_raw: list[HostCpuStats] | None = msgspec.field(name="CPU", default=None)

    @property
    def cpu_percent(self) -> float | None:
        """Mean utilization across cores, or None when Nomad reported no cores."""
        cores = self.cpu_raw or []
        if not cores:
            return None
        return sum(core.total for core in cores) / len(cores)


class AllocatedCpu(NomadModel, frozen=True, kw_only=True):
    """CPU reserved for a task, in MHz."""

    cpu_shares: int = 0


class AllocatedMemory(NomadModel, frozen=True, kw_only=True):
    """Memory reserved for a task, in MB, and its hard limit when set."""

    memory_mb: int = msgspec.field(name="MemoryMB", default=0)
    memory_max_mb: int = msgspec.field(name="MemoryMaxMB", default=0)


class AllocatedPort(NomadModel, frozen=True, kw_only=True):
    """A network port reserved for an allocation, with the host IP it listens on."""

    label: str
    value: int
    host_ip: str = msgspec.field(name="HostIP", default="")


class TaskPort(NomadModel, frozen=True, kw_only=True):
    """A reserved or dynamic port in a task's network; it carries no host IP of its own."""

    label: str
    value: int


class AllocatedNetwork(NomadModel, frozen=True, kw_only=True):
    """A task-level network: its IP and the ports on it. Nomad sends null for either list."""

    ip: str = msgspec.field(name="IP", default="")
    reserved_ports_raw: list[TaskPort] | None = msgspec.field(name="ReservedPorts", default=None)
    dynamic_ports_raw: list[TaskPort] | None = msgspec.field(name="DynamicPorts", default=None)

    @property
    def ports(self) -> list[AllocatedPort]:
        """Reserved ports, then dynamic ports, each on this network's IP."""
        return [
            AllocatedPort(label=port.label, value=port.value, host_ip=self.ip)
            for port in (*(self.reserved_ports_raw or []), *(self.dynamic_ports_raw or []))
        ]


class AllocatedShared(NomadModel, frozen=True, kw_only=True):
    """Resources shared by the whole allocation, such as group-level ports."""

    ports_raw: list[AllocatedPort] | None = msgspec.field(name="Ports", default=None)


class TaskAllocatedResources(NomadModel, frozen=True, kw_only=True):
    """Resources reserved for one task."""

    cpu: AllocatedCpu = AllocatedCpu()
    memory: AllocatedMemory = AllocatedMemory()
    networks_raw: list[AllocatedNetwork] | None = msgspec.field(name="Networks", default=None)


class AllocatedResources(NomadModel, frozen=True, kw_only=True):
    """Resources reserved for an allocation, as returned with ``resources=true``."""

    tasks_raw: dict[str, TaskAllocatedResources] | None = msgspec.field(name="Tasks", default=None)
    shared: AllocatedShared | None = None

    @property
    def tasks(self) -> dict[str, TaskAllocatedResources]:
        """Per-task reservations, with Nomad's null read as empty."""
        return self.tasks_raw or {}

    @property
    def ports(self) -> list[AllocatedPort]:
        """Group-level ports first, then each task's reserved and dynamic ports."""
        shared_ports = (self.shared.ports_raw if self.shared else None) or []
        task_ports = [
            port
            for task in self.tasks.values()
            for network in task.networks_raw or []
            for port in network.ports
        ]
        return [*shared_ports, *task_ports]


class NodeCpu(NomadModel, frozen=True, kw_only=True):
    """CPU capacity of a node, in MHz."""

    cpu_shares: int = 0


class NodeMemory(NomadModel, frozen=True, kw_only=True):
    """Memory capacity of a node, in MB."""

    memory_mb: int = msgspec.field(name="MemoryMB", default=0)


class NodeResources(NomadModel, frozen=True, kw_only=True):
    """A node's total or reserved capacity, as returned with ``resources=true``."""

    cpu: NodeCpu = NodeCpu()
    memory: NodeMemory = NodeMemory()
