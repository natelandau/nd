"""Models for Nomad service registrations."""

from __future__ import annotations

import msgspec

from nd.nomad.models import NomadModel


class ServiceRegistration(NomadModel, frozen=True, kw_only=True):
    """A service an allocation registered, as returned by ``GET /v1/allocation/:id/services``."""

    service_name: str
    address: str
    port: int
    tags_raw: list[str] | None = msgspec.field(name="Tags", default=None)

    @property
    def tags(self) -> list[str]:
        """Service tags, with Nomad's null read as empty."""
        return self.tags_raw or []
