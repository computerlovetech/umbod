from enum import Enum, auto
from uuid import UUID

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.persistence import (
    Database,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    Unordered,
)

from ..installed.queries import managed_draft_ids
from .evidence import read_authored_description
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    CONNECTOR_ID,
    MANAGED_CATALOG_DRAFT_PROJECTION,
    MANAGED_CONNECTOR_TABLE,
)


class _DescriptionReadFailure(Enum):
    CONNECTOR_NOT_FOUND = auto()
    DESCRIPTION_UNAVAILABLE = auto()


class DatabaseManagedCapabilityDescriptionReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self, connector_id: UUID) -> CapabilityDescription:
        result = await self._read(connector_id)
        if result is _DescriptionReadFailure.CONNECTOR_NOT_FOUND:
            raise ManagedConnectorNotFound()
        if result is _DescriptionReadFailure.DESCRIPTION_UNAVAILABLE:
            raise ManagedCatalogUnavailable()
        return result

    async def _read(self, connector_id: UUID) -> CapabilityDescription | _DescriptionReadFailure:
        identifier = str(connector_id)
        try:
            async with self._database.read_session() as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(Equals(CONNECTOR_ID, identifier), MANAGED_CATALOG_DRAFT_PROJECTION, Unordered()),
                )
                if connector is None or not await managed_draft_ids(session, (connector.draft_id,)):
                    return _DescriptionReadFailure.CONNECTOR_NOT_FOUND
                description = await read_authored_description(session, identifier)
                return _DescriptionReadFailure.DESCRIPTION_UNAVAILABLE if description is None else description
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None
