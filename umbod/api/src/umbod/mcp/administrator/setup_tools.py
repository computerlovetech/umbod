from collections.abc import Callable, Sequence
from functools import cache
from typing import Annotated, Any

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from fastmcp.utilities.json_schema import compress_schema
from mcp.types import ListToolsRequest, ToolAnnotations
from pydantic import Field, PrivateAttr, TypeAdapter

from umbod.mcp.connector_setup import (
    INSPECT_DESCRIPTION, SDK_INSPECT_DESCRIPTION, SDK_PREPARE_DESCRIPTION,
    PREPARE_DESCRIPTION, STATUS_DESCRIPTION, ConnectorSetup, SetupAccess,
)
from umbod.mcp.connector_setup_contracts import (
    CONFIGURE_OUTPUT, NON_SDK_OUTPUT, NON_SDK_STATUS_OUTPUT, PREPARE_OUTPUT, STATUS_OUTPUT,
    ConfigureConnector, ConfigureInput, ConfigureNonSdkInput, PrepareConnectorSetup, SetupWrite,
    SetupRequest, SetupStatusInput, is_setup_operation,
)
from umbod.mcp.connector_setup_inspection import (
    INSPECT_OUTPUT, InspectNew,
)
from umbod.mcp.sdk_draft_names import SDK_DRAFT_TOOL_NAMES

from .operations import APPLY, AUTHOR_APPLY, AUTHOR_INSPECT, BASE_APPLY, BASE_INSPECT, INSPECT
from .registry import OperationRegistry
from .setup_app import SETUP_APP_URI, setup_app_available
from .envelopes import AdminResponse


def inspection_description(registry: OperationRegistry) -> str:
    return f"Inspect one administration target. Set request.operation to one of: {registry.description()}"


def application_description(registry: OperationRegistry) -> str:
    return (
        f"Apply one administration change. Set request.operation to one of: {registry.description()} "
        "If the outcome is uncertain, inspect current state before retrying."
    )


class AdminSetupTool(Tool):
    _admin: Tool = PrivateAttr()
    _setup: ConnectorSetup = PrivateAttr()
    _adapter: TypeAdapter = PrivateAttr()

    def __init__(self, admin: Tool, setup: ConnectorSetup) -> None:
        super().__init__(**{name: getattr(admin, name) for name in Tool.model_fields})
        self._admin = admin
        self._setup = setup
        if admin.name == "admin_inspect":
            self._adapter = TypeAdapter(SetupRequest[Annotated[InspectNew | SetupStatusInput, Field(discriminator="operation")]])
            self.annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
        else:
            self._adapter = TypeAdapter(SetupRequest[SetupWrite])
        self.parameters, self.output_schema, suffix = _schemas(admin.name, sdk=True)
        self.description = f"{admin.description} {suffix}"

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        if not is_setup_operation(self.name, arguments):
            return await self._admin.run(arguments)
        return await self._setup.execute(self._adapter.validate_python(arguments).request)


@cache
def _schemas(name: str, *, sdk: bool) -> tuple[dict[str, Any], dict[str, Any], str]:
    if name == "admin_inspect":
        registry = INSPECT if sdk else AUTHOR_INSPECT
        request = registry.request_type | InspectNew | SetupStatusInput
        result = registry.response_type | INSPECT_OUTPUT | (STATUS_OUTPUT if sdk else NON_SDK_STATUS_OUTPUT)
        suffix = f"{INSPECT_DESCRIPTION} {STATUS_DESCRIPTION}"
        if sdk:
            suffix += f" {SDK_INSPECT_DESCRIPTION}"
    else:
        registry = APPLY if sdk else AUTHOR_APPLY
        request = _author_requests(registry, sdk=sdk, gateway=False)
        result = registry.response_type | PREPARE_OUTPUT | (CONFIGURE_OUTPUT if sdk else NON_SDK_OUTPUT)
        suffix = PREPARE_DESCRIPTION
        if sdk:
            suffix += f" {SDK_PREPARE_DESCRIPTION}"
    output = AdminResponse[result].model_json_schema()
    return _parameters(request), output, suffix


def _author_requests(registry: OperationRegistry, *, sdk: bool, gateway: bool) -> Any:
    proposal = ConfigureInput if sdk else ConfigureNonSdkInput
    return registry.requests(gateway=gateway, proposal=ConfigureConnector[proposal]) | PrepareConnectorSetup


@cache
def gateway_parameters(*, author: bool, sdk: bool) -> dict[str, Any]:
    registry = APPLY if sdk else AUTHOR_APPLY
    request = _author_requests(registry, sdk=sdk, gateway=True) if author else BASE_APPLY.requests(gateway=True)
    return _parameters(request)


def _parameters(request: Any) -> dict[str, Any]:
    parameters = SetupRequest[Annotated[request, Field(discriminator="operation")]].model_json_schema()
    return compress_schema(parameters, prune_titles=True)


@cache
def _base_schemas(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    registry = BASE_INSPECT if name == INSPECT.tool else BASE_APPLY
    parameters = SetupRequest[registry.request_type].model_json_schema()
    return compress_schema(parameters, prune_titles=True), AdminResponse[registry.response_type].model_json_schema()


class ConnectorAuthoringVisibility(Middleware):
    def __init__(self, access: SetupAccess, review_access: Callable[[], bool], *, installed: bool) -> None:
        self._installed = installed
        self._access = access
        self._review_access = review_access

    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        author = self._access.has_author()
        editor = author and await self._access.discoverable()
        sdk = editor or (author and self._installed)
        if not editor:
            tools = [tool for tool in tools if tool.name not in SDK_DRAFT_TOOL_NAMES]
        if not sdk:
            tools = [self._restricted(tool, author) for tool in tools]
        if not setup_app_available() or not (sdk or self._review_access()):
            return tools
        return [self._with_app(tool) if tool.name == APPLY.tool else tool for tool in tools]

    @staticmethod
    def _with_app(tool: Tool) -> Tool:
        meta = tool.meta or {}
        ui = {**meta.get("ui", {}), "resourceUri": SETUP_APP_URI}
        return tool.model_copy(update={"meta": {**meta, "ui": ui}})

    def _restricted(self, tool: Tool, author: bool) -> Tool:
        if tool.name not in (INSPECT.tool, APPLY.tool):
            return tool
        if author:
            parameters, output, suffix = _schemas(tool.name, sdk=False)
            base = inspection_description(AUTHOR_INSPECT) if tool.name == INSPECT.tool else application_description(AUTHOR_APPLY)
            description = f"{base} {suffix}"
        else:
            parameters, output = _base_schemas(tool.name)
            description = inspection_description(BASE_INSPECT) if tool.name == INSPECT.tool else application_description(BASE_APPLY)
        return tool.model_copy(update={"parameters": parameters, "output_schema": output, "description": description})
