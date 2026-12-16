from collections.abc import Sequence

from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.mcp.connectors.native.tools.definition.naming import _tool_name
from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    ToolListChangedClientNotifier,
)
from umbod.mcp.connectors.native.tools.runtime.ports import RuntimeReconciliationResult
from umbod.mcp.connectors.native.tools.runtime.state import (
    ConnectorToolVisibilityTracker,
    ToolVisibilityChange,
)


class CodeModeConnectorToolExposureStrategy:
    def __init__(self, client_notifier: ToolListChangedClientNotifier) -> None:
        self._client_notifier = client_notifier
        self._visibility = ConnectorToolVisibilityTracker()

    def reconcile_connector(
        self, connector_id: str, eligible_mappings: Sequence[ConnectorToolMapping]
    ) -> None:
        self._reconcile(connector_id, eligible_mappings)

    def reconcile_runtime_state(
        self,
        connector_id: str,
        tool_name: str,
        eligible_mappings: Sequence[ConnectorToolMapping],
    ) -> RuntimeReconciliationResult:
        return self._reconcile(connector_id, eligible_mappings).result_for(tool_name)

    def _reconcile(
        self, connector_id: str, eligible_mappings: Sequence[ConnectorToolMapping]
    ) -> ToolVisibilityChange:
        change = self._visibility.replace(connector_id, map(_tool_name, eligible_mappings))
        if change.changed:
            self._client_notifier.notify_tool_list_changed()
        return change
