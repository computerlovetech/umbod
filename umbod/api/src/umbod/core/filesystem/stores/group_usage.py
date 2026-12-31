from umbod.core.persistence import AllFields, NoFilter, Query, ReadSession, Unordered

from ..models import PrincipalType
from .group_grants import (
    has_node_acl,
    namespace_assignments,
    resolve_filesystem_grant_readers,
)
from .schema import OWNER_TABLE


class FilesystemGroupUsage:
    def __init__(self, session: ReadSession) -> None:
        self._session = session

    async def is_in_use(self, group_id: str) -> bool:
        readers = await resolve_filesystem_grant_readers(self._session, group_id)
        if readers is None:
            assignments = await namespace_assignments(self._session, group_id)
            if next(assignments, None) is not None:
                return True
        else:
            target, namespaces, nodes = readers
            if await namespaces.list_for_target(target) or await nodes.list_for_target(
                target
            ):
                return True
        if await has_node_acl(self._session, group_id):
            return True
        owners = await self._session.find_many(
            OWNER_TABLE, Query(NoFilter(), AllFields(), Unordered())
        )
        return any(
            row.payload.owner.type == PrincipalType.GROUP
            and row.payload.owner.id == group_id
            for row in owners
        )
