from datetime import UTC, datetime

from umbod.core.capabilities.tools.names import PublicToolIdentitySource
from umbod.core.connectors.downstream_mcp.catalog.discovery_commit import (
    DiscoveryResultConnectorMismatch,
    build_discovery_commit,
)
from umbod.core.connectors.downstream_mcp.errors import PersonalDiscoveryUnavailableError
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorUnhealthy,
    DiscoveryFailed,
    DiscoveryResult,
    uses_personal_oauth,
)
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    DeleteCatalog,
    DownstreamConnectorUnitOfWork,
    InvalidateDownstreamConnectorAggregate,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools, DownstreamDiscovery


class DownstreamConnectorCatalogLifecycle:
    def __init__(
        self,
        discovery: DownstreamDiscovery,
        unit_of_work: DownstreamConnectorUnitOfWork,
        queries: DownstreamConnectorQueries,
        identity_source: PublicToolIdentitySource,
    ) -> None:
        self._discovery = discovery
        self._unit_of_work = unit_of_work
        self._queries = queries
        self._identity_source = identity_source

    async def refresh(self, connector_id: str) -> DiscoveryResult:
        return await self._refresh(connector_id, preserve_activation=False)

    async def refresh_preserving_activation(self, connector_id: str) -> DiscoveryResult:
        return await self._refresh(connector_id, preserve_activation=True)

    async def _refresh(self, connector_id: str, *, preserve_activation: bool) -> DiscoveryResult:
        admission = await self._unit_of_work.admit_discovery(connector_id)
        definition = admission.definition
        if uses_personal_oauth(definition):
            if preserve_activation:
                raise PersonalDiscoveryUnavailableError(connector_id)
            raise ValueError("Personal OAuth cannot use shared connector discovery")
        result = await self._discovery.discover(
            DiscoverDownstreamTools(definition=admission.definition, credential=admission.credential),
        )
        if preserve_activation and isinstance(result, DiscoveryFailed):
            result = DiscoveryFailed(
                connector_id=result.connector_id,
                attempted_at=result.attempted_at,
                reason="Downstream discovery failed",
            )
        command = build_discovery_commit(
            admission, result, await self._identity_source.identities(), DeleteCatalog(),
            preserve_activation=preserve_activation,
        )
        if isinstance(command, DiscoveryResultConnectorMismatch):
            raise ValueError("Discovery result does not match the admitted connector")
        await self._unit_of_work.apply_discovery(command)
        return result

    async def invalidate(self, connector_id: str) -> None:
        await self._queries.get(connector_id)
        await self._unit_of_work.invalidate(
            InvalidateDownstreamConnectorAggregate(
                connector_id=connector_id,
                health=ConnectorUnhealthy(
                    connector_id=connector_id,
                    checked_at=datetime.now(UTC),
                    reason="Rediscovery required after authorization change",
                ),
            )
        )
