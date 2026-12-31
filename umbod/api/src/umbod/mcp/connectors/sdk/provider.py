from asyncio import Lock
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace

from fastmcp.exceptions import ToolError
from fastmcp.prompts.base import Prompt
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.server.providers.base import Provider
from fastmcp.tools import Tool, ToolResult
from fastmcp.utilities.versions import VersionSpec
from pydantic import JsonValue

from umbod.core.connectors.sdk.managed.runtime_projection import (
    DatabaseSdkProjection, SdkCapabilityDescriptor, SdkIneligible,
)
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.core.tool_exposure import ExposureMode
from umbod.mcp.connectors.invocation_route import invocation_route
from umbod.mcp.tools.exposure import ProviderRouting
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate

from .code_names import sdk_code_function
from .execution import SdkExecution, SdkRuntimePool
from .permissions import CachedSdkAuthority
from .reads import ManagedReads
from .request import SdkRequestCaller
from .responses import sdk_identity, sdk_output_schema, sdk_response_adapter, sdk_tool_response
from .uploads import ManagedUploads, is_upload


type ComponentVersion = VersionSpec | None


class SdkVisibility:
    def __init__(
        self,
        caller: SdkRequestCaller,
        authority: CachedSdkAuthority,
        pool: SdkRuntimePool,
    ) -> None:
        self._caller = caller
        self._authority = authority
        self._pool = pool

    def capture(self) -> ConnectorGrants:
        token = self._caller.current_token()
        if token is None or isinstance(self._pool.runtime, SdkIneligible):
            return ConnectorGrants(frozenset(), frozenset())
        return self._authority.capture(token)

    def allows(self, descriptor: SdkCapabilityDescriptor) -> bool:
        return _allows(self.capture(), descriptor)


def _allows(grants: ConnectorGrants, descriptor: SdkCapabilityDescriptor) -> bool:
    ref = descriptor.permission_ref
    return grants.allows_sdk_capability(ref.connector_id, ref.capability_kind, ref.capability_key)


class ManagedSdkTool(Tool):
    def __init__(
        self, name: str, descriptor: SdkCapabilityDescriptor, visibility: SdkVisibility,
        execution: SdkExecution, response_factory: ToolResponseMetadataFactory, route: ExposureMode,
    ) -> None:
        tool = descriptor.capability
        super().__init__(
            name=name, title=tool.name, description=tool.description, parameters=deepcopy(tool.input_schema),
            output_schema=sdk_output_schema(descriptor), meta=sdk_identity(descriptor),
        )
        self._descriptor = descriptor
        self._visibility = visibility
        self._execution = execution
        self._response_factory = response_factory
        self._route = route

    @property
    def exposure_identity(self) -> tuple[str, str]:
        ref = self._descriptor.permission_ref
        return ref.connector_id, ref.capability_key

    def is_visible(self) -> bool:
        return self._visibility.allows(self._descriptor)

    async def run(self, arguments: dict[str, JsonValue]) -> ToolResult:
        adapter = sdk_response_adapter(self._response_factory, self, self._descriptor)

        async def invoke(values: dict[str, JsonValue]) -> ToolResult:
            result = await self._execution.invoke(self._descriptor, values, self._route)
            return sdk_tool_response(result, adapter)

        return await adapter.invoke(invoke, arguments)


@dataclass(frozen=True, slots=True)
class _Projection:
    tools: Mapping[str, SdkCapabilityDescriptor]
    aliases: Mapping[str, str]
    reads: ManagedReads
    uploads: ManagedUploads


