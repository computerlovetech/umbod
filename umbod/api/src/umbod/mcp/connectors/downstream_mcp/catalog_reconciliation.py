from umbod.core.activation import ActivationStatus, ActivationStore, CapabilityRef
from umbod.core.connectors.downstream_mcp.management.unit_of_work import ApplyDiscoveredCatalog
from umbod.core.connectors.downstream_mcp.models import ToolCatalogSnapshot
from umbod.core.connectors.downstream_mcp.refresh import DiscoveryCommitter
from umbod.core.connectors.downstream_mcp.stores import (
    ConnectorIdQuery,
    ToolCatalogFound,
    ToolCatalogStore,
)
from umbod.core.publishing import ConnectorPublishingStore

from .capability_notifications import DownstreamCapabilityChangeMonitor


class NotifyingDiscoveryCommitter:
    def __init__(
        self,
        committer: DiscoveryCommitter,
        catalogs: ToolCatalogStore,
        activations: ActivationStore,
        publishing: ConnectorPublishingStore,
        downstream_monitor: DownstreamCapabilityChangeMonitor,
    ) -> None:
        self._committer = committer
        self._catalogs = catalogs
        self._activations = activations
        self._publishing = publishing
        self._downstream_monitor = downstream_monitor

    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None:
        if not isinstance(command.catalog, ToolCatalogSnapshot):
            await self._committer.apply_discovery(command)
            return

        previously_enabled = await self._had_enabled_tool(command.connector_id)

        async def replace_catalog() -> None:
            await self._committer.apply_discovery(command)

        await self._downstream_monitor.apply_and_notify(replace_catalog)
        if previously_enabled and await self._publishing.is_published(command.connector_id):
            self._downstream_monitor.notify_tool_list_changed()

    async def _had_enabled_tool(self, connector_id: str) -> bool:
        previous = await self._catalogs.get(ConnectorIdQuery(connector_id=connector_id))
        if not isinstance(previous, ToolCatalogFound):
            return False
        for tool in previous.snapshot.tools:
            status = await self._activations.get_status(
                CapabilityRef(
                    connector_kind="downstream_mcp",
                    connector_id=connector_id,
                    capability_kind="tool",
                    capability_key=tool.identity.downstream_name,
                )
            )
            if status == ActivationStatus.ENABLED:
                return True
        return False
