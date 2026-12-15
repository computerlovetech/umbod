from collections.abc import Sequence
from functools import cache
from typing import Annotated, Any

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from fastmcp.utilities.json_schema import compress_schema
from mcp.types import ListToolsRequest, ToolAnnotations
from pydantic import Field, PrivateAttr, TypeAdapter

from umbod.mcp.connector_setup import (
    INSPECT_DESCRIPTION, PORTABLE_INSPECT_DESCRIPTION, PORTABLE_PREPARE_DESCRIPTION,
    PREPARE_DESCRIPTION, STATUS_DESCRIPTION, ConnectorSetup, SetupAccess,
)
from umbod.mcp.connector_setup_contracts import (
    NON_PORTABLE_OUTPUT, NON_PORTABLE_STATUS_OUTPUT, PREPARE_OUTPUT, STATUS_OUTPUT,
    PrepareConnectorSetup, PrepareNonPortableInput, PrepareSetupInput,
    SetupRequest, SetupStatusInput, is_setup_operation,
)
from umbod.mcp.connector_setup_inspection import (
    INSPECT_OUTPUT, NON_PORTABLE_INSPECT_OUTPUT, InspectInput, NonPortableInput,
)
from umbod.mcp.portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES

from .operation_inputs import ApplyOperation, InspectOperation
from .setup_app import with_setup_app
from .operation_results import AdminResponse, ApplyResult, InspectResult


class AdminSetupTool(Tool):
    _admin: Tool = PrivateAttr()
    _setup: ConnectorSetup = PrivateAttr()
    _adapter: TypeAdapter = PrivateAttr()

    def __init__(self, admin: Tool, setup: ConnectorSetup) -> None:
        super().__init__(**{name: getattr(admin, name) for name in Tool.model_fields})
        self._admin = admin
        self._setup = setup
        if admin.name == "admin_inspect":
            self._adapter = TypeAdapter(SetupRequest[Annotated[InspectInput | SetupStatusInput, Field(discriminator="operation")]])
            self.annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
        else:
            self._adapter = TypeAdapter(SetupRequest[PrepareConnectorSetup[PrepareSetupInput]])
        self.parameters, self.output_schema, suffix = _schemas(admin.name, portable=True)
        self.description = f"{admin.description} {suffix}"

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        if not is_setup_operation(self.name, arguments):
            return await self._admin.run(arguments)
        return await self._setup.execute(self._adapter.validate_python(arguments).request)


@cache
def _schemas(name: str, *, portable: bool) -> tuple[dict[str, Any], dict[str, Any], str]:
    if name == "admin_inspect":
        inspection = InspectInput if portable else NonPortableInput
        request = InspectOperation | inspection | SetupStatusInput
        result = InspectResult | (INSPECT_OUTPUT | STATUS_OUTPUT if portable else NON_PORTABLE_INSPECT_OUTPUT | NON_PORTABLE_STATUS_OUTPUT)
        suffix = f"{INSPECT_DESCRIPTION} {STATUS_DESCRIPTION}"
        if portable:
            suffix += f" {PORTABLE_INSPECT_DESCRIPTION}"
    else:
        proposal = PrepareSetupInput if portable else PrepareNonPortableInput
        request = ApplyOperation | PrepareConnectorSetup[proposal]
        result = ApplyResult | (PREPARE_OUTPUT if portable else NON_PORTABLE_OUTPUT)
        suffix = PREPARE_DESCRIPTION
        if portable:
            suffix += f" {PORTABLE_PREPARE_DESCRIPTION}"
    parameters = SetupRequest[Annotated[request, Field(discriminator="operation")]].model_json_schema()
    output = AdminResponse[result].model_json_schema()
    return compress_schema(parameters, prune_titles=True), output, suffix


class ConnectorAuthoringVisibility(Middleware):
    def __init__(self, access: SetupAccess, admin_tools: Sequence[Tool]) -> None:
        self._access = access
        self._admin = {tool.name: tool for tool in admin_tools}

    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        author = self._access.has_author()
        if author and await self._access.discoverable():
            return with_setup_app(tools)
        return [self._restricted(tool, author) for tool in tools if tool.name not in PORTABLE_DRAFT_TOOL_NAMES]

    def _restricted(self, tool: Tool, author: bool) -> Tool:
        admin = self._admin.get(tool.name)
        if admin is None:
            return tool
        if author:
            parameters, output, suffix = _schemas(tool.name, portable=False)
            description = f"{admin.description} {suffix}"
        else:
            parameters, output, description = admin.parameters, admin.output_schema, admin.description
        return tool.model_copy(update={"parameters": parameters, "output_schema": output, "description": description})
