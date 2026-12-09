from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from asyncio import Lock
from uuid import uuid4

from umbod.core.groups.models import (
    Group,
    GroupAlreadyExists,
    GroupDeletionAllowed,
    GroupInUse,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.ports import GroupCatalogueSession, GroupUsage


class InMemoryGroupCatalogue:
    def __init__(self, usage: GroupUsage) -> None:
        self._usage = usage
        self._groups: dict[str, PreparedGroupDeletion] = {}
        self._lock = Lock()

    async def list_groups(self) -> tuple[Group, ...]:
        return tuple(self._groups[value].group for value in sorted(self._groups))

    @asynccontextmanager
    async def write(self) -> AsyncIterator[GroupCatalogueSession]:
        async with self._lock:
            previous = self._groups.copy()
            try:
                yield self
            except BaseException:
                self._groups = previous
                raise

    async def register(self, group_id: str) -> None:
        await self._insert_group(Group(group_id=group_id, label=group_id, description="", revision=1))

    async def register_metadata(self, request: RegisterGroupMetadata) -> None:
        await self.create(request)

    async def create(self, request: RegisterGroupMetadata) -> Group | GroupAlreadyExists:
        return await self._insert_group(
            Group(group_id=request.group_id, label=request.label, description=request.description, revision=1)
        )

    async def _insert_group(self, group: Group) -> Group | GroupAlreadyExists:
        if group.group_id in self._groups:
            return GroupAlreadyExists()
        self._groups[group.group_id] = PreparedGroupDeletion(group, uuid4().hex)
        return group

    async def update_metadata(
        self, group_id: str, request: UpdateGroupMetadata
    ) -> Group | GroupNotFound | GroupRevisionConflict:
        current = await self.find_deletion_target(group_id, request.expected_revision)
        if not isinstance(current, PreparedGroupDeletion):
            return current
        updated = Group(group_id=group_id, label=request.label, description=request.description, revision=current.group.revision + 1)
        self._groups[group_id] = PreparedGroupDeletion(updated, current.instance_id)
        return updated

    async def find_deletion_target(
        self, group_id: str, expected_revision: GroupRevision,
    ) -> PreparedGroupDeletion | GroupNotFound | GroupRevisionConflict:
        if group_id not in self._groups:
            return GroupNotFound()
        current = self._groups[group_id]
        if current.group.revision != expected_revision:
            return GroupRevisionConflict()
        return current

    async def check_delete_policy(self, group_id: str) -> GroupDeletionAllowed:
        return GroupDeletionAllowed()

    async def is_in_use(self, group_id: str) -> bool:
        return await self._usage.is_in_use(group_id)

    async def delete(self, group_id: str) -> GroupInUse | None:
        if await self.is_in_use(group_id):
            return GroupInUse()
        self._groups.pop(group_id, None)
        return None
