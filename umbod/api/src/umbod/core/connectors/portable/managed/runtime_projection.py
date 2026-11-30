from dataclasses import dataclass, field, replace
from enum import Enum, auto
from uuid import UUID

from umbod.core.activation.stores.reads import (
    EnabledToolReadScope,
    plan_enabled_tool_reads,
)
from umbod.core.capabilities.descriptions import (
    CapabilityDescription,
    ConnectorCapabilityDescriptionKey,
    OverriddenCapabilityDescription,
)
from umbod.core.capabilities.descriptions.stores.schema import CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    Equals,
    OneOf,
    Query,
    ReadPlan,
    ReadSession,
    Unordered,
)
from umbod.core.publishing.stores.reads import plan_publication_reads

from ..draft_validation.models import LEGACY_PORTABLE_CAPABILITY_DESCRIPTION, PortableToolDescription
from .pinned_source import EffectivePortablePin, PinnedPortableSourceUnavailable, read_effective_pin
from .readiness_ports import SavedConfigurationGeneration
from .schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    CONFIGURATION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CATALOG_PROJECTION,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_KEY_PROJECTION,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    READINESS_CONNECTOR_ID,
    READINESS_READY,
    ManagedToolDescriptions,
)
from .tool_names import portable_tool_is_addressable


@dataclass(frozen=True, slots=True)
class PortableToolDescriptor:
    connector_id: UUID
    connector_name: str
    tool: PortableToolDescription
    connector_capability_description: CapabilityDescription = LEGACY_PORTABLE_CAPABILITY_DESCRIPTION


@dataclass(frozen=True, slots=True)
class PortableToolAdmission:
    pin: EffectivePortablePin = field(repr=False)
    configuration: SavedConfigurationGeneration
    descriptor: PortableToolDescription


class PortableToolIneligible(Enum):
    UNAVAILABLE = auto()


class DatabasePortableToolProjection:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._overrides = ConnectorCapabilityDescriptionOverrideStoreService(
            database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
        )

    async def read_tools(self) -> tuple[PortableToolDescriptor, ...]:
        async with self._database.read_session() as session:
            ready = await session.find_many(
                MANAGED_READINESS_TABLE,
                Query(
                    Equals(READINESS_READY, True),
                    MANAGED_READINESS_KEY_PROJECTION,
                    Unordered(),
                ),
            )
            identifiers = tuple(sorted(row.connector_id for row in ready))
            tools = await _read_tools(session, identifiers)
            descriptions = await self._read_descriptions(session, tools)
            return tuple(
                replace(tool, connector_capability_description=descriptions[tool.connector_id])
                for tool in tools
            )

    async def _read_descriptions(
        self,
        session: ReadSession,
        tools: tuple[PortableToolDescriptor, ...],
    ) -> dict[UUID, CapabilityDescription]:
        connector_ids = {str(tool.connector_id): tool.connector_id for tool in tools}
        effective = dict.fromkeys(connector_ids.values(), LEGACY_PORTABLE_CAPABILITY_DESCRIPTION)
        for batch in _batches(tuple(sorted(connector_ids))):
            authored = await session.find_many(
                MANAGED_CAPABILITY_DESCRIPTION_TABLE,
                Query(OneOf(CAPABILITY_DESCRIPTION_CONNECTOR_ID, batch), AllFields(), Unordered()),
            )
            effective.update((connector_ids[row.connector_id], row.description) for row in authored)
            scoped_ids = {portable_permission_id(connector_ids[key]): connector_ids[key] for key in batch}
            overrides = await self._overrides.get_many_in_session(
                session,
                tuple(
                    ConnectorCapabilityDescriptionKey(kind="portable", connector_id=scoped_id)
                    for scoped_id in scoped_ids
                ),
            )
            effective.update(
                (scoped_ids[state.key.connector_id], state.description)
                for state in overrides
                if isinstance(state, OverriddenCapabilityDescription)
            )
        return effective


