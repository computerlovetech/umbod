from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from umbod.core.groups.models import GroupInstance

from .models import (
    CreateNamespaceMetadata,
    NamespaceDetails,
    NamespaceGroupAccessChange,
    NamespaceGroupAccessResult,
    NamespaceSummary,
    NamespaceWriteResult,
    SaveNamespaceMetadata,
    SharedNamespaceView,
)


if TYPE_CHECKING:
    from ..authorization.managed import FilesystemCaller
    from ..authorization.ports import FilesystemIdentityResolver


class NamespaceRegistry(Protocol):
    async def list_visible(self, caller: FilesystemCaller, resolver: FilesystemIdentityResolver) -> list[NamespaceSummary]: ...
    async def list(self) -> list[NamespaceDetails]: ...
    async def create(self, command: CreateNamespaceMetadata, issuer: str) -> NamespaceWriteResult: ...
    async def save(self, namespace_id: UUID, command: SaveNamespaceMetadata, issuer: str) -> NamespaceWriteResult: ...


class NamespaceGroupAccessPatcher(Protocol):
    async def patch_group_access(
        self, group: GroupInstance, command: NamespaceGroupAccessChange,
    ) -> NamespaceGroupAccessResult: ...


class NamespaceManagement(Protocol):
    async def list(self) -> list[SharedNamespaceView]: ...
    async def create(self, command: CreateNamespaceMetadata) -> NamespaceWriteResult: ...
    async def save(self, namespace_id: UUID, command: SaveNamespaceMetadata) -> NamespaceWriteResult: ...
