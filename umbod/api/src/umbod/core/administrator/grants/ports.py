from typing import Protocol

from .assignments import GrantSelection, GroupGrantSnapshot


class AdministratorGrantSnapshotReader(Protocol):
    async def read_group_grant_snapshot(
        self, group_id: str, selection: GrantSelection
    ) -> GroupGrantSnapshot: ...
