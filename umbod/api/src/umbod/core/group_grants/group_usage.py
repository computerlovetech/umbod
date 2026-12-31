from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import Query, ReadSession, Unordered

from .models import GroupGrantTarget
from .schema import GRANT_TABLE, GRANT_TARGET_PROJECTION, matches_target


class ExplicitGrantGroupUsage:
    def __init__(self, session: ReadSession) -> None:
        self._session = session

    async def is_in_use(self, group_id: str) -> bool:
        group = await read_group_instance(self._session, group_id)
        if group is None:
            return False
        target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
        return (
            await self._session.find_one(
                GRANT_TABLE,
                Query(
                    matches_target(target),
                    GRANT_TARGET_PROJECTION,
                    Unordered(),
                    limit=1,
                ),
            )
            is not None
        )
