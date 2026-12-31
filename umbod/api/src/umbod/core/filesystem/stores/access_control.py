from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    GreaterThan,
    NoFilter,
    OneOf,
    OrderBy,
    Predicate,
    Query,
    ReadSession,
    PersistenceDecodingError,
    PersistenceOperationError,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from ..namespace import ROOT_ID
from ..ports import NodeReader, SessionAccess
from ..namespaces.models import NamespacePolicy
from ..errors import OwnershipNotFound, PolicyConflict, PolicyDecodingFailure
from ..models import (
    SYSTEM_ROOT_OWNER, AccessGrant, DirectoryInheritance, NodeId, NoOwnership, Ownership,
    Principal, PrincipalType, RootParent, managed_principal_id,
)
from .schema import (
    BOUNDARY_NODE,
    BOUNDARY_TABLE,
    BoundaryRecord,
    GRANT_ISSUER,
    GRANT_NODE,
    GRANT_PRINCIPAL,
    GRANT_TABLE,
    GRANT_TYPE,
    OWNER_NODE,
    OWNER_TABLE,
    GrantKey,
    GrantRecord,
    NodeKey,
    OwnershipRecord,
)
from .session import storage_session
from .discovery_events import append_discovery_changed


def grant_key(node_id: NodeId, principal: Principal) -> GrantKey:
    return GrantKey(
        node_id=str(node_id),
        principal_type=principal.type.value,
        issuer=principal.issuer,
        principal_id=principal.id,
    )


async def retire_managed_access(session: DatabaseSession, target: GrantTarget) -> None:
    from .namespaces import retire_managed_homes

    principal_id = managed_principal_id(target)
    roots = await retire_managed_homes(session, principal_id)
    changed = await _retire_owners(session, principal_id, roots)
    incoming = AllOf((
        Equals(GRANT_TYPE, PrincipalType.MANAGED.value),
        Equals(GRANT_PRINCIPAL, principal_id),
    ))
    grants = await session.find_many(GRANT_TABLE, Query(incoming, AllFields(), Unordered()))
    if await session.delete(GRANT_TABLE, DeleteQuery(incoming)) != len(grants):
        raise PersistenceOperationError("Incomplete managed grant cleanup")
    if changed or grants:
        await append_discovery_changed(session)


async def _retire_owners(
    session: DatabaseSession, principal_id: str, roots: set[NodeId],
) -> bool:
    from .namespace import read_nodes

    changed = False
    predicate: Predicate[OwnershipRecord] = NoFilter()
    while rows := await session.find_many(
        OWNER_TABLE, Query(predicate, AllFields(), OrderBy((OWNER_NODE,)), limit=200),
    ):
        predicate = GreaterThan(OWNER_NODE, rows[-1].node_id)
        owned = {
            row.payload.node_id for row in rows
            if row.payload.owner.type == PrincipalType.MANAGED and row.payload.owner.id == principal_id
        }
        if not owned:
            continue
        if not owned.isdisjoint(roots) or ROOT_ID in owned:
            raise PersistenceOperationError("Conflicting managed root ownership")
        nodes = await read_nodes(session, owned)
        for node in nodes.values():
            if node.parent_id == ROOT_ID:
                raise PersistenceOperationError("Unbound managed home")
            await _store_owner(session, Ownership(node_id=node.id, owner=SYSTEM_ROOT_OWNER))
        changed = True
    return changed


async def _store_grant(session: DatabaseSession, grant: AccessGrant) -> None:
    key = grant_key(grant.node_id, grant.principal)
    await session.upsert(
        GRANT_TABLE,
        UpsertCommand(
            key=key,
            row=GrantRecord(
                **key.model_dump(), payload=grant.model_copy(deep=True)
            ),
        ),
    )

    await append_discovery_changed(session)


async def _store_owner(session: DatabaseSession, ownership: Ownership) -> None:
    key = NodeKey(node_id=str(ownership.node_id))
    await session.upsert(
        OWNER_TABLE, UpsertCommand(
            key=key, row=OwnershipRecord(node_id=key.node_id, payload=ownership.model_copy(deep=True)),
        ),
    )


