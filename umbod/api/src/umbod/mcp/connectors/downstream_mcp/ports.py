from typing import Protocol

from umbod.infrastructure import DownstreamMcpProxyClient

from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools


class DownstreamClientFactory(Protocol):
    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient: ...


__all__ = ["DownstreamClientFactory"]
