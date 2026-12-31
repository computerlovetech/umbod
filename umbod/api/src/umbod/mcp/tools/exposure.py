from collections.abc import Sequence
from typing import Protocol, TypedDict, Unpack, runtime_checkable

from fastmcp import FastMCP
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.tools import Tool
from fastmcp.utilities.versions import VersionSpec

from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.system_settings.target_exposure import NO_TARGET_EXPOSURE, TargetExposure
from umbod.core.tool_exposure import (
    BuiltinProvider, Exposure, ExposureMode, ProviderExposure, ProviderExposureMap, deployment_policy, exposure_options,
    resolve_exposure,
)
from umbod.mcp.auth.membership import current_restricted_grants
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
        connector_mode: ExposureMode,
    ) -> None:
        self._connector_default = ProviderExposure(mode=connector_mode)
        self._managed_direct: frozenset[str] = frozenset()
        self._internal_default = ProviderExposure()
        self._server = server
        self._visibility_required: frozenset[str] = frozenset()
        self.replace(policies)

    def replace_managed_direct(self, connector_ids: frozenset[str]) -> None:
        self._managed_direct = frozenset(f"connector:{identifier}" for identifier in connector_ids)
        self.replace(self._configured)

    def require_visible_candidates(self, keys: frozenset[str]) -> None:
        self._visibility_required |= keys
        self.replace(self._configured)

    def replace(self, policies: ProviderExposureMap) -> None:
        self._configured = policies
        policies = policies | dict.fromkeys(self._managed_direct, ProviderExposure(mode="direct"))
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
        if self._group_overrides or current_request_connector_scope() or current_restricted_grants(self._server) is not None:
            return frozenset()
        return self._unconditional

    @property
    def caller_specific(self) -> bool:
        return current_restricted_grants(self._server) is not None or self.gateways != self.unconditional_gateways

    def _policy(self, key: str) -> ProviderExposure:
        if key.startswith("connector:"):
            return self._policies.get(key, self._connector_default)
        return self._policies.get(key, self._internal_default)

    def _target_exposure(self, key: str) -> TargetExposure:
        if key.startswith("connector:"):
            grants = current_restricted_grants(self._server)
            if isinstance(grants, ConnectorGrantSnapshot):
                return grants.target_exposure
        return NO_TARGET_EXPOSURE

    def searchable(self, key: str) -> bool:
        override = self._target_exposure(key).active(key)
        if override is not None:
            return key not in self._managed_direct and override != "direct"
        return any(option.searchable for option in self._policy(key).options)

    def resolve(self, connector_id: str, operation: str) -> Exposure:
        key = connector_id if connector_id.startswith("internal:") else f"connector:{connector_id}"
        policy = self._policy(key)
        groups = granting_groups(self._server, key, operation) if policy.groups else frozenset()
        decision = resolve_exposure(
            policy, groups, direct_only=key in self._managed_direct, override=self._target_exposure(key).active(key),
        )
        return Exposure(mode=decision.mode)


class DirectToolExposure(Transform):
    def __init__(self, routing: ProviderRouting) -> None:
        self._routing = routing

    def _visible(self, tool: Tool) -> bool:
        from umbod.mcp.tools.registration import ObservedFunctionTool

        if isinstance(tool, ProviderTool):
            identity = tool.exposure_identity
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