async def granted_node_ids(
    session: ReadSession, principals: frozenset[Principal],
) -> frozenset[NodeId]:
    by_authority: dict[tuple[PrincipalType, str], set[str]] = {}
    for principal in principals:
        by_authority.setdefault((principal.type, principal.issuer), set()).add(principal.id)

    node_ids: set[NodeId] = set()
    try:
        for (principal_type, issuer), principal_ids in by_authority.items():
            ids = sorted(principal_ids)
            for offset in range(0, len(ids), 200):
                rows = await session.find_many(
                    GRANT_TABLE,
                    Query(
                        filter=AllOf((
                            Equals(GRANT_TYPE, principal_type.value),
                            Equals(GRANT_ISSUER, issuer),
                            OneOf(GRANT_PRINCIPAL, tuple(ids[offset:offset + 200])),
                        )),
                        projection=AllFields(),
                        ordering=Unordered(),
                    ),
                )
                node_ids.update(row.payload.node_id for row in rows)
    except PersistenceDecodingError as error:
        raise PolicyDecodingFailure("Stored filesystem policy cannot be decoded") from error
    return frozenset(node_ids)


class DatabaseAccessControl:
    def __init__(self, database: Database) -> None:
        self._database = database

    @asynccontextmanager
    async def authorization_read(self) -> AsyncIterator[tuple[NodeReader, SessionAccess]]:
        from .namespace import SessionNodeReader

        async with self._database.read_session() as session:
            yield SessionNodeReader(session), SessionAccessReader(session)

    async def list_namespace_policies(self) -> list[NamespacePolicy]:
        async with self._database.read_session() as session:
            from .namespaces import namespace_policies
            return await namespace_policies(session)

    async def find_owner(self, node_id: NodeId) -> Ownership | NoOwnership:
        async with storage_session(self._database, TransactionMode.READ_WRITE) as session:
            return await SessionAccessControl(session).find_owner(node_id)

    async def get_owner(self, node_id: NodeId) -> Ownership:
        async with storage_session(self._database, TransactionMode.READ_WRITE) as session:
            return await SessionAccessControl(session).get_owner(node_id)

    async def get_inheritance(self, node_id: NodeId) -> DirectoryInheritance:
        async with storage_session(self._database, TransactionMode.READ_WRITE) as session:
            return await SessionAccessReader(session).get_inheritance(node_id)

    async def set_inheritance(self, node_id: NodeId, inheritance: DirectoryInheritance) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await SessionAccessControl(session).set_inheritance(node_id, inheritance)

    async def set_owner(self, ownership: Ownership) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            return await SessionAccessControl(session).set_owner(ownership)

    async def list_grants(self, node_id: NodeId) -> list[AccessGrant]:
        async with storage_session(self._database, TransactionMode.READ_WRITE) as session:
            return await SessionAccessControl(session).list_grants(node_id)

    async def list_granted_node_ids(self, principals: frozenset[Principal]) -> frozenset[NodeId]:
        async with self._database.read_session() as session:
            return await granted_node_ids(session, principals)

    async def add_grant(self, grant: AccessGrant) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            return await SessionAccessControl(session).add_grant(grant)

    async def remove_grant(self, node_id: NodeId, principal: Principal) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            return await SessionAccessControl(session).remove_grant(node_id, principal)

    async def clear_node(self, node_id: NodeId) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await SessionAccessControl(session).clear_node(node_id)


