from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from asyncio import Lock
from uuid import uuid4

from umbod.core.groups.models import (
    Group,
    GroupAlreadyExists,
    GroupDeletionAllowed,
    GroupDeleted,
    GroupDeletionRejection,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.ports import GroupCatalogue, GroupCatalogueSession, GroupUsage
from umbod.core.groups import delete_prepared_group_in_session, prepare_delete_group_in_session
from umbod.core.groups.stores.composition import create_group_catalogue
from umbod.core.persistence import Database


async def prepare_group(
    catalogue: GroupCatalogue, group_id: str, expected_revision: int,
) -> PreparedGroupDeletion | GroupDeletionRejection:
    async with catalogue.write() as session:
        return await prepare_delete_group_in_session(session, group_id, expected_revision)


async def delete_prepared_group(
    catalogue: GroupCatalogue, target: PreparedGroupDeletion,
) -> GroupDeleted | GroupDeletionRejection:
    async with catalogue.write() as session:
        return await delete_prepared_group_in_session(session, target)


async def delete_group_in_session(
    session: GroupCatalogueSession, group_id: str, expected_revision: int,
) -> GroupDeleted | GroupDeletionRejection:
    target = await prepare_delete_group_in_session(session, group_id, expected_revision)
    if not isinstance(target, PreparedGroupDeletion):
        return target
    return await delete_prepared_group_in_session(session, target)


async def delete_group(database: Database, group_id: str, expected_revision: int = 1) -> GroupDeleted | GroupDeletionRejection:
    async with create_group_catalogue(database).write() as session:
        return await delete_group_in_session(session, group_id, expected_revision)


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

    async def remove(self, target: PreparedGroupDeletion) -> GroupDeleted | GroupNotFound:
        if self._groups.get(target.group.group_id) != target:
            return GroupNotFound()
        del self._groups[target.group.group_id]
        return GroupDeleted()
