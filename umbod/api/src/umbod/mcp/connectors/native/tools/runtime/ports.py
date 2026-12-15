from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping


@dataclass(frozen=True)
class RuntimeReconciliationResult:
    resource_name: str
    visible_before: bool
    visible_after: bool
    clients_notified: bool = True


class ConnectorToolExposureLifecycle(Protocol):
    def remove_tool(self, tool_name: str) -> None: ...


class ConnectorToolExposureStrategy(Protocol):
    def reconcile_connector(
        self,
        connector_id: str,
        eligible_mappings: Sequence[ConnectorToolMapping],
    ) -> None: ...

    def reconcile_runtime_state(
        self,
        connector_id: str,
        tool_name: str,
        eligible_mappings: Sequence[ConnectorToolMapping],
    ) -> RuntimeReconciliationResult: ...
