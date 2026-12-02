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
    AnyOf,
    Database,
    Equals,
    OneOf,
    Query,
    ReadPlan,
    ReadSession,
    Unordered,
)
from umbod.core.publishing.stores.reads import plan_publication_reads

from ..draft_validation.models import PortableToolDescription
from ..drafts import DraftReceipt
from ..drafts.queries import revision_filter, shared_draft_ids
from ..drafts.schema import REVISION_KEYED_DIGEST, REVISION_TABLE
from .evidence import interpret_authored_description, interpret_tool_inventory, runtime_inventory_tools
from .http_authentication_store import DatabasePortableHttpAuthenticationStore
from .pinned_source import EffectivePortablePin, PinnedPortableSourceUnavailable, effective_pin, read_pinned_revision
from .readiness_ports import SavedConfigurationGeneration
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    CONFIGURATION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_PIN_PROJECTION,
    MANAGED_READINESS_KEY_PROJECTION,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    READINESS_CONNECTOR_ID,
    READINESS_READY,
    ManagedActiveRevision,
    ManagedPinRow,
)


@dataclass(frozen=True, slots=True)
class PortableToolDescriptor:
    connector_id: UUID
    connector_name: str
    tool: PortableToolDescription
    connector_capability_description: CapabilityDescription


@dataclass(frozen=True, slots=True)
class PortableToolAdmission:
    pin: EffectivePortablePin = field(repr=False)
    configuration: SavedConfigurationGeneration
    descriptor: PortableToolDescription


class PortableToolIneligible(Enum):
    UNAVAILABLE = auto()


class DatabasePortableToolProjection:
    def __init__(self, database: Database, http_authentication: DatabasePortableHttpAuthenticationStore) -> None:
        self._database = database
        self._http_authentication = http_authentication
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
            candidates = await _read_candidate_tools(session, identifiers)
            digests = await _read_revision_digests(session, {pin.revision for _, pin in candidates})
            authenticated = await self._http_authentication.configured_connectors(
                session, {str(tool.connector_id): str(pin.revision.revision_id) for tool, pin in candidates},
            )
            tools = tuple(
                tool for tool, pin in candidates if pin.revision in digests and str(tool.connector_id) in authenticated
            )
            overrides = await self._read_overrides(session, tools)
            return tuple(
                replace(tool, connector_capability_description=overrides[tool.connector_id])
                if tool.connector_id in overrides else tool
                for tool in tools
            )

    async def _read_overrides(
        self,
        session: ReadSession,
        tools: tuple[PortableToolDescriptor, ...],
    ) -> dict[UUID, CapabilityDescription]:
        scoped = {portable_permission_id(tool.connector_id): tool.connector_id for tool in tools}
        effective: dict[UUID, CapabilityDescription] = {}
        for batch in _batches(tuple(sorted(scoped))):
            overrides = await self._overrides.get_many_in_session(
                session,
                tuple(ConnectorCapabilityDescriptionKey(kind="portable", connector_id=scoped_id) for scoped_id in batch),
            )
            effective.update(
                (scoped[state.key.connector_id], state.description)
                for state in overrides
                if isinstance(state, OverriddenCapabilityDescription)
            )
        return effective


async def _read_candidate_tools(
    session: ReadSession, identifiers: tuple[str, ...]
) -> tuple[tuple[PortableToolDescriptor, EffectivePortablePin], ...]:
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
            Query(OneOf(CONNECTOR_ID, batch), MANAGED_PIN_PROJECTION, Unordered()),
        )
        for batch in _batches(identifiers)
    )
    active_revisions = tuple(
        plan.find_many(
            MANAGED_ACTIVE_REVISION_TABLE,
            Query(OneOf(ACTIVE_REVISION_CONNECTOR_ID, batch), AllFields(), Unordered()),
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
    descriptions = tuple(
        plan.find_many(
            MANAGED_CAPABILITY_DESCRIPTION_TABLE,
            Query(OneOf(CAPABILITY_DESCRIPTION_CONNECTOR_ID, batch), AllFields(), Unordered()),
        )
        for batch in _batches(identifiers)
    )
    results = await plan.execute(session)
    authored = {
        row.connector_id: description
        for handle in descriptions
        for row in results.get(handle)
        if (description := interpret_authored_description(row.description)) is not None
    }
    configured = {
        row.connector_id for handle in configurations for row in results.get(handle)
    }
    managed = tuple(row for handle in connectors for row in results.get(handle))
    shared = await shared_draft_ids(session, tuple(sorted({row.draft_id for row in managed})))
    managed_by_id = {row.connector_id: row for row in managed if row.draft_id in shared}
    active_by_id: dict[str, ManagedPinRow | ManagedActiveRevision] = {
        row.connector_id: row for handle in active_revisions for row in results.get(handle)
    }
    pins = {
        identifier: effective_pin(row.draft_id, active_by_id.get(identifier, row))
        for identifier, row in managed_by_id.items()
        if identifier in configured and identifier in authored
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
        (
            PortableToolDescriptor(UUID(identifier), managed_by_id[identifier].display_name, tool, authored[identifier]),
            pins[identifier],
        )
        for handle in catalogs
        for row in results.get(handle)
        for identifier in (row.connector_id,)
        if identifier in pins
        for identity in (portable_permission_id(UUID(identifier)),)
        if identity in published
        for tool in runtime_inventory_tools(interpret_tool_inventory(row.tool_keys))
        if (identity, tool.operation_name) in enabled
    )


async def _read_revision_digests(session: ReadSession, revisions: set[DraftReceipt]) -> set[DraftReceipt]:
    keys = tuple(sorted({(str(revision.draft_id), str(revision.revision_id)) for revision in revisions}))
    digests: set[DraftReceipt] = set()
    for batch in _batches(keys):
        rows = await session.find_many(
            REVISION_TABLE,
            Query(AnyOf(tuple(revision_filter(*key) for key in batch)), REVISION_KEYED_DIGEST, Unordered()),
        )
        digests.update(DraftReceipt(UUID(row.draft_id), UUID(row.revision_id), row.source_sha256) for row in rows)
    return digests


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
    candidates = await _read_candidate_tools(session, (identifier,))
    match = next(((entry.tool, pin) for entry, pin in candidates if entry.tool.operation_name == operation_name), None)
    if match is None:
        return PortableToolIneligible.UNAVAILABLE
    tool, pin = match
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE,
        Query(Equals(CONFIGURATION_CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    if configuration is None:
        return PortableToolIneligible.UNAVAILABLE
    try:
        await read_pinned_revision(session, pin.revision)
    except PinnedPortableSourceUnavailable:
        return PortableToolIneligible.UNAVAILABLE
    return PortableToolAdmission(
        pin,
        SavedConfigurationGeneration(
            UUID(ready.generation), dict(configuration.configuration.root)
        ),
        tool,
    )


def _batches[T](items: tuple[T, ...]) -> tuple[tuple[T, ...], ...]:
    return tuple(
        items[start : start + 200] for start in range(0, len(items), 200)
    )
