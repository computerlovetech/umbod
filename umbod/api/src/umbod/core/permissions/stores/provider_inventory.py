from dataclasses import dataclass

from pydantic import ValidationError

from umbod.core.activation.stores.reads import plan_activation_reads
from umbod.core.connectors.downstream_mcp.catalog.capability_catalog import normalize_catalog
from umbod.core.connectors.downstream_mcp.models import ToolCatalogSnapshot, uses_personal_oauth
from umbod.core.connectors.downstream_mcp.stores.definitions import read_definition_in_session
from umbod.core.connectors.downstream_mcp.stores.discovery_generation import discovery_generations
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionFound
from umbod.core.connectors.downstream_mcp.stores.schema import (
    CONNECTOR_DEFINITION_TABLE, TOOL_CATALOG_CONNECTOR_ID, TOOL_CATALOG_TABLE,
)
from umbod.core.connectors.sdk.managed.evidence import runtime_capabilities
from umbod.core.connectors.sdk.managed.pinned_source import (
    PinnedSdkBundle, find_managed_connector, find_pinned_manifest,
)
from umbod.core.connectors.sdk.managed.readiness_store import configuration_exists
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_READINESS_TABLE, READINESS_CONNECTOR_ID, ManagedConnectorRow,
)
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.permissions.domain import ConnectorCapabilityRef, supports_connector_grant
from umbod.core.persistence import (
    AllFields, Equals, PersistenceOperationError, Query, ReadPlan, ReadSession, Unordered,
)
from umbod.core.publishing.stores.reads import plan_publication_reads


@dataclass(frozen=True, slots=True)
class ProviderInventory:
    display_name: str
    capabilities: frozenset[ConnectorCapabilityRef]
    direct_only: bool
    generation: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PinnedProvider:
    display_name: str
    bundle: PinnedSdkBundle


async def pinned_provider(session: ReadSession, key: str) -> PinnedProvider | None:
    managed = await find_managed_connector(session, managed_id_from_permission_id(key))
    if not isinstance(managed, ManagedConnectorRow):
        return None
    manifest = await find_pinned_manifest(session, managed)
    if not isinstance(manifest, tuple):
        return None
    return PinnedProvider(managed.display_name, manifest[0])


async def _sdk_inventory(session: ReadSession, key: str) -> ProviderInventory:
    pinned = await pinned_provider(session, key)
    if not pinned:
        return ProviderInventory(key, frozenset(), False, ())
    connector_id = managed_id_from_permission_id(key)
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE,
        Query(Equals(READINESS_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    bundle = pinned.bundle
    generation = (bundle.snapshot_sha256, readiness.generation if readiness else "")
    ready = readiness and readiness.ready and await configuration_exists(session, connector_id)
    entries = runtime_capabilities(bundle.inventory) if ready else ()
    return ProviderInventory(
        pinned.display_name,
        frozenset(ConnectorCapabilityRef(key, entry.kind, entry.key) for entry in entries),
        bundle.inventory.capabilities.direct_only,
        generation,
    )


async def _downstream_inventory(session: ReadSession, key: str, generation: int) -> ProviderInventory:
    unavailable = ProviderInventory(key, frozenset(), False, (str(generation),))
    result = await read_definition_in_session(session, CONNECTOR_DEFINITION_TABLE, key)
    if not isinstance(result, ConnectorDefinitionFound) or uses_personal_oauth(result.definition):
        return unavailable
    record = await session.find_one(
        TOOL_CATALOG_TABLE,
        Query(Equals(TOOL_CATALOG_CONNECTOR_ID, key), AllFields(), Unordered()),
    )
    if not record:
        return unavailable
    snapshot = ToolCatalogSnapshot.model_validate(record.snapshot)
    if snapshot.connector_id != key or result.definition.connector_id != key:
        return unavailable
    identities = (entry.capability.identity for entry in normalize_catalog(result.definition, snapshot))
    return ProviderInventory(
        result.definition.display_name,
        frozenset(
            ConnectorCapabilityRef(identity.connector_id, identity.capability_kind, identity.capability_key)
            for identity in identities
        ),
        False,
        unavailable.generation,
    )


@dataclass(frozen=True, slots=True)
class _Availability:
    published: dict[str, int]
    enabled: dict[tuple[str, str, str], str]

    def project(self, key: str, provider: ProviderInventory) -> ProviderInventory:
        active = frozenset(
            ref for ref in provider.capabilities
            if ref.connector_id == key and key in self.published
            and (key, ref.capability_kind, ref.capability_key) in self.enabled
        )
        stamps = sorted(
            self.enabled[key, ref.capability_kind, ref.capability_key]
            for ref in active if ref.capability_kind == "tool"
        )
        return ProviderInventory(
            provider.display_name, active, provider.direct_only,
            (*provider.generation, str(self.published.get(key, "")), *stamps),
        )


async def eligible_inventory(
    session: ReadSession, keys: frozenset[str],
) -> dict[str, ProviderInventory]:
    downstream = frozenset(key for key in keys if supports_connector_grant(key))
    generations = await discovery_generations(session, downstream)
    plan = ReadPlan()
    publications = plan_publication_reads(plan, tuple(keys))
    activations = plan_activation_reads(plan, tuple(keys))
    results = await plan.execute(session)
    published = {
        row.connector_id: row.revision for handle in publications
        for row in results.get(handle) if row.published
    }
    enabled = {
        (row.connector_id, row.capability_kind, row.capability_key): row.updated_at
        for handle in activations for row in results.get(handle)
        if row.status == "enabled"
        and row.connector_kind == ("downstream_mcp" if row.connector_id in downstream else "sdk")
    }
    availability = _Availability(published, enabled)
    inventory: dict[str, ProviderInventory] = {}
    for key in sorted(keys):
        try:
            provider = (
                await _downstream_inventory(session, key, generations.get(key, 0))
                if key in downstream else await _sdk_inventory(session, key)
            )
        except ValidationError:
            raise PersistenceOperationError("Invalid stored connector inventory") from None
        inventory[key] = availability.project(key, provider)
    return inventory
