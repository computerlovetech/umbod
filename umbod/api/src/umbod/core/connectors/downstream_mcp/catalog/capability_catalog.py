from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from pydantic import ValidationError

from umbod.core.capabilities import (
    AbsentCapabilityOutputSchema,
    CapabilityIdentity,
    CapabilityKind,
    CapabilityNotFoundError,
    NormalizedCapability,
    PresentCapabilityOutputSchema,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinitionModel,
    DiscoveredPrompt,
    DiscoveredResource,
    DiscoveredResourceTemplate,
    DiscoveredTool,
    DiscoveredToolWithOutputSchema,
    ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionFound,
    ConnectorDefinitionReader,
    ConnectorIdQuery,
    ToolCatalogFound,
    ToolCatalogMissing,
    ToolCatalogStore,
)

from umbod.core.icons import Favicon


@dataclass(frozen=True)
class DownstreamCapabilityRecord:
    definition: ConnectorDefinitionModel
    capability: NormalizedCapability
    source_tool: DiscoveredTool | None = None


@dataclass(frozen=True)
class DownstreamCapabilitySnapshot:
    records: tuple[DownstreamCapabilityRecord, ...]
    connector_icons: Mapping[str, str]


class StoreBackedDownstreamCapabilityCatalog:
    def __init__(
        self, definitions: ConnectorDefinitionReader, catalogs: ToolCatalogStore
    ) -> None:
        self._definitions = definitions
        self._catalogs = catalogs

    async def list_capabilities(self) -> tuple[NormalizedCapability, ...]:
        return tuple(record.capability for record in await self.list_records())

    async def list_connector_capabilities(
        self, connector_id: str
    ) -> tuple[NormalizedCapability, ...]:
        definition = await self._definitions.get(
            ConnectorIdQuery(connector_id=connector_id)
        )
        if not isinstance(definition, ConnectorDefinitionFound):
            return ()
        return tuple(
            record.capability
            for record in await self._records_for(definition.definition)
        )

    async def resolve(self, identity: CapabilityIdentity) -> NormalizedCapability:
        return (await self.resolve_record(identity)).capability

    async def list_records(self) -> tuple[DownstreamCapabilityRecord, ...]:
        return (await self.list_snapshot()).records

    async def list_snapshot(self) -> DownstreamCapabilitySnapshot:
        records: list[DownstreamCapabilityRecord] = []
        connector_icons: dict[str, str] = {}
        for definition in (await self._definitions.list()).definitions:
            result = await self._read_snapshot(definition.connector_id)
            if isinstance(result, ToolCatalogFound):
                records.extend(normalize_catalog(definition, result.snapshot))
                connector_icons[definition.connector_id] = result.snapshot.first_server_icon_url
            else:
                connector_icons[definition.connector_id] = ""
        return DownstreamCapabilitySnapshot(tuple(records), MappingProxyType(connector_icons))

    async def resolve_record(
        self, identity: CapabilityIdentity
    ) -> DownstreamCapabilityRecord:
        if identity.connector_kind != "downstream_mcp":
            raise CapabilityNotFoundError(identity)
        definition = await self._definitions.get(ConnectorIdQuery(connector_id=identity.connector_id))
        if not isinstance(definition, ConnectorDefinitionFound):
            raise CapabilityNotFoundError(identity)
        for record in await self._records_for(definition.definition):
            if record.capability.identity == identity:
                return record
        raise CapabilityNotFoundError(identity)

    async def has_connector(self, connector_id: str) -> bool:
        return isinstance(await self._read_snapshot(connector_id), ToolCatalogFound)

    async def _read_snapshot(self, connector_id: str) -> ToolCatalogFound | ToolCatalogMissing:
        return await self._catalogs.get(ConnectorIdQuery(connector_id=connector_id))

    async def _records_for(
        self, definition: ConnectorDefinitionModel
    ) -> tuple[DownstreamCapabilityRecord, ...]:
        result = await self._read_snapshot(definition.connector_id)
        if not isinstance(result, ToolCatalogFound):
            return ()
        return normalize_catalog(definition, result.snapshot)


