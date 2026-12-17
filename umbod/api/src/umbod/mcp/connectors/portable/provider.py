from collections.abc import Mapping, Sequence
from copy import deepcopy
from json import dumps

from fastmcp.exceptions import ToolError
from fastmcp.server.providers.base import Provider
from fastmcp.tools import InputRequiredToolResult, ToolResult
from fastmcp.tools.base import Tool
from mcp.types import TextContent
from pydantic import JsonValue

from umbod.core.connectors.portable import PortableToolFailure
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.connectors.portable.managed.runtime_projection import (
    DatabasePortableToolProjection,
    PortableToolDescriptor,
    PortableToolIneligible,
)
from umbod.core.connectors.portable.managed.tool_names import portable_public_tool_name
from umbod.core.identity.portable import portable_permission_id
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.mcp.connectors.native.tools.discovery.search import ConnectorToolSearchCandidate
from umbod.mcp.connectors.portable.code_names import portable_code_function
from umbod.mcp.connectors.portable.execution import (
    PortableOperation,
    PortableToolExecution,
    PortableToolRuntimePool,
)
from umbod.mcp.connectors.portable.permissions import CachedPortableToolAuthority
from umbod.mcp.connectors.portable.request import PortableRequestCaller
from umbod.mcp.connectors.portable.responses import portable_failure_details
from umbod.mcp.responses.adapter import GuidedToolResponseAdapter


class PortableToolVisibility:
    def __init__(
        self,
        caller: PortableRequestCaller,
        authority: CachedPortableToolAuthority,
        pool: PortableToolRuntimePool,
    ) -> None:
        self._caller = caller
        self._authority = authority
        self._pool = pool

    def capture(self) -> ConnectorGrants:
        token = self._caller.current_token()
        if token is None or isinstance(self._pool.runtime, PortableToolIneligible):
            return ConnectorGrants(frozenset(), frozenset())
        return self._authority.capture(token)


class ManagedPortableTool(Tool):
    def __init__(
        self,
        name: str,
        descriptor: PortableToolDescriptor,
        visibility: PortableToolVisibility,
        execution: PortableToolExecution,
        response_factory: ToolResponseMetadataFactory,
    ) -> None:
        tool = descriptor.tool
        super().__init__(
            name=name,
            description=tool.description,
            parameters=deepcopy(tool.input_schema),
        )
        self._operation = PortableOperation(
            descriptor.connector_id, tool.operation_name
        )
        self._visibility = visibility
        self._execution = execution
        self._response_factory = response_factory

    @property
    def exposure_identity(self) -> tuple[str, str]:
        ref = self._operation.permission_ref
        return ref.connector_id, ref.capability_key

    def is_visible(self) -> bool:
        ref = self._operation.permission_ref
        return self._visibility.capture().allows_portable_tool(ref.connector_id, ref.capability_key)

    async def run(self, arguments: dict[str, JsonValue]) -> ToolResult:
        adapter = GuidedToolResponseAdapter(self._response_factory, self)

        async def invoke(values: dict[str, JsonValue]) -> ToolResult:
            result = await self._execution.invoke(self._operation, values)
            if isinstance(result, InputRequiredToolResult):
                return result
            if isinstance(result, PortableToolFailure):
                return adapter.reported_failure(portable_failure_details(result))
            return self._success(result)

        return await adapter.invoke(invoke, arguments)

    @staticmethod
    def _success(result: JsonValue) -> ToolResult:
        text = (
            result
            if isinstance(result, str)
            else dumps(result, allow_nan=False, ensure_ascii=True)
        )
        return ToolResult(
            content=[TextContent(type="text", text=text)],
            structured_content={"result": result},
        )


class ManagedPortableToolProvider(Provider):
    def __init__(
        self,
        projection: DatabasePortableToolProjection,
        visibility: PortableToolVisibility,
        execution: PortableToolExecution,
        *,
        response_factory: ToolResponseMetadataFactory,
    ) -> None:
        super().__init__()
        self._projection = projection
        self._visibility = visibility
        self._execution = execution
        self._response_factory = response_factory
        self._tools: dict[str, PortableToolDescriptor] = {}

    async def reconcile(self) -> None:
        descriptors = await self._projection.read_tools()
        named = {
            portable_public_tool_name(
                entry.connector_id, entry.tool.operation_name
            ): entry
            for entry in descriptors
        }
        if len(named) != len(descriptors):
            raise ValueError("Portable tool names are ambiguous")
        self._tools = dict(sorted(named.items()))

    def _visible_tools(self) -> tuple[tuple[str, PortableToolDescriptor], ...]:
        grants = self._visibility.capture()
        return tuple(
            (name, descriptor)
            for name, descriptor in self._tools.items()
            if self._allows(grants, descriptor)
        )

    @staticmethod
    def _allows(grants: ConnectorGrants, descriptor: PortableToolDescriptor) -> bool:
        return grants.allows_portable_tool(portable_permission_id(descriptor.connector_id), descriptor.tool.operation_name)

    async def _list_tools(self) -> Sequence[Tool]:
        return tuple(
            self._tool(name, descriptor)
            for name, descriptor in self._visible_tools()
        )

    def _tool(self, name: str, descriptor: PortableToolDescriptor) -> ManagedPortableTool:
        return ManagedPortableTool(name, descriptor, self._visibility, self._execution, self._response_factory)

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name=name,
                description=descriptor.tool.description,
                connector_id=portable_permission_id(descriptor.connector_id),
                connector_display_name=descriptor.connector_name,
                connector_capability_description=descriptor.connector_capability_description,
                operation_name=descriptor.tool.operation_name,
                input_schema=deepcopy(descriptor.tool.input_schema),
                code_function_name=(
                    portable_code_function(descriptor.connector_id, descriptor.tool.operation_name)
                ),
            )
            for name, descriptor in self._visible_tools()
        ]

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return tuple(self._tools)

    async def owns_tool(self, tool_name: str) -> bool:
        descriptor = self._tools.get(tool_name)
        return descriptor is not None and self._allows(self._visibility.capture(), descriptor)

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        descriptor = self._tools.get(tool_name)
        if descriptor is None:
            raise ToolError("Portable tool is not available")
        return await self._tool(tool_name, descriptor).run(dict(arguments))
