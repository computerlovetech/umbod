from collections.abc import Iterable
from dataclasses import dataclass

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.connectors.native.tools.runtime_state import ConnectorToolRuntimeState
from umbod.mcp.connectors.native.tools.runtime.ports import RuntimeReconciliationResult


@dataclass(frozen=True)
class ToolVisibilityChange:
    before: frozenset[str]
    after: frozenset[str]

    @property
    def changed(self) -> bool:
        return self.before != self.after

    def result_for(self, tool_name: str) -> RuntimeReconciliationResult:
        return RuntimeReconciliationResult(
            resource_name=tool_name,
            visible_before=tool_name in self.before,
            visible_after=tool_name in self.after,
        )


class ConnectorToolVisibilityTracker:
    def __init__(self) -> None:
        self._visible: dict[str, frozenset[str]] = {}

    def replace(self, connector_id: str, names: Iterable[str]) -> ToolVisibilityChange:
        before = self._visible.get(connector_id, frozenset())
        after = frozenset(names)
        self._visible[connector_id] = after
        return ToolVisibilityChange(before, after)


class InMemoryConnectorToolRuntimeStateStore:
    def __init__(self) -> None:
        self._states: dict[ConnectorToolRef, ConnectorToolRuntimeState] = {}

    def get_runtime_state(self, key: ConnectorToolRef) -> ConnectorToolRuntimeState | None:
        return self._states.get(key)

    def save_runtime_state(self, state: ConnectorToolRuntimeState) -> None:
        self._states[state.key] = state

    def delete_runtime_state(self, key: ConnectorToolRef) -> None:
        self._states.pop(key, None)
