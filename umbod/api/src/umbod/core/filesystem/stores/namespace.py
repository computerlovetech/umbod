from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from itertools import batched
from typing import Literal, Self
from uuid import uuid4

from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    ReadSession,
    DeleteQuery,
    Equals,
    InsertCommand,
    OneOf,
    Query,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from ..errors import RootMutation, InvalidMove, MissingNode, NameCollision, RevisionConflict, StorageFailure, WrongNodeKind
from ..authorization.discovery import AuthorizationNode
from ..events.models import Change, ChangeKind, NoEvidence, RemovalEvidence
from ..events.removal import RemovalLineage
from ..models import ContentRef, Node, NodeId, NodeKind, NodeMetadata, NodeUpdate, RootParent
from ..namespace import (
    ROOT_ID,
    initial_root,
    new_node,
    require_directory,
    updated_node,
    updated_metadata,
    updated_details,
    validate_name,
)
from .schema import (
    NODE_ID, NODE_KEY_PROJECTION, NODE_NAME, NODE_PARENT, NODE_TABLE, NodeKey, NodeRecord,
)
from .access_control import SessionAccessReader
from .events import append_change
from .session import storage_session
from .discovery_events import append_discovery_changed


def node_record(node: Node) -> NodeRecord:
    return NodeRecord(
        node_id=str(node.id),
        parent_id="" if isinstance(node.parent_id, RootParent) else str(node.parent_id),
        name=node.name,
        revision=node.revision,
        payload=node.model_copy(deep=True),
    )


class DatabaseNamespace:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def _initialize_root(self, session: DatabaseSession) -> None:
        await SessionNamespace(session).initialize_root()

    @asynccontextmanager
    async def _read_session(self) -> AsyncIterator[DatabaseSession]:
        async with storage_session(self._database, TransactionMode.READ_WRITE) as session:
            if await SessionNodeReader(session).root_exists():
                yield session
                return
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await self._initialize_root(session)
            yield session

    async def get_root(self) -> Node:
        return await self.get_node(ROOT_ID)

    async def get_node(self, node_id: NodeId) -> Node:
        async with self._read_session() as session:
            return await SessionNamespace(session).get_node(node_id)

    async def list_children(self, parent_id: NodeId) -> list[Node]:
        async with self._read_session() as session:
            return await SessionNamespace(session).list_children(parent_id)

    async def create_node(
        self, parent_id: NodeId, name: str, kind: NodeKind, metadata: NodeMetadata
    ) -> Node:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await self._initialize_root(session)
            return await SessionNamespace(session).create_node(parent_id, name, kind, metadata)

    async def update_node(
        self, node_id: NodeId, *, content: ContentRef, expected_revision: int
    ) -> Node:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await self._initialize_root(session)
            return await SessionNamespace(session).update_node(
                node_id, content=content, expected_revision=expected_revision
            )

    async def update_metadata(
        self, node_id: NodeId, *, metadata: NodeMetadata, expected_revision: int,
    ) -> Node:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await self._initialize_root(session)
            return await SessionNamespace(session).update_metadata(
                node_id, metadata=metadata, expected_revision=expected_revision,
            )

    async def update_details(
        self, node_id: NodeId, *, details: NodeUpdate, expected_revision: int,
    ) -> Node:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await self._initialize_root(session)
            return await SessionNamespace(session).update_details(
                node_id, details=details, expected_revision=expected_revision,
            )

    async def delete_node(self, node_id: NodeId, *, expected_revision: int) -> None:
        async with storage_session(self._database, TransactionMode.SERIALIZED_WRITE) as session:
            await SessionNamespace(session).delete_node(node_id, expected_revision=expected_revision)


async def read_nodes(session: ReadSession, ids: set[NodeId]) -> dict[NodeId, Node]:
    nodes: dict[NodeId, Node] = {}
    for batch in batched(sorted(map(str, ids)), 200):
        records = await session.find_many(
            NODE_TABLE, Query(OneOf(NODE_ID, batch), AllFields(), Unordered()),
        )
        nodes.update((row.payload.id, row.payload) for row in records)
    if nodes.keys() != ids:
        raise MissingNode("Incomplete filesystem node batch")
    return nodes


