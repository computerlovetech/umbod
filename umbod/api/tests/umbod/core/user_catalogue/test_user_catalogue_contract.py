import pytest

from umbod.core.capabilities import (
    AbsentCapabilityOutputSchema, CapabilityAvailability, CapabilityIdentity,
    InMemoryCapabilityCatalog, NormalizedCapability, PresentCapabilityOutputSchema,
)
from umbod.core.capabilities.descriptions import SystemConnectorCapabilityDescriptionOverrideStore
from umbod.core.capabilities.domain import CapabilityKind, CapabilityOutputSchema
from umbod.core.invocation import ConnectorKind
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet, GroupPermissionSummary
from umbod.core.user_catalogue import CatalogueConnector, CatalogueSource, UserCatalogueReader, UserCatalogueService
from umbod.core.user_catalogue.in_memory import InMemoryCatalogueSource
from umbod.core.user_catalogue.shared import ExplicitCapabilityPermissions, SharedCatalogueSource


class CurrentGrants:
    def __init__(self, capabilities: tuple[ConnectorCapabilityRef, ...]) -> None:
        self.capabilities = capabilities

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        return GroupPermissionSet(group_id, ("weather",), self.capabilities)

    async def list_group_identifiers(self) -> tuple[GroupPermissionSummary, ...]:
        return (GroupPermissionSummary(group_id="team"),)

    async def list_all_group_permissions(self) -> tuple[GroupPermissionSet, ...]:
        return (await self.list_group_permissions("team"),)


class AvailabilityGates:
    def __init__(self, published: bool, active: bool, ready: bool) -> None:
        self.published = published
        self.active = active
        self.ready = ready

    async def is_published(self, identity: CapabilityIdentity) -> bool:
        return self.published

    async def is_enabled(self, identity: CapabilityIdentity) -> bool:
        return self.active

    async def is_ready(self, identity: CapabilityIdentity) -> bool:
        return self.ready


def _capability(
    kind: ConnectorKind, capability_kind: CapabilityKind, output_schema: CapabilityOutputSchema,
) -> NormalizedCapability:
    return NormalizedCapability(
        identity=CapabilityIdentity(
            connector_kind=kind, connector_id="weather", capability_kind=capability_kind,
            capability_key="lookup",
        ),
        title="Readable title", description="Safe description",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        output_schema=output_schema,
        connector_display_name="Weather", connector_capability_description="Weather capabilities",
    )


def _explicit_grant(capability_kind: CapabilityKind) -> tuple[ConnectorCapabilityRef, ...]:
    return (ConnectorCapabilityRef("weather", capability_kind, "lookup"),)


def _catalogue_source(
    capability: NormalizedCapability, gates: AvailabilityGates, grants: CurrentGrants,
) -> CatalogueSource:
    return SharedCatalogueSource(
        InMemoryCapabilityCatalog((capability,)),
        CapabilityAvailability(gates, gates, gates, ExplicitCapabilityPermissions(grants, ("team",))),
        SystemConnectorCapabilityDescriptionOverrideStore(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,capability_kind,output_schema", [
    pytest.param("downstream_mcp", "tool", AbsentCapabilityOutputSchema(), id="tool-without-output-schema"),
    pytest.param(
        "downstream_mcp", "tool",
        PresentCapabilityOutputSchema(schema={"type": "object", "properties": {"result": {"type": "string"}}}),
        id="tool-with-output-schema",
    ),
    pytest.param("downstream_mcp", "prompt", AbsentCapabilityOutputSchema(), id="prompt"),
    pytest.param(
        "downstream_mcp", "resource", PresentCapabilityOutputSchema(schema={"type": "object"}),
        id="resource-omits-schema",
    ),
    pytest.param("downstream_mcp", "resource_template", AbsentCapabilityOutputSchema(), id="resource-template"),
])
async def test_catalogue_contract_serializes_available_capabilities(
    kind: ConnectorKind, capability_kind: CapabilityKind, output_schema: CapabilityOutputSchema,
) -> None:
    capability = _capability(kind, capability_kind, output_schema)
    grants = CurrentGrants(_explicit_grant(capability_kind))
    source = _catalogue_source(capability, AvailabilityGates(True, True, True), grants)

    connector, = await source.list_connectors()
    assert connector.kind == kind
    summary, = connector.capabilities
    assert summary.name == "Readable title"
    payload = connector.model_dump(mode="json")["capabilities"][0]
    expected = {
        "kind": capability_kind, "key": "lookup", "name": "Readable title",
        "description": "Safe description",
    }
    if capability_kind == "tool":
        expected.update(input_schema=capability.input_schema, output_schema=output_schema.model_dump(mode="json"))
    assert payload == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("published,active,ready", [
    pytest.param(False, True, True, id="unpublished"),
    pytest.param(True, False, True, id="disabled"),
    pytest.param(True, True, False, id="not-ready"),
])
async def test_catalogue_contract_requires_every_current_shared_gate(
    published: bool, active: bool, ready: bool,
) -> None:
    capability = _capability("downstream_mcp", "tool", AbsentCapabilityOutputSchema())
    grants = CurrentGrants(_explicit_grant("tool"))
    source = _catalogue_source(capability, AvailabilityGates(published, active, ready), grants)

    assert await source.list_connectors() == ()


@pytest.mark.asyncio
async def test_catalogue_contract_tracks_explicit_capability_grants() -> None:
    capability = _capability("downstream_mcp", "tool", AbsentCapabilityOutputSchema())
    grants = CurrentGrants(())
    source = _catalogue_source(capability, AvailabilityGates(True, True, True), grants)

    assert await source.list_connectors() == ()
    grants.capabilities = _explicit_grant("tool")
    connector, = await source.list_connectors()
    summary, = connector.capabilities
    assert summary.key == "lookup"
    grants.capabilities = ()
    assert await source.list_connectors() == ()


@pytest.mark.asyncio
async def test_in_memory_source_composes_through_public_reader_contract() -> None:
    connector = CatalogueConnector(
        connector_id="personal", kind="downstream_mcp", display_name="Personal",
        capability_description="Permitted personal tools", ownership="personal", capabilities=(),
    )
    source: CatalogueSource = InMemoryCatalogueSource((connector,))
    reader: UserCatalogueReader = UserCatalogueService((source,), True, "opaque-identity")
    catalogue = await reader.read()
    assert catalogue.identity_key == "opaque-identity"
    assert catalogue.connectors == (connector,)
