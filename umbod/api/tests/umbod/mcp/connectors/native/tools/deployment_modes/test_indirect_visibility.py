import pytest

from umbod.core.connectors.native.runtime.tools import ConcreteConnectorToolMapping
from umbod.mcp.connectors.native.tools.deployment_modes.codemode.exposure import (
    CodeModeConnectorToolExposureStrategy,
)
from umbod.mcp.connectors.native.tools.deployment_modes.deferred.exposure import (
    DeferredConnectorToolExposureStrategy,
)
from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    ToolListChangedClientNotifier,
)
from umbod.mcp.connectors.native.tools.runtime.ports import RuntimeReconciliationResult


class RecordingNotifier(ToolListChangedClientNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.notifications = 0

    def notify_tool_list_changed(self) -> bool:
        self.notifications += 1
        return True


@pytest.mark.parametrize(
    "strategy", [DeferredConnectorToolExposureStrategy, CodeModeConnectorToolExposureStrategy]
)
def test_only_connector_visibility_changes_notify_clients(
    strategy: type[DeferredConnectorToolExposureStrategy | CodeModeConnectorToolExposureStrategy],
) -> None:
    notifier = RecordingNotifier()
    exposure = strategy(notifier)
    mapping = ConcreteConnectorToolMapping(
        connector_id="files", operation_name="read", description="Read", operation=dict, parameters={}
    )

    added = exposure.reconcile_runtime_state("files", "files_read", [mapping])
    assert added == RuntimeReconciliationResult("files_read", False, True)
    assert notifier.notifications == 1

    exposure.reconcile_connector("other", [])
    exposure.reconcile_connector("files", [mapping])
    assert notifier.notifications == 1

    removed = exposure.reconcile_runtime_state("files", "files_read", [])
    assert removed == RuntimeReconciliationResult("files_read", True, False)
    assert notifier.notifications == 2
