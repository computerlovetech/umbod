from uuid import UUID

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.persistence import Database, Equals, Query, Unordered

from .evidence import read_authored_description
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    CONNECTOR_ID,
    MANAGED_CATALOG_PROJECTION,
    MANAGED_CONNECTOR_TABLE,
)


class DatabaseManagedCapabilityDescriptionReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self, connector_id: UUID) -> CapabilityDescription:
        identifier = str(connector_id)
        try:
            async with self._database.read_session() as session:
                connector = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(Equals(CONNECTOR_ID, identifier), MANAGED_CATALOG_PROJECTION, Unordered()),
                )
                if connector is None:
                    raise ManagedConnectorNotFound()
                description = await read_authored_description(session, identifier)
                if description is None:
                    raise ManagedCatalogUnavailable()
                return description
        except (ManagedConnectorNotFound, ManagedCatalogUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None
