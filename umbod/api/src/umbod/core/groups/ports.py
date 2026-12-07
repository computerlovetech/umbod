from contextlib import AbstractAsyncContextManager
from typing import Protocol

from .models import (
    Group,
    GroupInstance,
    GroupInUse,
    GroupNotFound,
    GroupRevisionConflict,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)


class GroupInstanceLookup(Protocol):
    async def find_group_instance(self, group_id: str) -> GroupInstance | None: ...


class GroupUsage(Protocol):
    async def is_in_use(self, group_id: str) -> bool: ...


class GroupCatalogueSession(Protocol):
    async def register(self, group_id: str) -> None: ...

    async def register_metadata(self, request: RegisterGroupMetadata) -> None: ...

    async def update_metadata(
        self, group_id: str, request: UpdateGroupMetadata
    ) -> Group | GroupNotFound | GroupRevisionConflict: ...

    async def delete(self, group_id: str) -> GroupInUse | None: ...


class GroupCatalogue(Protocol):
    async def list_groups(self) -> tuple[Group, ...]: ...

    def write(self) -> AbstractAsyncContextManager[GroupCatalogueSession]: ...
