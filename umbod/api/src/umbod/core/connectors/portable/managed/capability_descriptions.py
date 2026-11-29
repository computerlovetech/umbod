from uuid import UUID

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.persistence import AllFields, Database, Equals, Query, Unordered

from ..draft_validation.models import LEGACY_PORTABLE_CAPABILITY_DESCRIPTION
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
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
                description = await session.find_one(
                    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
                    Query(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, identifier), AllFields(), Unordered()),
                )
                return (
                    LEGACY_PORTABLE_CAPABILITY_DESCRIPTION
                    if description is None
                    else description.description
                )
        except ManagedConnectorNotFound:
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None
