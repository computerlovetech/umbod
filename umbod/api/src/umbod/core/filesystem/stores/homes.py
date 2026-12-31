from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Self, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import ConfigDict, model_validator

from umbod.proxies import Model
from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, Equals, Field, InsertCommand, KeyCodec,
    PersistenceDecodingError, PydanticJsonCodec, Query, ReadSession, RowCodec, Table, TableIdentity, TextCodec, TransactionMode, Unordered,
)
from ..authorization import FilesystemIdentityResolver, PermissionDenied
from ..authorization.managed import FilesystemCaller, FilesystemIdentity, ManagedNamespaceIdentity, authorized_identity
from ..creation.service import require_unowned_unshared_node
from ..errors import MissingNode
from ..homes.models import HomeBinding
from ..homes.ports import HomeTransaction
from ..models import Node, NodeId, NodeKind, NodeMetadata, Ownership, Principal, PrincipalType, UnspecifiedContentType
from ..namespace import ROOT_ID
from ..namespaces.models import NamespacePolicy
from .access_control import SessionAccessControl, SessionAccessReader
from .namespace import SessionNamespace, read_nodes
from .session import storage_session


class HomeKey(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    issuer: str
    user_id: str


class HomeRecord(HomeKey):
    payload: HomeBinding

    @model_validator(mode="after")
    def validate_key(self) -> Self:
        if (self.issuer, self.user_id) != (self.payload.user.issuer, self.payload.user.id):
            raise ValueError("Home binding index mismatch")
        return self


HOME_IDENTITY = TableIdentity("filesystem_homes")
HOME_ISSUER = Field[HomeRecord, str](HOME_IDENTITY, "issuer", TextCodec())
HOME_USER = Field[HomeRecord, str](HOME_IDENTITY, "user_id", TextCodec())
HOME_PAYLOAD = Field[HomeRecord, HomeBinding](HOME_IDENTITY, "payload", PydanticJsonCodec(HomeBinding))
HOME_TABLE = Table(
    HOME_IDENTITY,
    RowCodec(HomeRecord, cast(tuple[Field[HomeRecord, object], ...], (HOME_ISSUER, HOME_USER, HOME_PAYLOAD))),
    KeyCodec(HomeKey, cast(tuple[Field[HomeRecord, object], ...], (HOME_ISSUER, HOME_USER))),
)


class SessionHomes:
    def __init__(self, session: DatabaseSession) -> None:
        self._session = session

    async def save(self, binding: HomeBinding) -> None:
        if not await self._session.insert(HOME_TABLE, InsertCommand(row=HomeRecord(
            issuer=binding.user.issuer, user_id=binding.user.id, payload=binding,
        ))):
            raise PermissionDenied()


@dataclass(frozen=True, slots=True)
class PersonalHome:
    policy: NamespacePolicy
    node: Node


class Unbound:
    __slots__ = ()


async def _home_directory(session: ReadSession, root: NodeId) -> Node:
    try:
        nodes = await read_nodes(session, {ROOT_ID, root})
    except MissingNode:
        raise PermissionDenied() from None
    node = nodes[root]
    if node.kind != NodeKind.DIRECTORY or node.parent_id != ROOT_ID:
        raise PermissionDenied()
    return node


async def verified_home_root(session: ReadSession, actor: Principal, root: NodeId) -> Node:
    node = await _home_directory(session, root)
    access = SessionAccessReader(session)
    if (
        await access.find_owner(root) != Ownership(node_id=root, owner=actor)
        or await access.independent_ids((ROOT_ID, root))
    ):
        raise PermissionDenied()
    return node


async def _lookup_user(session: ReadSession, user: Principal) -> PersonalHome | HomeBinding | Unbound:
    from .namespaces import namespace_policies

    if user.type != PrincipalType.USER:
        raise PermissionDenied()
    policies = await namespace_policies(session)
    matches = [policy for policy in policies if user in policy.owners]
    record = await session.find_one(
        HOME_TABLE, Query(
            AllOf((Equals(HOME_ISSUER, user.issuer), Equals(HOME_USER, user.id))),
            AllFields(), Unordered(),
        ),
    )
    if record is None:
        if matches:
            raise PermissionDenied()
        return Unbound()
    root = record.payload.node_id
    if not matches:
        if any(policy.root_node_id == root for policy in policies):
            raise PermissionDenied()
        return record.payload
    if len(matches) != 1 or matches[0].root_node_id != root:
        raise PermissionDenied()
    return PersonalHome(matches[0], await _home_directory(session, root))


async def _lookup(session: ReadSession, identity: FilesystemIdentity) -> PersonalHome | HomeBinding | Unbound:
    if not isinstance(identity, ManagedNamespaceIdentity):
        return await _lookup_user(session, identity.actor)
    matches = [policy for policy in identity.policies if identity.actor in policy.owners]
    if not matches:
        return Unbound()
    if len(matches) != 1:
        raise PermissionDenied()
    policy, = matches
    return PersonalHome(policy, await verified_home_root(session, identity.actor, policy.root_node_id))


async def _bind(session: DatabaseSession, actor: Principal, node: Node) -> PersonalHome:
    from .namespaces import namespace_policies, persist_policy

    namespace_id = uuid4()
    if actor.type == PrincipalType.USER:
        binding = HomeBinding(user=actor, node_id=node.id)
        namespace_id = uuid5(NAMESPACE_URL, binding.model_dump_json())
    if any(p.id == namespace_id or p.root_node_id == node.id for p in await namespace_policies(session)):
        raise PermissionDenied()
    policy = NamespacePolicy(
        id=namespace_id, root_node_id=node.id, name="My files", kind="personal",
        issuer=actor.issuer, revision=1, owners=frozenset({actor}), grants=(),
    )
    await persist_policy(session, policy)
    return PersonalHome(policy, node)


async def adopt_personal(session: DatabaseSession, binding: HomeBinding) -> NamespacePolicy:
    current = await _lookup_user(session, binding.user)
    if isinstance(current, Unbound):
        raise PermissionDenied()
    return (await _provision(session, binding.user, current)).policy


async def _provision(
    session: DatabaseSession, actor: Principal, current: PersonalHome | HomeBinding | Unbound,
) -> PersonalHome:
    if isinstance(current, PersonalHome):
        return current
    if isinstance(current, HomeBinding):
        node = await verified_home_root(session, actor, current.node_id)
    else:
        transaction = await _transaction(session)
        node = await transaction.namespace.create_node(
            ROOT_ID, f"Home-{uuid4()}", NodeKind.DIRECTORY,
            NodeMetadata(content_type=UnspecifiedContentType(), attributes={}),
        )
        await require_unowned_unshared_node(transaction, node.id)
        await transaction.access_control.set_owner(Ownership(node_id=node.id, owner=actor))
        if actor.type == PrincipalType.USER:
            await transaction.homes.save(HomeBinding(user=actor, node_id=node.id))
        await verified_home_root(session, actor, node.id)
    return await _bind(session, actor, node)


async def _transaction(session: DatabaseSession) -> HomeTransaction:
    namespace = SessionNamespace.provisioning(session)
    await namespace.initialize_root()
    return HomeTransaction(
        namespace=namespace, access_control=SessionAccessControl(session), homes=SessionHomes(session),
    )


class DatabaseHomeTransactions:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def provision_personal(self, user: Principal) -> NamespacePolicy:
        async with self._database.read_session() as session:
            home = await _lookup_user(session, user)
            if isinstance(home, PersonalHome):
                return home.policy
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            current = await _lookup_user(session, user)
            return (await _provision(session, user, current)).policy

    async def get_or_provision(self, caller: FilesystemCaller, resolver: FilesystemIdentityResolver) -> Node:
        async with self.authorized_home(caller, resolver) as (_, home, _):
            return home.node

    @asynccontextmanager
    async def authorized_home(
        self, caller: FilesystemCaller, resolver: FilesystemIdentityResolver,
    ) -> AsyncIterator[tuple[FilesystemIdentity, PersonalHome, ReadSession]]:
        try:
            async with (
                self._database.read_session() as session,
                authorized_identity(resolver, caller, SessionAccessReader(session)) as identity,
            ):
                home = await _lookup(session, identity)
                if isinstance(home, PersonalHome):
                    yield identity, home, session
                    return
            async with (
                storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as writer,
                authorized_identity(resolver, caller, SessionAccessReader(writer)) as identity,
            ):
                current = await _lookup(writer, identity)
                home = await _provision(writer, identity.actor, current)
                yield identity, home, writer
        except PersistenceDecodingError:
            raise PermissionDenied() from None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[HomeTransaction]:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            yield await _transaction(session)
