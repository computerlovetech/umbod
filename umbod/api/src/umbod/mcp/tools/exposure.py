from collections.abc import Sequence
from typing import Protocol, TypedDict, Unpack, runtime_checkable

from fastmcp import FastMCP
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.tools import Tool
from fastmcp.utilities.versions import VersionSpec

from umbod.core.tool_exposure import (
    BuiltinProvider, Exposure, ExposureMode, ProviderExposure, ProviderExposureMap, deployment_policy, exposure_options,
)
from umbod.mcp.connector_scope import current_request_connector_scope
from umbod.mcp.tools.exposure_groups import granting_groups


class ToolLookup(TypedDict, total=False):
    version: VersionSpec | None


@runtime_checkable
class ProviderTool(Protocol):
    @property
    def exposure_identity(self) -> tuple[str, str]: ...


def hosted_exposure(
    policies: ProviderExposureMap, keys: frozenset[str], default_mode: ExposureMode,
) -> ProviderExposureMap:
    default = ProviderExposure(mode=default_mode)
    return {key: deployment_policy(policies.get(key, default), default_mode, direct_only=False) for key in keys}


class ProviderRouting:
    def __init__(
        self, server: FastMCP, policies: ProviderExposureMap, *,
        connector_mode: ExposureMode, direct_only: frozenset[str],
    ) -> None:
        self._connector_default = ProviderExposure(mode=connector_mode)
        self._direct_only = {
            key: deployment_policy(self._connector_default, connector_mode, direct_only=True) for key in direct_only
        }
        self._internal_default = ProviderExposure()
        self._server = server
        self._visibility_required: frozenset[str] = frozenset()
        self.replace(policies)

    def require_visible_candidates(self, keys: frozenset[str]) -> None:
        self._visibility_required |= keys
        self.replace(self._policies)

    def replace(self, policies: ProviderExposureMap) -> None:
        policies = policies | self._direct_only
        fallback = self._connector_default.executors
        executors = frozenset(name for option in exposure_options(policies) for name in option.executors).union(fallback)
        self._policies = policies
        self.gateways = executors | {"search_tools"} if executors else executors

        self._group_overrides = any(policy.groups for policy in policies.values())
        unconditional = frozenset(
            executor for key, policy in policies.items()
            if key not in self._visibility_required for executor in policy.executors
        ).union(fallback)
        self._unconditional = unconditional | {"search_tools"} if unconditional else unconditional

    @property
    def unconditional_gateways(self) -> frozenset[str]:
        if self._group_overrides or current_request_connector_scope():
            return frozenset()
        return self._unconditional

    @property
    def caller_specific(self) -> bool:
        return self.gateways != self.unconditional_gateways

    def _policy(self, key: str) -> ProviderExposure:
        if key.startswith("connector:"):
            return self._policies.get(key, self._connector_default)
        return self._policies.get(key, self._internal_default)

    def searchable(self, key: str) -> bool:
        return any(option.searchable for option in self._policy(key).options)

    def resolve(self, connector_id: str, operation: str) -> Exposure:
        if connector_id.startswith("internal:"):
            key = connector_id
        else:
            key = f"connector:{connector_id}"
        policy = self._policy(key)
        if not policy.groups:
            return policy
        grant_key = connector_id if connector_id.startswith("portable:") else key
        return policy.effective(granting_groups(self._server, grant_key, operation))


class DirectToolExposure(Transform):
    def __init__(self, routing: ProviderRouting, native: dict[str, tuple[str, str]]) -> None:
        self._routing = routing
        self._native = native

    def _visible(self, tool: Tool) -> bool:
        from umbod.mcp.tools.registration import ObservedFunctionTool

        if isinstance(tool, ProviderTool):
            identity = tool.exposure_identity
        elif tool.name in self._native:
            identity = self._native[tool.name]
        elif isinstance(tool, ObservedFunctionTool) and isinstance(tool.owner, BuiltinProvider):
            identity = tool.owner.value.key, tool.name
        else:
            return True
        return self._routing.resolve(*identity).mode == "direct"

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return tuple(tool for tool in tools if self._visible(tool))

    async def get_tool(
        self, name: str, call_next: GetToolNext, **options: Unpack[ToolLookup],
    ) -> Tool | None:
        tool = await call_next(name, **options)
        return tool if tool is not None and self._visible(tool) else None
