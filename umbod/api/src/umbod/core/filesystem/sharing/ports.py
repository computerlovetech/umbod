from contextlib import AbstractAsyncContextManager
from typing import Protocol

from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.contracts import DirectoryEntry, GrantTargetRegistry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups.models import Group
from umbod.core.identity_directory.ports import ObservedUserDirectory

from ..authorization.managed import FilesystemCaller
from ..models import AccessGrant, NodeId
from ..ports import AccessControlDriver, AccessControlReader, NodeReader
from .models import (
    NodePolicyView, NodeSharingSummaries, ReplaceNodePolicy, SetDirectoryInheritance,
    ShareNodePolicy, ShareNodeResult, SharingScope, SharingRecipientSearchQuery, SharingRecipientSearchResult,
)


class RegisteredGroupReader(Protocol):
    async def registered_groups(self) -> tuple[Group, ...]: ...

    async def registered_group_ids(self) -> frozenset[str]: ...


class SharingGrantWriter(Protocol):
    async def upsert(self, grant: AccessGrant) -> None: ...


class ManagedDirectory(Protocol):
    @property
    def kinds(self) -> tuple[str, ...]: ...

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]: ...

    async def lookup(self, targets: frozenset[GrantTarget]) -> tuple[DirectoryEntry, ...]: ...

    async def require(self, target: GrantTarget) -> None: ...


class SharingDirectory(Protocol):
    @property
    def managed(self) -> ManagedDirectory: ...

    @property
    def users(self) -> ObservedUserDirectory: ...

    @property
    def groups(self) -> RegisteredGroupReader: ...


class SharingReader(SharingDirectory, Protocol):
    @property
    def namespace(self) -> NodeReader: ...

    @property
    def access_control(self) -> AccessControlReader: ...


class SummarySession(SharingReader, Protocol):
    async def owned_grants(self, node_ids: tuple[NodeId, ...]) -> dict[NodeId, tuple[AccessGrant, ...]]: ...


class SharingSession(SharingReader, Protocol):
    @property
    def access_control(self) -> AccessControlDriver: ...

    @property
    def grants(self) -> SharingGrantWriter: ...


class SharingTransactions(Protocol):
    @property
    def registry(self) -> GrantTargetRegistry: ...

    def read(self) -> AbstractAsyncContextManager[SummarySession]: ...

    def transaction(self) -> AbstractAsyncContextManager[SharingSession]: ...


class FilesystemSharing(Protocol):
    async def search_recipients(
        self, snapshot: FilesystemCaller, node_id: NodeId, query: SharingRecipientSearchQuery,
    ) -> SharingRecipientSearchResult: ...

    async def share(
        self, snapshot: FilesystemCaller, node_id: NodeId, command: ShareNodePolicy,
    ) -> ShareNodeResult: ...

    async def summarize_nodes(
        self, snapshot: FilesystemCaller, node_ids: tuple[NodeId, ...],
    ) -> NodeSharingSummaries: ...

    async def inspect(
        self, snapshot: CallerSnapshot, node_id: NodeId, scope: SharingScope,
    ) -> NodePolicyView: ...

    async def set_inheritance(
        self, snapshot: CallerSnapshot, node_id: NodeId, command: SetDirectoryInheritance,
    ) -> NodePolicyView: ...

    async def replace(
        self, snapshot: CallerSnapshot, node_id: NodeId, command: ReplaceNodePolicy,
    ) -> NodePolicyView: ...
