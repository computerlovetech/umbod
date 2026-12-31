from dataclasses import dataclass
from typing import Literal

from umbod.core.persistence import AllOf, Equals, Not, Query, ReadSession, Unordered

from .schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_TARGET_KIND,
    CAPABILITY_RECIPIENT_PROJECTION,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID_PROJECTION,
    CONNECTOR_PERMISSION_TABLE,
)


@dataclass(frozen=True, slots=True)
class ConnectorGrantUsage:
    affected_group_ids: tuple[str, ...]


async def connector_grant_usage(
    session: ReadSession, permission_id: str, *, group_capabilities: Literal["tools", "all"],
) -> ConnectorGrantUsage | None:
    connectors = await session.find_many(
        CONNECTOR_PERMISSION_TABLE,
        Query(Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, permission_id), CONNECTOR_PERMISSION_GROUP_ID_PROJECTION, Unordered()),
    )
    connector = Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, permission_id)
    group = Equals(CAPABILITY_PERMISSION_TARGET_KIND, "group")
    target = AllOf((group, connector))
    grants = await session.find_many(
        CAPABILITY_PERMISSION_TABLE,
        Query(
            target if group_capabilities == "all" else AllOf((target, Equals(CAPABILITY_PERMISSION_KIND, "tool"))),
            CAPABILITY_RECIPIENT_PROJECTION,
            Unordered(),
        ),
    )
    groups = {row.group_id for row in connectors} | {row.target_id for row in grants}
    if not groups and await session.find_one(
        CAPABILITY_PERMISSION_TABLE,
        Query(AllOf((connector, Not(group))), CAPABILITY_RECIPIENT_PROJECTION, Unordered()),
    ) is None:
        return None
    return ConnectorGrantUsage(tuple(sorted(groups)))


async def has_connector_grants(session: ReadSession, permission_id: str) -> bool:
    return await connector_grant_usage(session, permission_id, group_capabilities="all") is not None
