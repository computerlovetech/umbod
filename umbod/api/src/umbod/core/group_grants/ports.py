from typing import Protocol

from umbod.core.groups.models import GroupInstanceId

from .models import ActionT, GrantAddition, GroupGrant, ResourceT


class GroupGrantReader(Protocol[ResourceT, ActionT]):
    async def list_for_group(
        self, instance_id: GroupInstanceId
    ) -> tuple[GroupGrant[ResourceT, ActionT], ...]: ...


class GroupGrantStore(GroupGrantReader[ResourceT, ActionT], Protocol):
    async def add(self, grant: GroupGrant[ResourceT, ActionT]) -> GrantAddition: ...

    async def revoke(self, grant: GroupGrant[ResourceT, ActionT]) -> bool: ...

    async def revoke_resource(self, resource: ResourceT) -> int: ...
