from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    DeleteDownstreamConnectorAggregate,
    DownstreamConnectorUnitOfWork,
)
from umbod.core.permissions.ports import GroupPermissionReader


@dataclass(frozen=True)
class DownstreamConnectorDeleteBlocked:
    connector_id: str
    affected_group_ids: tuple[str, ...]


class DownstreamConnectorDeleter:
    def __init__(
        self,
        permissions: GroupPermissionReader,
        unit_of_work: DownstreamConnectorUnitOfWork,
        queries: DownstreamConnectorQueries,
    ) -> None:
        self._permissions = permissions
        self._unit_of_work = unit_of_work
        self._queries = queries

    async def delete(self, connector_id: str) -> ConnectorDefinition | DownstreamConnectorDeleteBlocked:
        definition = await self._queries.get(connector_id)
        affected_groups = tuple(
            sorted(
                permission_set.group_id
                for permission_set in await self._permissions.list_all_group_permissions()
                if connector_id in permission_set.connector_ids
                or any(tool.connector_id == connector_id for tool in permission_set.tools)
            )
        )
        if affected_groups:
            return DownstreamConnectorDeleteBlocked(connector_id, affected_groups)
        await self._unit_of_work.delete(
            DeleteDownstreamConnectorAggregate(connector_id=connector_id)
        )
        return definition
