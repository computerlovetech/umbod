from typing import Literal

from umbod.core.persistence import AllOf, Equals, Query, ReadSession, Unordered

from .schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_GROUP_ID_PROJECTION,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID_PROJECTION,
    CONNECTOR_PERMISSION_TABLE,
)


async def connector_grant_groups(
    session: ReadSession, permission_id: str, *, capabilities: Literal["tools", "all"],
) -> tuple[str, ...]:
    connectors = await session.find_many(
        CONNECTOR_PERMISSION_TABLE,
        Query(Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, permission_id), CONNECTOR_PERMISSION_GROUP_ID_PROJECTION, Unordered()),
    )
    target = Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, permission_id)
    grants = await session.find_many(
        CAPABILITY_PERMISSION_TABLE,
        Query(
            target if capabilities == "all" else AllOf((target, Equals(CAPABILITY_PERMISSION_KIND, "tool"))),
            CAPABILITY_PERMISSION_GROUP_ID_PROJECTION,
            Unordered(),
        ),
    )
    return tuple(sorted({row.group_id for row in connectors} | {row.group_id for row in grants}))
