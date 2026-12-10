from typing import Protocol
from uuid import UUID

from umbod.core.groups.models import GroupInstance

from ..models import Principal
from .models import (
    CreateSharedNamespace,
    DeleteSharedNamespace,
    NamespaceDeletionResult,
    NamespaceDetails,
    NamespaceGroupAccessChange,
    NamespaceGroupAccessResult,
    NamespacePolicy,
    NamespaceWriteResult,
    SaveSharedNamespace,
    SaveSharedNamespaceDescription,
    SharedNamespaceView,
)


class NamespaceRegistry(Protocol):
    async def provision_personal(self, user: Principal) -> NamespacePolicy: ...
    async def list(self) -> list[NamespaceDetails]: ...
    async def create(self, command: CreateSharedNamespace, issuer: str) -> NamespaceWriteResult: ...
    async def save(self, namespace_id: UUID, command: SaveSharedNamespace | SaveSharedNamespaceDescription, issuer: str) -> NamespaceWriteResult: ...
    async def delete(self, namespace_id: UUID, command: DeleteSharedNamespace, issuer: str) -> NamespaceDeletionResult: ...


class NamespaceGroupAccessPatcher(Protocol):
    async def patch_group_access(
        self, group: GroupInstance, command: NamespaceGroupAccessChange,
    ) -> NamespaceGroupAccessResult: ...


class NamespaceManagement(Protocol):
    async def list(self) -> list[SharedNamespaceView]: ...
    async def create(self, command: CreateSharedNamespace) -> NamespaceWriteResult: ...
    async def save(self, namespace_id: UUID, command: SaveSharedNamespace | SaveSharedNamespaceDescription) -> NamespaceWriteResult: ...
    async def delete(self, namespace_id: UUID, command: DeleteSharedNamespace) -> NamespaceDeletionResult: ...
