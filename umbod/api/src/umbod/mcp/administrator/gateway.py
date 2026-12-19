from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

from umbod.core.persistence import Database
from umbod.core.system_settings.provider_exposure import read_provider_exposure
from umbod.core.tool_exposure import BuiltinProvider, ProviderExposureMap
from umbod.mcp.connector_setup_contracts import is_setup_operation
from umbod.mcp.signals.context import (
    current_mcp_invocation_context, reset_mcp_invocation_context, set_mcp_invocation_context,
)
from umbod.mcp.signals.events import McpInvocationActor
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.mcp.tools.internal import InternalToolProvider
from umbod.mcp.tools.registry import McpToolRegistry

from .operations import APPLY
from .setup_tools import ConnectorAuthoringVisibility


ADMINISTRATOR_PROVIDERS = (BuiltinProvider.ADMINISTRATOR, BuiltinProvider.PORTABLE_AUTHORING)
_ADMINISTRATOR_KEYS = frozenset(provider.value.key for provider in ADMINISTRATOR_PROVIDERS)


async def administrator_exposure(database: Database) -> ProviderExposureMap:
    policies = await read_provider_exposure(database)
    return {key: policy for key, policy in policies.items() if key in _ADMINISTRATOR_KEYS}


def _gateway_candidate(candidate: ConnectorToolSearchCandidate) -> ConnectorToolSearchCandidate:
    if candidate.tool_name != APPLY.tool:
        return candidate
    schema = candidate.input_schema
    properties = schema["properties"]
    request = properties["request"]
    discriminator = request["discriminator"]
    operations = dict(discriminator["mapping"])
    hidden = {operations.pop(entry.name) for entry in APPLY.direct_only}
    description = candidate.description
    for entry in APPLY.direct_only:
        description = description.replace(entry.description, "")
    gateway_request = {
        **request,
        "discriminator": {**discriminator, "mapping": operations},
        "oneOf": [branch for branch in request["oneOf"] if branch.get("$ref") not in hidden],
    }
    return candidate.model_copy(update={
        "description": description,
        "input_schema": {
            **schema,
            "properties": {**properties, "request": gateway_request},
            "$defs": {name: value for name, value in schema["$defs"].items() if f"#/$defs/{name}" not in hidden},
        },
    })


class AdministratorGatewayProvider(InternalToolProvider):
    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [_gateway_candidate(candidate) for candidate in await super().eligible_search_candidates()]

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> ToolResult:
        request = arguments.get("request")
        if tool_name == APPLY.tool and isinstance(request, Mapping):
            if any(request.get("operation") == entry.name for entry in APPLY.direct_only):
                raise ToolError("Operation requires a direct administrator call")
        context = current_mcp_invocation_context()
        private = self._owner is BuiltinProvider.PORTABLE_AUTHORING or is_setup_operation(tool_name, dict(arguments))
        if context is None or not private:
            return await super().execute_tool(tool_name, arguments)
        token = set_mcp_invocation_context(replace(context, actor=McpInvocationActor()))
        try:
            return await super().execute_tool(tool_name, arguments)
        finally:
            reset_mcp_invocation_context(token)


def mount_administrator_gateways(tools: McpToolRegistry, exposure: ToolExposureRuntime) -> None:
    server = tools.server
    if not any(isinstance(layer, ConnectorAuthoringVisibility) for layer in server.middleware):
        raise ValueError("Administrator gateway providers require authoring visibility")
    exposure.routing.require_visible_candidates(_ADMINISTRATOR_KEYS)
    for owner in ADMINISTRATOR_PROVIDERS:
        provider = AdministratorGatewayProvider(
            server, server.local_provider, exposure.routing.searchable,
            owner=owner, visibility=ConnectorAuthoringVisibility,
        )
        tools.mount_gateway(provider, exposure)
