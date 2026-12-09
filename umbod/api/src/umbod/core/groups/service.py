from .models import (
    Group,
    GroupAlreadyExists,
    GroupDeleted,
    GroupDeletionAllowed,
    GroupDeletionPolicyRejection,
    GroupDeletionRejection,
    GroupInUse,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroup,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from .ports import GroupCatalogue, GroupCatalogueSession


class GroupManagementService:
    def __init__(self, catalogue: GroupCatalogue) -> None:
        self._catalogue = catalogue

    async def list_groups(self) -> tuple[Group, ...]:
        return await self._catalogue.list_groups()

    async def register_group(self, request: RegisterGroup) -> None:
        async with self._catalogue.write() as session:
            await session.register(request.group_id)

    async def register_group_metadata(self, request: RegisterGroupMetadata) -> None:
        async with self._catalogue.write() as session:
            await session.register_metadata(request)

    async def create_group(self, request: RegisterGroupMetadata) -> Group | GroupAlreadyExists:
        async with self._catalogue.write() as session:
            return await session.create(request)

    async def update_group_metadata(
        self, group_id: str, request: UpdateGroupMetadata
    ) -> Group | GroupNotFound | GroupRevisionConflict:
        async with self._catalogue.write() as session:
            result = await session.update_metadata(group_id, request)
        return result

    async def delete_group(self, group_id: str) -> GroupInUse | None:
        async with self._catalogue.write() as session:
            result = await session.delete(group_id)
        return result

    async def delete_group_with_policy(
        self, group_id: str,
    ) -> GroupDeleted | GroupInUse | GroupDeletionPolicyRejection:
        async with self._catalogue.write() as session:
            return await _delete_with_policy(session, group_id)

    async def prepare_delete_group(
        self, group_id: str, expected_revision: GroupRevision,
    ) -> PreparedGroupDeletion | GroupDeletionRejection:
        async with self._catalogue.write() as session:
            target = await session.find_deletion_target(group_id, expected_revision)
            if not isinstance(target, PreparedGroupDeletion):
                return target
            policy = await session.check_delete_policy(group_id)
            if not isinstance(policy, GroupDeletionAllowed):
                return policy
            if await session.is_in_use(group_id):
                return GroupInUse()
            return target

    async def delete_prepared_group(
        self, prepared: PreparedGroupDeletion,
    ) -> GroupDeleted | GroupDeletionRejection:
        group_id = prepared.group.group_id
        async with self._catalogue.write() as session:
            target = await session.find_deletion_target(group_id, prepared.group.revision)
            if not isinstance(target, PreparedGroupDeletion):
                return target
            if prepared.instance_id != target.instance_id:
                return GroupRevisionConflict()
            return await _delete_with_policy(session, group_id)


async def _delete_with_policy(
    session: GroupCatalogueSession, group_id: str,
) -> GroupDeleted | GroupInUse | GroupDeletionPolicyRejection:
    policy = await session.check_delete_policy(group_id)
    if not isinstance(policy, GroupDeletionAllowed):
        return policy
    result = await session.delete(group_id)
    return GroupDeleted() if result is None else result
