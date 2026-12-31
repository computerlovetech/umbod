from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from .authorization import FilesystemIdentityResolver
from .authorization.managed import FilesystemCaller, FilesystemIdentity, authorized_identity
from .ports import AccessControlDriver, AccessControlReader, NamespaceDriver, NamespaceReader


@dataclass(frozen=True)
class FilesystemSession:
    namespace: NamespaceDriver
    access_control: AccessControlDriver


@dataclass(frozen=True, slots=True)
class WriteTransactions[Session: FilesystemSession]:
    transaction: Callable[[], AbstractAsyncContextManager[Session]]
    resolver: FilesystemIdentityResolver

    @asynccontextmanager
    async def authorized(self, snapshot: FilesystemCaller) -> AsyncIterator[tuple[Session, FilesystemIdentity]]:
        async with (
            self.transaction() as session,
            authorized_identity(self.resolver, snapshot, session.access_control) as identity,
        ):
            yield session, identity


class SessionNamespaceReader(NamespaceReader, Protocol):
    async def root_exists(self) -> bool: ...


@dataclass(frozen=True)
class FilesystemReadSession:
    namespace: SessionNamespaceReader
    access_control: AccessControlReader


class FilesystemTransactions(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[FilesystemSession]: ...
    def read(self) -> AbstractAsyncContextManager[FilesystemReadSession]: ...
