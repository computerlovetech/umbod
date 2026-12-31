from contextlib import AbstractAsyncContextManager
from typing import Protocol

from umbod.core.persistence import ReadSession

from .models import (
    Group,
    GroupAlreadyExists,
    GroupCatalogueEntry,
    GroupDeletionAllowed,
    GroupDeletionPolicyRejection,
    GroupInstance,
    GroupDeleted,
    GroupNotFound,
    GroupRevision,
    GroupRevisionConflict,
    PreparedGroupDeletion,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)


class GroupInstanceLookup(Protocol):
    async def find_group_instance(self, group_id: str) -> GroupInstance | None: ...


class GroupUsage(Protocol):
    async def is_in_use(self, group_id: str) -> bool: ...


class GroupDeletionPolicy(Protocol):
    async def check(
        self, session: ReadSession, group_id: str
    ) -> GroupDeletionAllowed | GroupDeletionPolicyRejection: ...


class GroupCatalogueSession(Protocol):
    async def register(self, group_id: str) -> None: ...

    async def register_metadata(self, request: RegisterGroupMetadata) -> None: ...

    async def update_metadata(
        self, group_id: str, request: UpdateGroupMetadata
    ) -> Group | GroupNotFound | GroupRevisionConflict: ...

    async def create(self, request: RegisterGroupMetadata) -> Group | GroupAlreadyExists: ...

    async def find_deletion_target(
        self, group_id: str, expected_revision: GroupRevision,
    ) -> PreparedGroupDeletion | GroupNotFound | GroupRevisionConflict: ...

    async def check_delete_policy(
        self, group_id: str
    ) -> GroupDeletionAllowed | GroupDeletionPolicyRejection: ...

    async def is_in_use(self, group_id: str) -> bool: ...

    async def remove(self, target: PreparedGroupDeletion) -> GroupDeleted | GroupNotFound: ...


class GroupCatalogueReader(Protocol):
    async def list_catalogue(self) -> tuple[GroupCatalogueEntry, ...]: ...


class GroupCatalogue(Protocol):
    async def list_groups(self) -> tuple[Group, ...]: ...

    def write(self) -> AbstractAsyncContextManager[GroupCatalogueSession]: ...
