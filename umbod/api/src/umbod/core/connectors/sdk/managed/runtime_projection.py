from dataclasses import dataclass, field, replace
from enum import Enum, auto
from uuid import UUID

from umbod.core.activation.stores.reads import plan_activation_reads
from umbod.core.capabilities import CapabilityKind
from umbod.core.capabilities.descriptions import (
    CapabilityDescription,
    ConnectorCapabilityDescriptionKey,
    OverriddenCapabilityDescription,
)
from umbod.core.capabilities.descriptions.stores.schema import CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import (
    AllFields, AllOf, Database, Equals, OneOf, Query, ReadPlan, ReadSession, Unordered,
)
from umbod.core.publishing.stores.reads import plan_publication_reads

from .capabilities import ManagedCapability
from .catalog_models import ManagedInventoryAvailable
from .evidence import runtime_capabilities
from .pinned_source import EffectiveSdkPin, find_pinned_manifest
from .readiness_ports import BatchTargetReadiness, SavedConfigurationGeneration
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_KEY_PROJECTION,
    MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID,
    READINESS_READY,
)


@dataclass(frozen=True, slots=True)
class SdkCapabilityDescriptor:
    connector_id: UUID
    declared_connector_id: str
    connector_name: str
    capability: ManagedCapability
    connector_capability_description: CapabilityDescription
    direct_only: bool
    revision_id: UUID

    @property
    def permission_ref(self) -> ConnectorCapabilityRef:
        return ConnectorCapabilityRef(
            sdk_permission_id(self.connector_id), self.capability.kind, self.capability.key,
        )


@dataclass(frozen=True, slots=True)
class SdkAdmission:
    pin: EffectiveSdkPin = field(repr=False)
    configuration: SavedConfigurationGeneration
    descriptor: SdkCapabilityDescriptor
    inventory: ManagedInventoryAvailable
    activation_stamp: str
    publication_revision: int


class SdkIneligible(Enum):
    UNAVAILABLE = auto()


@dataclass(frozen=True, slots=True)
class _Candidate:
    descriptor: SdkCapabilityDescriptor
    pin: EffectiveSdkPin
    inventory: ManagedInventoryAvailable
    activation_stamp: str
    publication_revision: int


class DatabaseSdkProjection:
    def __init__(self, database: Database, targets: BatchTargetReadiness) -> None:
        self._database = database
        self._targets = targets
        self._overrides = ConnectorCapabilityDescriptionOverrideStoreService(
            database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
        )

    async def read_capabilities(self) -> tuple[SdkCapabilityDescriptor, ...]:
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
            candidates = await _read_candidates(session, identifiers)
            targets_ready = await self._targets.ready_connectors(session, {
                str(entry.descriptor.connector_id): str(entry.descriptor.revision_id) for entry in candidates
            })
            capabilities = tuple(
                entry.descriptor for entry in candidates if str(entry.descriptor.connector_id) in targets_ready
            )
            overrides = await self._read_overrides(session, capabilities)
            return tuple(
                replace(entry, connector_capability_description=overrides[entry.connector_id])
                if entry.connector_id in overrides else entry
                for entry in capabilities
            )

    async def _read_overrides(
        self,
        session: ReadSession,
        capabilities: tuple[SdkCapabilityDescriptor, ...],
    ) -> dict[UUID, CapabilityDescription]:
        scoped = {sdk_permission_id(entry.connector_id): entry.connector_id for entry in capabilities}
        effective: dict[UUID, CapabilityDescription] = {}
        for batch in _batches(tuple(sorted(scoped))):
            overrides = await self._overrides.get_many_in_session(
                session,
                tuple(ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=scoped_id) for scoped_id in batch),
            )
            effective.update(
                (scoped[state.key.connector_id], state.description)
                for state in overrides
                if isinstance(state, OverriddenCapabilityDescription)
            )
        return effective


async def _read_candidates(
    session: ReadSession, identifiers: tuple[str, ...]
) -> tuple[_Candidate, ...]:
    permission_ids = tuple(sdk_permission_id(UUID(identifier)) for identifier in identifiers)
    plan = ReadPlan()
    publications = plan_publication_reads(plan, permission_ids)
    activations = plan_activation_reads(plan, permission_ids)
    connectors = tuple(
        plan.find_many(
            MANAGED_CONNECTOR_TABLE,
            Query(OneOf(CONNECTOR_ID, batch), AllFields(), Unordered()),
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
    published = {
        row.connector_id: row.revision
        for handle in publications
        for row in results.get(handle)
        if row.published
    }
    enabled: dict[str, dict[tuple[str, str], str]] = {}
    for handle in activations:
        for row in results.get(handle):
            if row.connector_kind == "sdk" and row.status == "enabled" and row.connector_id in published:
                enabled.setdefault(row.connector_id, {})[(row.capability_kind, row.capability_key)] = row.updated_at

    candidates: list[_Candidate] = []
    for managed in (row for handle in connectors for row in results.get(handle)):
        connector_id = UUID(managed.connector_id)
        permission_id = sdk_permission_id(connector_id)
        keys = enabled.get(permission_id)
        if not keys or managed.connector_id not in configured:
            continue
        manifest = await find_pinned_manifest(session, managed)
        if not isinstance(manifest, tuple):
            continue
        bundle, description = manifest
        for capability in runtime_capabilities(bundle.inventory):
            if (capability.kind, capability.key) not in keys:
                continue
            descriptor = SdkCapabilityDescriptor(
                connector_id, managed.declared_connector_id, managed.display_name, capability, description,
                bundle.inventory.capabilities.direct_only, bundle.pin.revision.revision_id,
            )
            candidates.append(_Candidate(
                descriptor, bundle.pin, bundle.inventory, keys[(capability.kind, capability.key)], published[permission_id],
            ))
    return tuple(candidates)


async def read_sdk_admission(
    session: ReadSession,
    connector_id: UUID,
    kind: CapabilityKind,
    key: str,
) -> SdkAdmission | SdkIneligible:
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
        return SdkIneligible.UNAVAILABLE
    candidates = await _read_candidates(session, (identifier,))
    matches = [
        candidate for candidate in candidates
        if (candidate.descriptor.capability.kind, candidate.descriptor.capability.key) == (kind, key)
    ]
    if len(matches) != 1:
        return SdkIneligible.UNAVAILABLE
    candidate, = matches
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE,
        Query(Equals(CONFIGURATION_CONNECTOR_ID, identifier), AllFields(), Unordered()),
    )
    if configuration is None:
        return SdkIneligible.UNAVAILABLE
    return SdkAdmission(
        candidate.pin,
        SavedConfigurationGeneration(UUID(ready.generation), dict(configuration.configuration.root)),
        candidate.descriptor,
        candidate.inventory,
        candidate.activation_stamp,
        candidate.publication_revision,
    )


def _batches[T](items: tuple[T, ...]) -> tuple[tuple[T, ...], ...]:
    return tuple(
        items[start : start + 200] for start in range(0, len(items), 200)
    )
