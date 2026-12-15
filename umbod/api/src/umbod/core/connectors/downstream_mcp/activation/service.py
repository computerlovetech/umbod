from umbod.core.invocation import ConnectorKind
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries


class DownstreamActivationEventPublicationPolicy:
    def __init__(self, queries: DownstreamConnectorQueries) -> None:
        self._queries = queries

    async def should_publish(self, connector_kind: ConnectorKind, connector_id: str) -> bool:
        del connector_kind
        return await self._queries.is_published(connector_id)
