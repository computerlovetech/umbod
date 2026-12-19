from dataclasses import dataclass
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import (
    Database, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError,
)

from ..managed.catalog_models import ManagedConfigurationField
from ..managed.configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from ..managed.target_inventory import InventoryKind, TargetDeclaration, TargetInventory
from ..managed.pinned_source import (
    PinnedPortableSourceUnavailable, find_pinned_targets, read_managed_connector, require_pinned_read,
)
from ..managed.ports import ManagedConnectorNotFound
from ..managed.readiness_store import configuration_exists
from .factory import SETUP_INSPECTIONS
from .service import is_published


@dataclass(frozen=True, slots=True)
class SetupSelection[D: TargetDeclaration]:
    declarations: tuple[D, ...]
    bound_target_ids: frozenset[str]
    published: bool

    @property
    def target_ids(self) -> tuple[str, ...]:
        return tuple(target.target_id for target in self.declarations)

    @property
    def replaceable_target_ids(self) -> tuple[str, ...]:
        return () if self.published else tuple(sorted(self.bound_target_ids))

    @property
    def missing_target_ids(self) -> tuple[str, ...]:
        return tuple(name for name in self.target_ids if name not in self.bound_target_ids)

    @property
    def eligible_target_ids(self) -> tuple[str, ...]:
        return () if self.published else self.missing_target_ids


@dataclass(frozen=True, slots=True)
class PortableSetupSnapshot:
    active_revision_id: UUID
    published: bool
    configuration_saved: bool
    fields: tuple[ManagedConfigurationField, ...]
    targets: TargetInventory
    bound: frozenset[TargetRef]

    def for_kind[D: TargetDeclaration](self, key: InventoryKind[D]) -> SetupSelection[D]:
        declarations = self.targets.for_kind(key).declarations
        return SetupSelection(declarations, frozenset(ref.target_id for ref in self.bound if ref.kind == key.kind), self.published)


async def inspect_portable_setup(database: Database, connector_id: UUID) -> PortableSetupSnapshot | SetupFailure:
    try:
        async with database.read_session() as session:
            pinned = require_pinned_read(await find_pinned_targets(session, connector_id))
            connector = await read_managed_connector(session, connector_id)
            revision_id = pinned.pin.revision.revision_id
            bound = {
                TargetRef(kind, name) for kind, read_ids in SETUP_INSPECTIONS.items()
                for name in await read_ids(session, connector_id, revision_id)
            }
            return PortableSetupSnapshot(
                active_revision_id=revision_id,
                published=await is_published(session, connector_id),
                configuration_saved=await configuration_exists(session, connector_id),
                fields=pinned_configuration_fields(connector.configuration_schema_json),
                targets=pinned.targets,
                bound=frozenset(bound.intersection(pinned.targets.references)),
            )
    except ManagedConnectorNotFound:
        return SetupFailure("not_found")
    except (
        PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
        PinnedPortableSourceUnavailable, UnsupportedManagedConfiguration,
    ):
        return SetupFailure("unavailable")