class SessionNodeReader:
    def __init__(self, session: ReadSession) -> None:
        self._reader = session

    async def root_exists(self) -> bool:
        root = await self._reader.find_one(
            NODE_TABLE,
            Query(
                filter=Equals(NODE_ID, str(ROOT_ID)),
                projection=NODE_KEY_PROJECTION,
                ordering=Unordered(),
            ),
        )
        return root is not None

    async def list_children(self, parent_id: NodeId) -> list[Node]:
        require_directory(await self.get_node(parent_id))
        records = await self._reader.find_many(
            NODE_TABLE,
            Query(
                filter=Equals(NODE_PARENT, str(parent_id)),
                projection=AllFields(),
                ordering=Unordered(),
            ),
        )
        return sorted(
            (record.payload.model_copy(deep=True) for record in records),
            key=lambda node: node.name,
        )

    async def get_node(self, node_id: NodeId) -> Node:
        record = await self._reader.find_one(
            NODE_TABLE,
            Query(filter=Equals(NODE_ID, str(node_id)), projection=AllFields(), ordering=Unordered()),
        )
        if record is None:
            raise MissingNode(str(node_id))
        return record.payload.model_copy(deep=True)


class _Unmanaged:
    pass


_UNMANAGED = _Unmanaged()


async def _file_change(session: DatabaseSession, node: Node, kind: ChangeKind) -> None:
    await append_change(session, Change(
        sequence=0, event_id=uuid4(), occurred_at=node.updated_at,
        kind=kind, node_id=node.id, revision=node.revision,
        child_id=None, namespace_root_id=None,
    ))


async def _removal_evidence(
    session: DatabaseSession, node: Node, root: NodeId | _Unmanaged, *, deleted: bool,
) -> RemovalEvidence | NoEvidence:
    if isinstance(root, _Unmanaged):
        return NoEvidence()
    policies = await SessionAccessReader(session).list_namespace_policies()
    for policy in policies:
        if policy.root_node_id == root:
            child = AuthorizationNode(node_id=node.id, kind=node.kind, parent_id=node.parent_id)
            before = await RemovalLineage(session, SessionNodeReader(session)).snapshot(child, policy, surviving=False)
            return RemovalEvidence(deleted=deleted, before=before)
    return NoEvidence()


async def _child_change(
    session: DatabaseSession, node: Node, root: NodeId | _Unmanaged, action: Literal["entry", "move_out", "delete"],
) -> None:
    if isinstance(node.parent_id, RootParent):
        raise RootMutation()
    kind = ChangeKind.CHILD_CREATED if action == "entry" else ChangeKind.CHILD_REMOVED
    removal = NoEvidence() if action == "entry" else await _removal_evidence(session, node, root, deleted=action == "delete")
    await append_change(session, Change(
        sequence=0, event_id=uuid4(), occurred_at=datetime.now(timezone.utc),
        kind=kind, node_id=node.parent_id, revision=None,
        child_id=node.id, removal=removal, namespace_root_id=None if isinstance(root, _Unmanaged) else root,
    ))


async def _save_details(session: DatabaseSession, previous: Node, node: Node) -> None:
    await session.upsert(
        NODE_TABLE, UpsertCommand(key=NodeKey(node_id=str(node.id)), row=node_record(node)),
    )
    if node.kind == NodeKind.FILE and (
        node.metadata != previous.metadata
        or node.name != previous.name
        or node.parent_id != previous.parent_id
    ):
        await _file_change(session, node, ChangeKind.METADATA_CHANGED)


async def _named_child(session: ReadSession, parent_id: NodeId, name: str) -> NodeRecord | None:
    return await session.find_one(
        NODE_TABLE,
        Query(
            filter=AllOf((Equals(NODE_PARENT, str(parent_id)), Equals(NODE_NAME, name))),
            projection=AllFields(),
            ordering=Unordered(),
        ),
    )