async def _read_tools(
    session: ReadSession, identifiers: tuple[str, ...]
) -> tuple[PortableToolDescriptor, ...]:
    permission_ids = tuple(
        portable_permission_id(UUID(identifier)) for identifier in identifiers
    )
    plan = ReadPlan()
    publications = plan_publication_reads(plan, permission_ids)
    activations = plan_enabled_tool_reads(
        plan,
        (
            EnabledToolReadScope(
                connector_kind="portable", connector_ids=permission_ids
            ),
        ),
    )
    connectors = tuple(
        plan.find_many(
            MANAGED_CONNECTOR_TABLE,
            Query(OneOf(CONNECTOR_ID, batch), MANAGED_CATALOG_PROJECTION, Unordered()),
        )
        for batch in _batches(identifiers)
    )
    catalogs = tuple(
        plan.find_many(
            MANAGED_TOOL_CATALOG_TABLE,
            Query(
                OneOf(MANAGED_TOOL_CATALOG_CONNECTOR_ID, batch),
                AllFields(),
                Unordered(),
            ),
        )
        for batch in _batches(identifiers)
    )
    configurations = tuple(
        plan.find_many(
            MANAGED_CONFIGURATION_TABLE,
            Query(
                OneOf(CONFIGURATION_CONNECTOR_ID, batch),
                MANAGED_CONFIGURATION_KEY_PROJECTION,
                Unordered(),
            ),
        )
        for batch in _batches(identifiers)
    )
    results = await plan.execute(session)
    configured = {
        row.connector_id for handle in configurations for row in results.get(handle)
    }
    managed_names = {
        row.connector_id: row.display_name for handle in connectors for row in results.get(handle)
    }
    published = {
        row.connector_id
        for handle in publications
        for row in results.get(handle)
        if row.published
    }
    enabled = {
        (row.connector_id, row.capability_key)
        for handle in activations
        for row in results.get(handle)
    }
    return tuple(
        PortableToolDescriptor(UUID(row.connector_id), managed_names[row.connector_id], tool)
        for handle in catalogs
        for row in results.get(handle)
        if row.connector_id in managed_names
        and row.connector_id in configured
        and isinstance(row.tool_keys.root, ManagedToolDescriptions)
        and all(
            portable_tool_is_addressable(tool.operation_name)
            for tool in row.tool_keys.root.tools
        )
        for identity in (portable_permission_id(UUID(row.connector_id)),)
        if identity in published
        for tool in row.tool_keys.root.tools
        if (identity, tool.operation_name) in enabled
    )


async def read_portable_admission(
    session: ReadSession,
    connector_id: UUID,
    operation_name: str,
) -> PortableToolAdmission | PortableToolIneligible:
    identifier = str(connector_id)
    ready = await session.find_one(
        MANAGED_READINESS_TABLE,
        Query(
            AllOf(
                (
                    Equals(READINESS_CONNECTOR_ID, identifier),
                    Equals(READINESS_READY, True),
                )
            ),
            AllFields(),
            Unordered(),
        ),
    )
    if ready is None:
        return PortableToolIneligible.UNAVAILABLE
    descriptors = await _read_tools(session, (identifier,))
    tool = next(
        (
            entry.tool
            for entry in descriptors
            if entry.tool.operation_name == operation_name
        ),
        None,
    )
    if tool is None:
        return PortableToolIneligible.UNAVAILABLE
    connector = await session.find_one(
        MANAGED_CONNECTOR_TABLE,
        Query(Equals(CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE,
        Query(Equals(CONFIGURATION_CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    if connector is None or configuration is None:
        return PortableToolIneligible.UNAVAILABLE
    try:
        pin, _ = await read_effective_pin(session, connector)
    except PinnedPortableSourceUnavailable:
        return PortableToolIneligible.UNAVAILABLE
    return PortableToolAdmission(
        pin,
        SavedConfigurationGeneration(
            UUID(ready.generation), dict(configuration.configuration.root)
        ),
        tool,
    )


def _batches(identifiers: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    return tuple(
        identifiers[start : start + 200] for start in range(0, len(identifiers), 200)
    )
