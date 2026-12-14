from dataclasses import dataclass
from typing import cast
from uuid import UUID

from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import (
    AllOf, Database, Equals, Field, Fields, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, ReadSession, Unordered,
)
from umbod.proxies import Model

from ..managed.catalog_models import ManagedConfigurationField
from ..managed.configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from ..managed.models import ManagedHttpTargetDeclaration
from ..managed.pinned_source import (
    PinnedPortableSourceUnavailable, find_pinned_http_targets, read_managed_connector, require_pinned_read,
)
from ..managed.ports import ManagedConnectorNotFound
from ..managed.readiness_store import configuration_exists
from ..managed.schema import (
    HTTP_AUTHENTICATION_CONNECTOR_ID, HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID,
    MANAGED_HTTP_AUTHENTICATION_TABLE, ManagedHttpAuthenticationRow,
)
from .service import is_published


@dataclass(frozen=True, slots=True)
class PortableSetupSnapshot:
    active_revision_id: UUID
    published: bool
    configuration_saved: bool
    fields: tuple[ManagedConfigurationField, ...]
    http_targets: tuple[ManagedHttpTargetDeclaration, ...]
    bound_target_ids: frozenset[str]

    @property
    def target_ids(self) -> tuple[str, ...]:
        return tuple(target.target_id for target in self.http_targets)

    @property
    def eligible_target_ids(self) -> tuple[str, ...]:
        if self.published:
            return ()
        return tuple(sorted(set(self.target_ids) - self.bound_target_ids))


class _BoundTarget(Model):
    target_id: str


_BOUND_TARGET = Fields(
    _BoundTarget, (cast(Field[ManagedHttpAuthenticationRow, object], HTTP_AUTHENTICATION_TARGET_ID),),
)


async def _bound_target_ids(session: ReadSession, connector_id: UUID, revision_id: UUID) -> frozenset[str]:
    rows = await session.find_many(
        MANAGED_HTTP_AUTHENTICATION_TABLE,
        Query(AllOf((
            Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, str(connector_id)),
            Equals(HTTP_AUTHENTICATION_REVISION_ID, str(revision_id)),
        )), _BOUND_TARGET, Unordered()),
    )
    return frozenset(row.target_id for row in rows)


async def inspect_portable_setup(database: Database, connector_id: UUID) -> PortableSetupSnapshot | SetupFailure:
    try:
        async with database.read_session() as session:
            pinned = require_pinned_read(await find_pinned_http_targets(session, connector_id))
            connector = await read_managed_connector(session, connector_id)
            revision_id = pinned.pin.revision.revision_id
            target_ids = tuple(target.target_id for target in pinned.targets)
            bound_ids = await _bound_target_ids(session, connector_id, revision_id)
            return PortableSetupSnapshot(
                active_revision_id=revision_id,
                published=await is_published(session, connector_id),
                configuration_saved=await configuration_exists(session, connector_id),
                fields=pinned_configuration_fields(connector.configuration_schema_json),
                http_targets=pinned.targets,
                bound_target_ids=bound_ids.intersection(target_ids),
            )
    except ManagedConnectorNotFound:
        return SetupFailure("not_found")
    except (
        PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
        PinnedPortableSourceUnavailable, UnsupportedManagedConfiguration,
    ):
        return SetupFailure("unavailable")
