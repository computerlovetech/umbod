from .proxy import DownstreamMcpProxyClient

from umbod.core.connectors.downstream_mcp.connection import (
    connection_configuration_from_persisted_models,
)
from .shared_connection import (
    FastMCPConnectionFactory,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools


class FastMCPDownstreamClientFactory:
    def __init__(self, connection_factory: FastMCPConnectionFactory) -> None:
        self.connection_factory = connection_factory

    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient:
        configuration = connection_configuration_from_persisted_models(
            command.definition,
            command.credential,
            persist_refresh=True,
        )
        return DownstreamMcpProxyClient(
            self.connection_factory.create(configuration).create_client(probe=False)
        )
