from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from fastmcp.tools import ToolResult

from .authorization import ConnectorToolAuthorizationScope
from .search import ConnectorToolSearchCandidate


@runtime_checkable
class PersonalToolNamespace(Protocol):
    async def is_personal_tool_name(self, name: str) -> bool: ...


class GatewayProvider(Protocol):
    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]: ...

    async def configured_tool_name_claims(self) -> tuple[str, ...]: ...

    async def owns_tool(self, tool_name: str) -> bool: ...

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult: ...


class ScopedGatewayProvider(Protocol):
    async def configured_tool_name_claims(self) -> tuple[str, ...]: ...

    async def eligible_search_candidates(
        self, authorization_scope: ConnectorToolAuthorizationScope,
    ) -> list[ConnectorToolSearchCandidate]: ...

    async def execute_tool(
        self, tool_name: str, arguments: Mapping[str, Any], authorization_scope: ConnectorToolAuthorizationScope,
    ) -> ToolResult | None: ...
