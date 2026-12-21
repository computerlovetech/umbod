from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from umbod.core.persistence import (
    Database,
    DatabaseSession,
    TransactionMode,
    Query,
    NoFilter,
    Unordered,
    DeleteQuery,
    Equals,
    AllFields,
    AllOf,
    UpsertCommand,
)
from umbod.core.groups.models import (
    Group,
    GroupAlreadyExists,
    GroupDeletionAllowed,
    GroupDeletionPolicyRejection,
    GroupDeleted,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.ports import GroupCatalogueSession, GroupDeletionPolicy, GroupUsage
from umbod.core.system_settings.provider_exposure import remove_group_exposures
from umbod.core.system_settings.store import read_settings_in_session
from .schema import GROUP_TABLE, GROUP_ID, GROUP_INSTANCE_ID, GROUP_REVISION, PermissionGroupRecord, PermissionGroupKey
from .registration import create_group_in_session, register_group_in_session


class DatabaseGroupCatalogue:
    def __init__(
        self, database: Database, session_factory: Callable[[DatabaseSession], GroupCatalogueSession],
    ) -> None:
        self._database = database
        self._session_factory = session_factory

    async def list_groups(self) -> tuple[Group, ...]:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            rows = await session.find_many(
                GROUP_TABLE, Query(NoFilter(), AllFields(), Unordered())
            )
        return tuple(
            row.to_group() for row in sorted(rows, key=lambda row: row.group_id)
        )

    @asynccontextmanager
    async def write(self) -> AsyncIterator[GroupCatalogueSession]:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            yield self._session_factory(session)


class DatabaseGroupCatalogueSession:
    def __init__(
        self, session: DatabaseSession, usage: GroupUsage, deletion_policy: GroupDeletionPolicy,
    ) -> None:
        self._session = session
        self._usage = usage
        self._deletion_policy = deletion_policy

    async def register(self, group_id: str) -> None:
        await register_group_in_session(self._session, group_id)

    async def register_metadata(self, request: RegisterGroupMetadata) -> None:
        await self.create(request)

    async def create(self, request: RegisterGroupMetadata) -> Group | GroupAlreadyExists:
        return await create_group_in_session(self._session, request)

    async def update_metadata(
        self, group_id: str, request: UpdateGroupMetadata
    ) -> Group | GroupNotFound | GroupRevisionConflict:
        current = await self._find_group_at_revision(group_id, request.expected_revision)
        if not isinstance(current, PermissionGroupRecord):
            return current
        updated = PermissionGroupRecord(
            group_id=group_id, label=request.label, description=request.description,
            revision=current.revision + 1, instance_id=current.instance_id,
        )
        await self._session.upsert(
            GROUP_TABLE,
            UpsertCommand(key=PermissionGroupKey(group_id=group_id), row=updated),
        )
        return updated.to_group()

    async def find_deletion_target(
        self, group_id: str, expected_revision: GroupRevision,
    ) -> PreparedGroupDeletion | GroupNotFound | GroupRevisionConflict:
        current = await self._find_group_at_revision(group_id, expected_revision)
        if not isinstance(current, PermissionGroupRecord):
            return current
        settings = await read_settings_in_session(self._session)
        overrides = tuple(sorted(
            (key, state.policy.groups[group_id])
            for key, state in settings.provider_exposure.items() if group_id in state.policy.groups
        ))
        return PreparedGroupDeletion(current.to_group(), current.instance_id, overrides)

    async def _find_group_at_revision(
        self, group_id: str, expected_revision: GroupRevision,
    ) -> PermissionGroupRecord | GroupNotFound | GroupRevisionConflict:
        current = await self._session.find_one(
            GROUP_TABLE, Query(Equals(GROUP_ID, group_id), AllFields(), Unordered())
        )
        if current is None:
            return GroupNotFound()
        if current.revision != expected_revision:
            return GroupRevisionConflict()
        return current

    async def check_delete_policy(
        self, group_id: str,
    ) -> GroupDeletionAllowed | GroupDeletionPolicyRejection:
        return await self._deletion_policy.check(self._session, group_id)

    async def is_in_use(self, group_id: str) -> bool:
        return await self._usage.is_in_use(group_id)

    async def remove(self, target: PreparedGroupDeletion) -> GroupDeleted | GroupNotFound:
        group_id = target.group.group_id
        deleted = await self._session.delete(GROUP_TABLE, DeleteQuery(AllOf((
            Equals(GROUP_ID, group_id), Equals(GROUP_INSTANCE_ID, target.instance_id),
            Equals(GROUP_REVISION, target.group.revision),
        ))))
        if not deleted:
            return GroupNotFound()
        await remove_group_exposures(self._session, group_id)
        return GroupDeleted()