def normalize_catalog(
    definition: ConnectorDefinitionModel, snapshot: ToolCatalogSnapshot
) -> tuple[DownstreamCapabilityRecord, ...]:
    connector_metadata = {
        "connector_display_name": definition.display_name,
        "connector_icon_url": _catalog_icon_url(snapshot),
    }
    records: list[DownstreamCapabilityRecord] = []
    for tool in snapshot.tools:
        records.append(
            DownstreamCapabilityRecord(
                definition,
                _normalize_tool(tool).model_copy(update=connector_metadata),
                tool,
            )
        )
    for prompt in snapshot.prompts:
        records.append(
            DownstreamCapabilityRecord(
                definition,
                _normalize_prompt(definition.connector_id, prompt).model_copy(update=connector_metadata),
            )
        )
    for resource in snapshot.resources:
        records.append(
            DownstreamCapabilityRecord(
                definition,
                _normalize_resource(definition.connector_id, resource).model_copy(update=connector_metadata),
            )
        )
    for template in snapshot.resource_templates:
        records.append(
            DownstreamCapabilityRecord(
                definition,
                _normalize_resource_template(definition.connector_id, template).model_copy(update=connector_metadata),
            )
        )
    return tuple(records)


def _catalog_icon_url(snapshot: ToolCatalogSnapshot) -> str:
    if not snapshot.server_icons:
        return ""
    icon = snapshot.server_icons[0]
    try:
        return Favicon(url=icon.src, mime_type=icon.mime_type).url
    except ValidationError:
        return ""


def _identity(
    connector_id: str, capability_kind: CapabilityKind, capability_key: str
) -> CapabilityIdentity:
    return CapabilityIdentity(
        connector_kind="downstream_mcp",
        connector_id=connector_id,
        capability_kind=capability_kind,
        capability_key=capability_key,
    )


def _normalize_tool(tool: DiscoveredTool) -> NormalizedCapability:
    output_schema = (
        PresentCapabilityOutputSchema(schema=tool.output_schema)
        if isinstance(tool, DiscoveredToolWithOutputSchema)
        else AbsentCapabilityOutputSchema()
    )
    read_only_hint = tool.annotations.get("readOnlyHint")
    return NormalizedCapability(
        identity=_identity(tool.identity.connector_id, "tool", tool.identity.downstream_name),
        title=tool.title,
        description=tool.description.strip() or tool.title,
        description_is_fallback=not tool.description.strip(),
        input_schema=tool.input_schema,
        output_schema=output_schema,
        read_only_hint=read_only_hint if isinstance(read_only_hint, bool) else "unknown",
    )


def _normalize_prompt(connector_id: str, prompt: DiscoveredPrompt) -> NormalizedCapability:
    return NormalizedCapability(
        identity=_identity(connector_id, "prompt", prompt.name),
        title=prompt.title or prompt.name,
        description=prompt.description.strip() or prompt.name,
        description_is_fallback=not prompt.description.strip(),
        input_schema={"type": "object", "properties": {}},
        output_schema=AbsentCapabilityOutputSchema(),
    )


def _normalize_resource(connector_id: str, resource: DiscoveredResource) -> NormalizedCapability:
    return NormalizedCapability(
        identity=_identity(connector_id, "resource", resource.uri),
        title=resource.title or resource.name,
        description=resource.description.strip() or resource.name,
        description_is_fallback=not resource.description.strip(),
        input_schema={"type": "object", "properties": {}},
        output_schema=AbsentCapabilityOutputSchema(),
    )


def _normalize_resource_template(
    connector_id: str, template: DiscoveredResourceTemplate
) -> NormalizedCapability:
    return NormalizedCapability(
        identity=_identity(connector_id, "resource_template", template.uri_template),
        title=template.title or template.name,
        description=template.description.strip() or template.name,
        description_is_fallback=not template.description.strip(),
        input_schema={"type": "object", "properties": {}},
        output_schema=AbsentCapabilityOutputSchema(),
    )
