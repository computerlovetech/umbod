from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.activation.domain import ActivationStatus
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.activation.stores.service import SessionActivationReader
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.domain import JsonObject, PresentCapabilityOutputSchema
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredToolWithOutputSchema,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionMissing,
    ConnectorDefinitionReader,
    ConnectorIdQuery,
    ToolCatalogFound,
    ToolCatalogStore,
)
from umbod.core.connectors.native.capabilities import NativeCapabilityCatalog
from umbod.core.connectors.native.registry import (
    ConnectorDefinitionFilter,
    ConnectorRegistry,
)
from umbod.core.connectors.native.registry.domain import (
    ConnectorPromptCatalogDescription,
)
from umbod.core.connectors.portable.managed.administration import (
    PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventoryAvailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound
from umbod.core.invocation.policy import (
    ConnectorKind,
    InvocationPolicyMode,
)
from umbod.core.invocation.policy_store import SessionPolicyReader
from umbod.core.invocation.tools.configuration_read import (
    ConnectorActivationReader,
    ToolPolicyReader,
    read_tool_configuration_snapshots,
)
from umbod.core.persistence import ReadSession
from umbod.proxies import Model

from ..connectors.native_inventory import NativeConnectorNotFound

type ProjectedOutputSchema = JsonObject | None
type ProjectedDiscoveryTime = datetime | None


class _Tool(Model):
    name: str = Field(min_length=1)
    title: str
    description: str
    input_schema: JsonObject
    output_schema: ProjectedOutputSchema


class CatalogTool(_Tool):
    activation_status: ActivationStatus
    invocation_mode: InvocationPolicyMode
    policy_revision: int = Field(ge=0)


class CatalogPromptArgument(Model):
    name: str
    description: str
    required: bool


class CatalogPrompt(Model):
    name: str
    description: str
    arguments: tuple[CatalogPromptArgument, ...]
    activation_status: ActivationStatus


class _Resource(Model):
    kind: Literal["resource", "resource_template"]
    name: str
    description: str
    uri: str


class CatalogResource(_Resource):
    activation_status: ActivationStatus


@dataclass
class CapabilityDeclarations:
    requires_direct_tools: bool = False
    tools: tuple[_Tool, ...] = ()
    tools_status: Literal["available", "unavailable"] = "unavailable"
    discovered_at: datetime | Literal["not_discovered"] = "not_discovered"
    base_description: str = ""
    prompts: Sequence[ConnectorPromptCatalogDescription | DiscoveredPrompt] = ()
    resources: tuple[_Resource, ...] = ()

    @property
    def identities(self) -> set[tuple[str, str]]:
        return (
            {("tool", tool.name) for tool in self.tools}
            | {("prompt", prompt.name) for prompt in self.prompts}
            | {(resource.kind, resource.uri) for resource in self.resources}
        )


def set_portable_tools(declarations: CapabilityDeclarations, inventory: ManagedToolInventoryAvailable) -> None:
    declarations.tools = tuple(
        _Tool(
            name=item.operation_name, title=item.operation_name, description=item.description,
            input_schema=item.input_schema, output_schema=None,
        )
        for item in inventory.tools
    )
    declarations.tools_status = "available"


class CapabilityProjection(Model):
    tools: tuple[CatalogTool, ...] = ()
    tools_status: Literal["available", "unavailable"] = "unavailable"
    discovered_at: ProjectedDiscoveryTime = Field(default=None)
    prompts: tuple[CatalogPrompt, ...] = ()
    resources: tuple[CatalogResource, ...] = ()


@dataclass(frozen=True)
class CapabilityCatalog:
    native: Callable[[], ConnectorRegistry]
    downstream: Callable[[], Awaitable[tuple[ConnectorDefinitionReader, ToolCatalogStore]]]
    portable: PortableConnectorCatalog
    portable_description: Callable[[UUID], Awaitable[str]]
    activations: ConnectorActivationReader
    policies: ToolPolicyReader

    def in_session(self, session: ReadSession) -> "CapabilityCatalog":
        return replace(
            self, activations=SessionActivationReader(session, CAPABILITY_ACTIVATION_STATE_TABLE),
            policies=SessionPolicyReader(session),
        )

    async def declarations(
        self, kind: ConnectorKind, connector_id: str, include: frozenset[str],
    ) -> CapabilityDeclarations:
        declarations = CapabilityDeclarations()
        if kind == "native":
            await self._native(connector_id, include, declarations)
        elif kind == "downstream_mcp":
            await self._downstream(connector_id, include, declarations)
        else:
            await self._portable(connector_id, include, declarations)
        return declarations

    async def project(
        self, key: ConnectorCapabilityDescriptionKey, include: frozenset[str], declarations: CapabilityDeclarations,
    ) -> CapabilityProjection:
        projection = CapabilityProjection()
        if "tools" in include:
            projection.tools = await self._tools(key.kind, key.connector_id, declarations.tools)
            projection.tools_status = declarations.tools_status
            projection.discovered_at = declarations.discovered_at if isinstance(declarations.discovered_at, datetime) else None
        if "prompts" in include:
            projection.prompts = await self._prompts(key.kind, key.connector_id, declarations.prompts)
        if "resources" in include:
            projection.resources = await self._resources(key.kind, key.connector_id, declarations.resources)
        return projection

    async def _native(
        self, connector_id: str, include: frozenset[str], projection: CapabilityDeclarations,
    ) -> None:
        definition = self.native().get_connector_definition(
            connector_id, ConnectorDefinitionFilter(
                availability="registered" if include == {"description"} else "available"
            )
        )
        if definition is None:
            raise NativeConnectorNotFound(connector_id)
        projection.requires_direct_tools = definition.requires_direct_tools
        if "description" in include:
            projection.base_description = definition.metadata.capability_description
        if "tools" in include:
            catalog = NativeCapabilityCatalog.from_definition(definition)
            tools = tuple(
                _Tool(
                    name=item.identity.capability_key,
                    title=item.title,
                    description=item.description,
                    input_schema=item.input_schema,
                    output_schema=item.output_schema.schema_
                    if isinstance(item.output_schema, PresentCapabilityOutputSchema) else None,
                )
                for item in await catalog.list_capabilities()
                if item.identity.capability_kind == "tool"
            )
            projection.tools = tools
            projection.tools_status = "available"
        if "prompts" in include:
            projection.prompts = definition.prompt_descriptions
        if "resources" in include:
            resources = tuple(
                _Resource.model_validate(item, from_attributes=True) for item in definition.resource_descriptions
            )
            projection.resources = resources

    async def _downstream(
        self, connector_id: str, include: frozenset[str], projection: CapabilityDeclarations,
    ) -> None:
        definitions, catalogs = await self.downstream()
        query = ConnectorIdQuery(connector_id=connector_id)
        definition = await definitions.get(query)
        if isinstance(definition, ConnectorDefinitionMissing):
            raise DownstreamConnectorNotFoundError(connector_id)
        if "description" in include:
            projection.base_description = definition.definition.capability_description
        if not include.intersection({"tools", "prompts", "resources"}):
            return
        result = await catalogs.get(query)
        if not isinstance(result, ToolCatalogFound):
            return
        snapshot = result.snapshot
        if "tools" in include:
            tools = tuple(
                _Tool(
                    name=tool.identity.downstream_name,
                    title=tool.title,
                    description=tool.description,
                    input_schema=tool.input_schema,
                    output_schema=tool.output_schema if isinstance(tool, DiscoveredToolWithOutputSchema) else None,
                )
                for tool in snapshot.tools
            )
            projection.tools = tools
            projection.tools_status = "available"
            projection.discovered_at = snapshot.discovered_at
        if "prompts" in include:
            projection.prompts = snapshot.prompts
        if "resources" in include:
            resources = tuple(
                _Resource(kind="resource", name=item.name, description=item.description, uri=item.uri)
                for item in snapshot.resources
            ) + tuple(
                _Resource(kind="resource_template", name=item.name, description=item.description, uri=item.uri_template)
                for item in snapshot.resource_templates
            )
            projection.resources = resources

    async def _portable(
        self, connector_id: str, include: frozenset[str], projection: CapabilityDeclarations,
    ) -> None:
        try:
            managed_id = UUID(connector_id)
        except ValueError:
            raise ManagedConnectorNotFound() from None
        if "description" in include:
            projection.base_description = await self.portable_description(managed_id)
        elif "tools" not in include:
            await self.portable.require_connector(managed_id)
        if "tools" not in include:
            return
        inventory = await self.portable.read_tool_inventory(managed_id)
        if not isinstance(inventory, ManagedToolInventoryAvailable):
            return
        set_portable_tools(projection, inventory)

    async def _tools(
        self, kind: ConnectorKind, connector_id: str, tools: tuple[_Tool, ...],
    ) -> tuple[CatalogTool, ...]:
        try:
            configuration = await read_tool_configuration_snapshots(
                kind, connector_id, (tool.name for tool in tools), self.activations, self.policies,
            )
        except Exception:
            if kind == "portable":
                raise PortableRuntimeUnavailable() from None
            raise
        return tuple(
            CatalogTool(
                **tool.model_dump(),
                activation_status=state.activation_status,
                invocation_mode=state.invocation_mode,
                policy_revision=state.policy_revision,
            )
            for tool, state in zip(tools, configuration, strict=True)
        )

    async def _prompts(
        self, kind: ConnectorKind, connector_id: str,
        prompts: Sequence[ConnectorPromptCatalogDescription | DiscoveredPrompt],
    ) -> tuple[CatalogPrompt, ...]:
        if not prompts:
            return ()
        statuses = await self.activations.get_connector_statuses(kind, connector_id, "prompt")
        return tuple(
            CatalogPrompt(
                name=prompt.name,
                description=prompt.description,
                arguments=tuple(
                    CatalogPromptArgument.model_validate(argument, from_attributes=True)
                    for argument in prompt.arguments
                ),
                activation_status=statuses.get(prompt.name, ActivationStatus.DISABLED),
            )
            for prompt in prompts
        )

    async def _resources(
        self, kind: ConnectorKind, connector_id: str, resources: tuple[_Resource, ...],
    ) -> tuple[CatalogResource, ...]:
        statuses = {
            category: await self.activations.get_connector_statuses(kind, connector_id, category)
            for category in {resource.kind for resource in resources}
        }
        return tuple(
            CatalogResource(
                **item.model_dump(),
                activation_status=statuses[item.kind].get(item.uri, ActivationStatus.DISABLED),
            )
            for item in resources
        )