class SessionNamespace(SessionNodeReader):
    def __init__(self, session: DatabaseSession) -> None:
        super().__init__(session)
        self._session = session
        self._provisioning = False
        self._new_files: set[NodeId] = set()

    @classmethod
    def provisioning(cls, session: DatabaseSession) -> Self:
        namespace = cls(session)
        namespace._provisioning = True
        return namespace

    async def update_metadata(
        self, node_id: NodeId, *, metadata: NodeMetadata, expected_revision: int,
    ) -> Node:
        previous = await self.get_node(node_id)
        node = updated_metadata(previous, metadata, expected_revision)
        await _save_details(self._session, previous, node)
        return node.model_copy(deep=True)

    async def update_details(
        self, node_id: NodeId, *, details: NodeUpdate, expected_revision: int,
    ) -> Node:
        previous = await self.get_node(node_id)
        node = updated_details(previous, details, expected_revision)
        if node.name == previous.name and node.parent_id == previous.parent_id:
            await _save_details(self._session, previous, node)
        else:
            source_namespace = await self._managed_root(node_id)
            if source_namespace == node_id:
                raise RootMutation()
            if node.parent_id != previous.parent_id and source_namespace != await self._managed_root(node.parent_id):
                raise InvalidMove()
            if isinstance(node.parent_id, RootParent):
                raise InvalidMove()
            await self._validate_destination(node_id, node.parent_id)
            existing = await _named_child(self._session, node.parent_id, node.name)
            if existing is not None and existing.payload.id != node_id:
                raise NameCollision(node.name)
            if node.parent_id != previous.parent_id:
                await _child_change(self._session, previous, source_namespace, "move_out")
            await _save_details(self._session, previous, node)
            if node.parent_id != previous.parent_id:
                await _child_change(self._session, node, source_namespace, "entry")
            await append_discovery_changed(self._session)
        return node.model_copy(deep=True)

    async def _managed_root(self, node_id: NodeId | RootParent) -> NodeId | _Unmanaged:
        from .namespaces import NAMESPACE_ROOT, NAMESPACE_TABLE

        visited: set[NodeId] = set()
        while not isinstance(node_id, RootParent) and node_id not in visited:
            record = await self._session.find_one(
                NAMESPACE_TABLE,
                Query(Equals(NAMESPACE_ROOT, str(node_id)), AllFields(), Unordered()),
            )
            if record is not None:
                return node_id
            visited.add(node_id)
            node_id = (await self.get_node(node_id)).parent_id
        return _UNMANAGED

    async def _validate_destination(self, node_id: NodeId, parent_id: NodeId) -> None:
        parent = require_directory(await self.get_node(parent_id))
        visited: set[NodeId] = set()
        while True:
            if parent.id == node_id:
                raise InvalidMove()
            if parent.id in visited:
                raise StorageFailure("Invalid filesystem hierarchy")
            visited.add(parent.id)
            if parent.id == ROOT_ID:
                if not isinstance(parent.parent_id, RootParent) or parent.name != "":
                    raise StorageFailure("Invalid filesystem root")
                return
            if isinstance(parent.parent_id, RootParent):
                raise StorageFailure("Invalid filesystem hierarchy")
            try:
                parent = await self.get_node(parent.parent_id)
            except MissingNode:
                raise StorageFailure("Invalid filesystem hierarchy") from None
            if parent.kind != NodeKind.DIRECTORY:
                raise StorageFailure("Invalid filesystem hierarchy")

    async def delete_node(self, node_id: NodeId, *, expected_revision: int) -> None:
        node = await self.get_node(node_id)
        if node.kind != NodeKind.FILE:
            raise WrongNodeKind(str(node_id))
        if node.revision != expected_revision:
            raise RevisionConflict(str(node_id))
        root = await self._managed_root(node_id)
        await _child_change(self._session, node, root, "delete")
        await self._session.delete(NODE_TABLE, DeleteQuery(filter=Equals(NODE_ID, str(node_id))))
        await append_discovery_changed(self._session)

    async def initialize_root(self) -> None:
        if not await self.root_exists():
            await self._session.insert(NODE_TABLE, InsertCommand(row=node_record(initial_root())))
            await append_discovery_changed(self._session)

    async def get_root(self) -> Node:
        return await self.get_node(ROOT_ID)

    async def create_node(
        self,
        parent_id: NodeId,
        name: str,
        kind: NodeKind,
        metadata: NodeMetadata,
    ) -> Node:
        require_directory(await self.get_node(parent_id))
        validate_name(name)
        existing = await _named_child(self._session, parent_id, name)
        if existing is not None:
            raise NameCollision(name)
        node = new_node(parent_id, name, kind, metadata)
        if not await self._session.insert(
            NODE_TABLE, InsertCommand(row=node_record(node))
        ):
            raise NameCollision(name)
        if not self._provisioning:
            await _child_change(self._session, node, await self._managed_root(parent_id), "entry")
        if kind == NodeKind.FILE:
            self._new_files.add(node.id)
        await append_discovery_changed(self._session)
        return node.model_copy(deep=True)

    async def update_node(
        self,
        node_id: NodeId,
        *,
        content: ContentRef,
        expected_revision: int,
    ) -> Node:
        node = updated_node(
            await self.get_node(node_id), content, expected_revision
        )
        await self._session.upsert(
            NODE_TABLE,
            UpsertCommand(key=NodeKey(node_id=str(node_id)), row=node_record(node)),
        )
        if node_id in self._new_files:
            self._new_files.remove(node_id)
        else:
            await _file_change(self._session, node, ChangeKind.CONTENT_CHANGED)
        return node.model_copy(deep=True)
