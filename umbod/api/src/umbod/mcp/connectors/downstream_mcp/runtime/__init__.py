from secrets import token_bytes

from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.mcp.connectors.downstream_mcp.capability_collisions import DownstreamCapabilityCollisionObserver
from umbod.mcp.connectors.downstream_mcp.runtime.catalog import InMemoryDownstreamDiscoveryRuntime
from umbod.mcp.connectors.downstream_mcp.runtime.loader import DownstreamDiscoveryStores, StoreBackedDownstreamDiscoveryLoader
from umbod.mcp.connectors.downstream_mcp.runtime.models import DownstreamDiscoverySnapshot, DownstreamDiscoveryUnavailable
from umbod.mcp.connectors.downstream_mcp.runtime.ports import DownstreamDiscoveryLoader, DownstreamDiscoveryRuntime


def create_downstream_discovery_runtime(
    stores: DownstreamDiscoveryStores,
    application_failures: SignalPublisher[ApplicationFailure],
) -> DownstreamDiscoveryRuntime:
    return InMemoryDownstreamDiscoveryRuntime(
        StoreBackedDownstreamDiscoveryLoader(stores),
        DownstreamCapabilityCollisionObserver(application_failures, token_bytes(32)),
    )


__all__ = [
    "DownstreamDiscoveryLoader",
    "DownstreamDiscoveryRuntime",
    "DownstreamDiscoverySnapshot",
    "DownstreamDiscoveryStores",
    "DownstreamDiscoveryUnavailable",
    "create_downstream_discovery_runtime",
]
