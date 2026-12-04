from typing import Protocol

from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    ApplyDiscoveredCatalog,
)
from umbod.core.connectors.downstream_mcp.models import DiscoveryAdmission


class DiscoveryAdmitter(Protocol):
    async def admit_discovery(self, connector_id: str) -> DiscoveryAdmission: ...


class DiscoveryCommitter(Protocol):
    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None: ...
