from dataclasses import dataclass
from typing import Literal

from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.stores.schema import CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores.definitions import read_definition_in_session
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionFound, ConnectorDefinitionMissing
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_TABLE
from umbod.core.permissions.stores.connector_grants import connector_grant_groups
from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, Query, TransactionMode, Unordered

from .aggregate_unit_of_work import delete_downstream_in_session
from .unit_of_work import DeleteDownstreamConnectorAggregate, no_downstream_connector_mutation_fault


@dataclass(frozen=True)
class DownstreamConnectorDeleteBlocked:
    connector_id: str
    affected_group_ids: tuple[str, ...]


@dataclass(frozen=True)
class DownstreamConnectorDeleter:
    database: Database

    async def delete(self, connector_id: str) -> ConnectorDefinition | DownstreamConnectorDeleteBlocked:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            result = await self.delete_in_session(session, connector_id, capabilities="tools")
        if isinstance(result, ConnectorDefinitionMissing):
            raise DownstreamConnectorNotFoundError(connector_id)
        return result

    async def compensate_creation(
        self, created: ConnectorDefinition,
    ) -> DownstreamConnectorDeleteBlocked | Literal["removed", "changed"]:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            current = await read_definition_in_session(session, CONNECTOR_DEFINITION_TABLE, created.connector_id)
            if not isinstance(current, ConnectorDefinitionFound) or current.definition != created:
                return "changed"
            override = await session.find_one(
                CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
                Query(Equals(CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID, created.connector_id), AllFields(), Unordered()),
            )
            if override is not None:
                return "changed"
            result = await self.delete_in_session(session, created.connector_id, capabilities="tools")
            return result if isinstance(result, DownstreamConnectorDeleteBlocked) else "removed"

    @staticmethod
    async def delete_in_session(
        session: DatabaseSession, connector_id: str, *, capabilities: Literal["tools", "all"],
    ) -> ConnectorDefinition | DownstreamConnectorDeleteBlocked | ConnectorDefinitionMissing:
        current = await read_definition_in_session(session, CONNECTOR_DEFINITION_TABLE, connector_id)
        if isinstance(current, ConnectorDefinitionFound):
            groups = await connector_grant_groups(session, connector_id, capabilities=capabilities)
            if groups:
                return DownstreamConnectorDeleteBlocked(connector_id, groups)
            await delete_downstream_in_session(
                session, DeleteDownstreamConnectorAggregate(connector_id=connector_id), no_downstream_connector_mutation_fault,
            )
        await ConnectorCapabilityDescriptionOverrideStoreService.delete_in_session(
            session, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
            ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=connector_id),
        )
        return current.definition if isinstance(current, ConnectorDefinitionFound) else current
