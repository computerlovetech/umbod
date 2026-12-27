from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import (
    Database, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError,
)

from umbod.proxies import Model

from ..managed.binding_management import BindingInventory, BindingManagement, SavedBinding
from ..managed.catalog_models import ManagedConfigurationField, SavedConfiguration, StaleConfiguration
from ..managed.configuration_evidence import ConfigurationEvidence, read_configuration_evidence, selected_origin
from ..managed.configuration_schema import UnsupportedManagedConfiguration
from ..managed.target_inventory import InventoryKind, TargetDeclaration, TargetInventory
from ..managed.evidence import read_authored_description
from ..managed.pinned_source import (
    EffectiveSdkPin, PinnedSdkSourceUnavailable, find_verified_pin, read_managed_connector, require_pinned_read,
)
from ..managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .factory import SETUP_INSPECTIONS


@dataclass(frozen=True, slots=True)
class SetupSelection[D: TargetDeclaration]:
    declarations: tuple[D, ...]
    bound_target_ids: frozenset[str]

    @property
    def target_ids(self) -> tuple[str, ...]:
        return tuple(target.target_id for target in self.declarations)

    @property
    def replaceable_target_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.bound_target_ids))

    @property
    def missing_target_ids(self) -> tuple[str, ...]:
        return tuple(name for name in self.target_ids if name not in self.bound_target_ids)

    @property
    def eligible_target_ids(self) -> tuple[str, ...]:
        return self.missing_target_ids


@dataclass(frozen=True, slots=True)
class SdkSetupSnapshot:
    active_revision_id: UUID
    published: bool
    configuration_saved: bool
    fields: tuple[ManagedConfigurationField, ...]
    targets: TargetInventory
    bound: frozenset[TargetRef]

    def for_kind[D: TargetDeclaration](self, key: InventoryKind[D]) -> SetupSelection[D]:
        declarations = self.targets.for_kind(key).declarations
        return SetupSelection(declarations, frozenset(ref.target_id for ref in self.bound if ref.kind == key.kind))


@dataclass(frozen=True, slots=True)
class SdkConfigurationSnapshot[M: Model]:
    bindings: BindingInventory[M]
    setup: SdkSetupSnapshot


async def _inspection_state(database: Database, connector_id: UUID) -> str | EffectiveSdkPin:
    async with database.read_session() as session:
        try:
            return (await read_configuration_evidence(session, connector_id)).current.revision
        except ManagedCatalogUnavailable:
            if await read_authored_description(session, str(connector_id)) is not None:
                raise
            await selected_origin(session, connector_id)
            managed = await read_managed_connector(session, connector_id)
            return require_pinned_read(await find_verified_pin(session, managed))


@asynccontextmanager
async def stable_configuration(database: Database, connector_id: UUID) -> AsyncIterator[str | EffectiveSdkPin]:
    before = await _inspection_state(database, connector_id)
    yield before
    if before != await _inspection_state(database, connector_id):
        raise ManagedCatalogUnavailable()


async def inspect_configuration[M: Model](
    database: Database, connector_id: UUID, management: BindingManagement[M],
) -> SdkConfigurationSnapshot[M]:
    async with database.read_session() as session:
        evidence = await read_configuration_evidence(session, connector_id)
        bindings = await management.inspect_in_session(session, connector_id, evidence.scope)
        bound = frozenset(ref for ref, binding in bindings.bindings.items() if isinstance(binding, SavedBinding))
        return SdkConfigurationSnapshot(bindings, _snapshot(evidence, bound))


def _snapshot(evidence: ConfigurationEvidence, bound: frozenset[TargetRef]) -> SdkSetupSnapshot:
    pinned = evidence.scope
    return SdkSetupSnapshot(
        active_revision_id=pinned.pin.revision.revision_id,
        published=evidence.published,
        configuration_saved=isinstance(evidence.current.configuration, SavedConfiguration),
        fields=evidence.current.fields,
        targets=pinned.targets,
        bound=bound.intersection(pinned.targets.references),
    )


async def inspect_sdk_setup(database: Database, connector_id: UUID) -> SdkSetupSnapshot | SetupFailure:
    try:
        async with database.read_session() as session:
            evidence = await read_configuration_evidence(session, connector_id)
            revision_id = evidence.scope.pin.revision.revision_id
            bound = {
                TargetRef(kind, name) for kind, read_ids in SETUP_INSPECTIONS.items()
                for name in await read_ids(session, connector_id, revision_id)
            }
            return _snapshot(evidence, frozenset(bound))
    except ManagedConnectorNotFound:
        return SetupFailure("not_found")
    except (
        PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
        PinnedSdkSourceUnavailable, UnsupportedManagedConfiguration, ManagedCatalogUnavailable, StaleConfiguration,
    ):
        return SetupFailure("unavailable")
