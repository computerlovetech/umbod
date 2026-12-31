from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import batched

from umbod.core.group_grants.contracts import GrantTargetRegistry
from umbod.core.groups.models import Group
from umbod.core.identity_directory.ports import ObservedUserDirectory
from umbod.core.identity_directory.store import SessionObservedUsers
from umbod.core.groups.stores.reads import read_registered_group_ids
from umbod.core.groups.stores.schema import GROUP_TABLE
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, NoFilter, OneOf, Query, ReadSession, TransactionMode, Unordered,
)

from ..errors import PolicyConflict
from ..models import AccessGrant, NodeId, PrincipalType
from ..ports import AccessControlDriver, NamespaceDriver
from ..sharing.directory import ManagedSharingDirectory
from ..sharing.ports import ManagedDirectory, RegisteredGroupReader, SharingGrantWriter, SharingSession, SummarySession
from .access_control import SessionAccessControl, SessionAccessReader, _store_grant
from .authorization_facts import read_owners
from .namespace import SessionNamespace, SessionNodeReader
from .schema import GRANT_NODE, GRANT_TABLE
from .session import storage_errors, storage_session


class SessionRegisteredGroups:
    def __init__(self, session: ReadSession) -> None:
        self._session = session

    async def registered_groups(self) -> tuple[Group, ...]:
        records = await self._session.find_many(
            GROUP_TABLE,
            Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()),
        )
        return tuple(record.to_group() for record in records)

    async def registered_group_ids(self) -> frozenset[str]:
        return await read_registered_group_ids(self._session)


class SessionSharingGrants(SessionRegisteredGroups):
    def __init__(self, session: DatabaseSession) -> None:
        super().__init__(session)
        self._writer = session
        self._registered: frozenset[str] = frozenset()

    async def registered_group_ids(self) -> frozenset[str]:
        self._registered = await super().registered_group_ids()
        return self._registered

    async def upsert(self, grant: AccessGrant) -> None:
        principal = grant.principal
        if principal.type == PrincipalType.GROUP and (
            not principal.id.strip() or principal.id not in self._registered
        ):
            raise PolicyConflict("Group is not registered")
        await _store_grant(self._writer, grant)


@dataclass(frozen=True)
class DatabaseSharingSession:
    managed: ManagedDirectory
    users: ObservedUserDirectory
    namespace: NamespaceDriver
    access_control: AccessControlDriver
    groups: RegisteredGroupReader
    grants: SharingGrantWriter


@dataclass(frozen=True)
class DatabaseSummarySession:
    namespace: SessionNodeReader
    managed: ManagedDirectory
    users: ObservedUserDirectory
    groups: RegisteredGroupReader
    access_control: SessionAccessReader

    async def owned_grants(self, node_ids: tuple[NodeId, ...]) -> dict[NodeId, tuple[AccessGrant, ...]]:
        session = self.access_control.authorization_session
        owners = await read_owners(session, set(node_ids))
        grouped: dict[NodeId, list[AccessGrant]] = {owner.node_id: [] for owner in owners}
        for batch in batched(map(str, grouped), 200):
            grants = await session.find_many(GRANT_TABLE, Query(OneOf(GRANT_NODE, batch), AllFields(), Unordered()))
            for row in grants:
                grouped[row.payload.node_id].append(row.payload)
        return {key: tuple(value) for key, value in grouped.items()}


class DatabaseSharingTransactions:
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._registry = registry
        self._database = database

    @property
    def registry(self) -> GrantTargetRegistry:
        return self._registry

    @asynccontextmanager
    async def read(self) -> AsyncIterator[SummarySession]:
        with storage_errors("Filesystem sharing read failed"):
            async with self._database.read_session() as session:
                yield DatabaseSummarySession(
                    namespace=SessionNodeReader(session),
                    managed=ManagedSharingDirectory(session, self._registry),
                    users=SessionObservedUsers(session),
                    groups=SessionRegisteredGroups(session),
                    access_control=SessionAccessReader(session),
                )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[SharingSession]:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            grants = SessionSharingGrants(session)
            yield DatabaseSharingSession(
                managed=ManagedSharingDirectory(session, self._registry),
                users=SessionObservedUsers(session),
                namespace=SessionNamespace(session),
                access_control=SessionAccessControl(session),
                groups=grants,
                grants=grants,
            )