class SessionAccessReader:
    def __init__(self, session: ReadSession) -> None:
        self._reader = session

    @property
    def authorization_session(self) -> ReadSession:
        return self._reader

    async def inheriting_roots(self, roots: tuple[NodeId, ...]) -> frozenset[NodeId]:
        from .namespace import read_nodes

        nodes = await read_nodes(self._reader, set(roots))
        parents = {node.id: node.parent_id for node in nodes.values() if not isinstance(node.parent_id, RootParent)}
        independent = await self.independent_ids((ROOT_ID, *roots, *parents.values()))
        return frozenset(
            root for root, parent in parents.items()
            if independent.isdisjoint((root, parent, ROOT_ID))
        )

    async def independent_ids(self, node_ids: tuple[NodeId, ...]) -> frozenset[NodeId]:
        from .authorization_facts import read_scoped_acls

        _, _, boundaries = await read_scoped_acls(self._reader, (), marker_only=node_ids)
        return boundaries

    async def list_namespace_policies(self) -> list[NamespacePolicy]:
        from .namespaces import namespace_policies
        return await namespace_policies(self._reader)

    async def find_owner(self, node_id: NodeId) -> Ownership | NoOwnership:
        record = await self._reader.find_one(
            OWNER_TABLE,
            Query(
                filter=Equals(OWNER_NODE, str(node_id)),
                projection=AllFields(),
                ordering=Unordered(),
            ),
        )
        if record is None:
            return NoOwnership()
        return record.payload.model_copy(deep=True)

    async def get_owner(self, node_id: NodeId) -> Ownership:
        ownership = await self.find_owner(node_id)
        if isinstance(ownership, NoOwnership):
            raise OwnershipNotFound(str(node_id))
        return ownership

    async def get_inheritance(self, node_id: NodeId) -> DirectoryInheritance:
        try:
            record = await self._reader.find_one(
                BOUNDARY_TABLE,
                Query(
                    filter=Equals(BOUNDARY_NODE, str(node_id)),
                    projection=AllFields(),
                    ordering=Unordered(),
                ),
            )
        except PersistenceDecodingError as error:
            raise PolicyDecodingFailure("Stored filesystem policy cannot be decoded") from error
        return DirectoryInheritance.INHERIT if record is None else record.inheritance

    async def list_grants(self, node_id: NodeId) -> list[AccessGrant]:
        try:
            records = await self._reader.find_many(
                GRANT_TABLE,
                Query(
                    filter=Equals(GRANT_NODE, str(node_id)),
                    projection=AllFields(),
                    ordering=Unordered(),
                ),
            )
        except PersistenceDecodingError as error:
            raise PolicyDecodingFailure("Stored filesystem policy cannot be decoded") from error
        return [record.payload.model_copy(deep=True) for record in records]

    async def list_granted_node_ids(self, principals: frozenset[Principal]) -> frozenset[NodeId]:
        return await granted_node_ids(self._reader, principals)


class SessionAccessControl(SessionAccessReader):
    def __init__(self, session: DatabaseSession) -> None:
        super().__init__(session)
        self._session = session

    async def clear_node(self, node_id: NodeId) -> None:
        await self._session.delete(BOUNDARY_TABLE, DeleteQuery(filter=Equals(BOUNDARY_NODE, str(node_id))))
        await self._session.delete(GRANT_TABLE, DeleteQuery(filter=Equals(GRANT_NODE, str(node_id))))
        await self._session.delete(OWNER_TABLE, DeleteQuery(filter=Equals(OWNER_NODE, str(node_id))))
        await append_discovery_changed(self._session)

    async def set_inheritance(self, node_id: NodeId, inheritance: DirectoryInheritance) -> None:
        if await self.get_inheritance(node_id) == inheritance:
            return
        key = NodeKey(node_id=str(node_id))
        if inheritance == DirectoryInheritance.INHERIT:
            await self._session.delete(BOUNDARY_TABLE, DeleteQuery(filter=Equals(BOUNDARY_NODE, key.node_id)))
        else:
            await self._session.upsert(
                BOUNDARY_TABLE,
                UpsertCommand(
                    key=key,
                    row=BoundaryRecord(node_id=key.node_id, inheritance=inheritance),
                ),
            )
        await append_discovery_changed(self._session)

    async def set_owner(self, ownership: Ownership) -> None:
        await self._require_registered_group(ownership.owner)
        await _store_owner(self._session, ownership)
        await append_discovery_changed(self._session)

    async def add_grant(self, grant: AccessGrant) -> None:
        await self._require_registered_group(grant.principal)
        await _store_grant(self._session, grant)

    async def _require_registered_group(self, principal: Principal) -> None:
        if principal.type != PrincipalType.GROUP:
            return
        if not principal.id.strip() or await read_group_instance(self._session, principal.id) is None:
            raise PolicyConflict("Group is not registered")

    async def remove_grant(self, node_id: NodeId, principal: Principal) -> None:
        key = grant_key(node_id, principal)
        await self._session.delete(
            GRANT_TABLE,
            DeleteQuery(
                filter=AllOf(
                    (
                        Equals(GRANT_NODE, key.node_id),
                        Equals(GRANT_TYPE, key.principal_type),
                        Equals(GRANT_ISSUER, key.issuer),
                        Equals(GRANT_PRINCIPAL, key.principal_id),
                    )
                )
            ),
        )
        await append_discovery_changed(self._session)