class ManagedSdkProvider(Provider):
    def __init__(
        self, projection: DatabaseSdkProjection, visibility: SdkVisibility, execution: SdkExecution,
        *, response_factory: ToolResponseMetadataFactory, routing: ProviderRouting, max_file_bytes: int,
    ) -> None:
        super().__init__()
        self._projection = projection
        self._visibility = visibility
        self._execution = execution
        self._response_factory = response_factory
        self._routing = routing
        self._max_file_bytes = max_file_bytes
        self._refresh = Lock()
        self._snapshot = self._build(())

    def _build(self, descriptors: tuple[SdkCapabilityDescriptor, ...]) -> _Projection:
        tools = tuple(entry for entry in descriptors if entry.capability.kind == "tool" and not is_upload(entry))
        named = {
            sdk_public_tool_name(entry.connector_id, entry.declared_connector_id, entry.capability.key): entry
            for entry in tools
        }
        uploads = ManagedUploads(
            descriptors, self._visibility, self._execution, self._response_factory, self._max_file_bytes,
        )
        if len(named) != len(tools) or not named.keys().isdisjoint(uploads.tool_names):
            raise ValueError("SDK tool names are ambiguous")
        aliases = {
            name: sdk_code_function(entry.connector_id, entry.declared_connector_id, entry.capability.key)
            for name, entry in named.items()
        }
        if len(set(aliases.values())) != len(tools):
            raise ValueError("SDK code names are ambiguous")
        reads = ManagedReads(descriptors, self._visibility, self._execution)
        return _Projection(dict(sorted(named.items())), aliases, reads, uploads)

    async def reconcile(self) -> None:
        async with self._refresh:
            descriptors = await self._projection.read_capabilities()
            snapshot = self._build(descriptors)
            previous = self._snapshot.uploads
            if previous.matches(snapshot.uploads):
                snapshot = replace(snapshot, uploads=previous)
            self._routing.replace_managed_direct(frozenset(
                entry.permission_ref.connector_id for entry in descriptors if entry.direct_only
            ))
            self._snapshot = snapshot
            if snapshot.uploads is not previous:
                previous.retire()

    def _visible_tools(self) -> tuple[tuple[str, SdkCapabilityDescriptor], ...]:
        grants = self._visibility.capture()
        return tuple(
            (name, descriptor) for name, descriptor in self._snapshot.tools.items() if _allows(grants, descriptor)
        )

    def _tool(
        self, name: str, descriptor: SdkCapabilityDescriptor, route: ExposureMode,
    ) -> ManagedSdkTool:
        return ManagedSdkTool(name, descriptor, self._visibility, self._execution, self._response_factory, route)

    async def _list_tools(self) -> Sequence[Tool]:
        return (
            *(self._tool(name, descriptor, "direct") for name, descriptor in self._visible_tools()),
            *await self._snapshot.uploads.list_tools(),
        )

    async def _get_tool(self, name: str, *versions: ComponentVersion) -> Tool | None:
        if not _matches_version(versions):
            return None
        descriptor = self._snapshot.tools.get(name)
        if descriptor is None:
            return await self._snapshot.uploads.get_tool(name)
        if not self._visibility.allows(descriptor):
            return None
        return self._tool(name, descriptor, "direct")

    async def _list_prompts(self) -> Sequence[Prompt]:
        return await self._snapshot.reads.list_prompts()

    async def _get_prompt(self, name: str, *versions: ComponentVersion) -> Prompt | None:
        if not _matches_version(versions):
            return None
        return await self._snapshot.reads.get_prompt(name)

    async def _list_resources(self) -> Sequence[Resource]:
        snapshot = self._snapshot
        return (*await snapshot.reads.list_resources(), *await snapshot.uploads.list_resources())

    async def _get_resource(self, uri: str, *versions: ComponentVersion) -> Resource | None:
        if not _matches_version(versions):
            return None
        snapshot = self._snapshot
        resource = await snapshot.reads.get_resource(str(uri)) or await snapshot.uploads.get_resource(str(uri))
        return resource

    async def _list_resource_templates(self) -> Sequence[ResourceTemplate]:
        return await self._snapshot.reads.list_resource_templates()

    async def _get_resource_template(self, uri: str, *versions: ComponentVersion) -> ResourceTemplate | None:
        if not _matches_version(versions):
            return None
        return await self._snapshot.reads.get_resource_template(str(uri))

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [
            ConnectorToolSearchCandidate(
                tool_name=name,
                description=descriptor.capability.description,
                connector_id=descriptor.permission_ref.connector_id,
                connector_display_name=descriptor.connector_name,
                connector_capability_description=descriptor.connector_capability_description,
                operation_name=descriptor.capability.key,
                input_schema=deepcopy(descriptor.capability.input_schema),
                output_schema=sdk_output_schema(descriptor),
                code_function_name=self._snapshot.aliases[name],
            )
            for name, descriptor in self._visible_tools() if not descriptor.direct_only
        ]

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return (*self._snapshot.tools, *self._snapshot.uploads.tool_names)

    async def owns_tool(self, tool_name: str) -> bool:
        descriptor = self._snapshot.tools.get(tool_name)
        return descriptor is not None and not descriptor.direct_only and self._visibility.allows(descriptor)

    async def execute_tool(self, tool_name: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        descriptor = self._snapshot.tools.get(tool_name)
        if descriptor is None or descriptor.direct_only:
            raise ToolError("SDK tool is not available")
        route = invocation_route.get()
        if route not in ("deferred", "code_mode"):
            raise ToolError("SDK tool is not available")
        return await self._tool(tool_name, descriptor, route).run(dict(arguments))


def _matches_version(versions: tuple[ComponentVersion, ...]) -> bool:
    match versions:
        case () | (None,):
            return True
        case (VersionSpec() as version,):
            return version.matches(None)
        case _:
            return False
