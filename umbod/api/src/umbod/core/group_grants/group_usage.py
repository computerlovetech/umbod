from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import Equals, Query, ReadSession, Unordered

from .schema import (
    GRANT_GROUP_INSTANCE_ID,
    GRANT_GROUP_INSTANCE_PROJECTION,
    GROUP_GRANT_TABLE,
)


class ExplicitGrantGroupUsage:
    def __init__(self, session: ReadSession) -> None:
        self._session = session

    async def is_in_use(self, group_id: str) -> bool:
        group = await read_group_instance(self._session, group_id)
        if group is None:
            return False
        return (
            await self._session.find_one(
                GROUP_GRANT_TABLE,
                Query(
                    Equals(GRANT_GROUP_INSTANCE_ID, group.instance_id),
                    GRANT_GROUP_INSTANCE_PROJECTION,
                    Unordered(),
                    limit=1,
                ),
            )
            is not None
        )
