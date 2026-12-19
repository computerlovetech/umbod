from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import cast
from uuid import UUID, uuid4

from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, Field, Fields, Query, ReadSession,
    Table, TransactionMode, Unordered, UpsertCommand,
)

from umbod.proxies import Model

from .inventory_store import InventoryRows
from .pinned_source import PinnedRead, PinnedTargets, require_pinned_read
from .target_inventory import InventoryKind, TargetDeclaration
from .schema import ManagedTargetKey, TargetBindingGeneration


class StaleBindingRevision(Exception):
    pass


class UndeclaredBindingTarget(Exception):
    pass


@asynccontextmanager
async def locked_binding[Declaration: TargetDeclaration](
    database: Database, connector_id: UUID, expected_revision_id: UUID, target_id: str,
    kind: InventoryKind[Declaration], read_scope: Callable[[ReadSession, UUID], Awaitable[PinnedRead[PinnedTargets]]],
) -> AsyncIterator[tuple[DatabaseSession, ManagedTargetKey, Declaration]]:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        scope = require_pinned_read(await read_scope(session, connector_id))
        if scope.pin.revision.revision_id != expected_revision_id:
            raise StaleBindingRevision()
        declarations = {target.target_id: target for target in scope.targets.for_kind(kind).declarations}
        if target_id not in declarations:
            raise UndeclaredBindingTarget()
        yield session, ManagedTargetKey.for_revision(connector_id, expected_revision_id, target_id), declarations[target_id]


def _matches[Row: ManagedTargetKey](field: Field[Row, str], value: str) -> Equals[Row, object]:
    return cast(Equals[Row, object], Equals(field, value))


class _BoundTarget(Model):
    target_id: str


@dataclass(frozen=True)
class BindingRows[Row: ManagedTargetKey]:
    table: Table[Row, ManagedTargetKey]
    connector: Field[Row, str]
    revision: Field[Row, str]
    target: Field[Row, str]

    def matching(self, key: ManagedTargetKey) -> AllOf[Row]:
        return AllOf((
            _matches(self.connector, key.connector_id), _matches(self.revision, key.revision_id),
            _matches(self.target, key.target_id),
        ))

    async def find(self, session: ReadSession, key: ManagedTargetKey) -> Row | None:
        return await session.find_one(self.table, Query[Row, Row](self.matching(key), AllFields(), Unordered()))

    def _revision(self, connector_id: UUID, revision_id: UUID) -> AllOf[Row]:
        return AllOf((_matches(self.connector, str(connector_id)), _matches(self.revision, str(revision_id))))

    async def target_ids(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> frozenset[str]:
        projection = Fields(_BoundTarget, (cast(Field[Row, object], self.target),))
        rows = await session.find_many(self.table, Query(self._revision(connector_id, revision_id), projection, Unordered()))
        return frozenset(row.target_id for row in rows)

    async def for_revision(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> Sequence[Row]:
        return await session.find_many(self.table, Query(AllOf((
            _matches(self.connector, str(connector_id)), _matches(self.revision, str(revision_id)),
        )), AllFields(), Unordered()))

    async def clear(self, session: DatabaseSession, connector_id: str) -> None:
        await session.delete(self.table, DeleteQuery(_matches(self.connector, connector_id)))


@dataclass(frozen=True)
class TargetBindingStore[Credential: ManagedTargetKey]:
    declarations: InventoryRows
    generations: BindingRows[TargetBindingGeneration]
    credentials: BindingRows[Credential]
    conflict: type[Exception]

    async def generation(self, session: ReadSession, key: ManagedTargetKey) -> str:
        row = await self.generations.find(session, key)
        return row.generation if row else "initial"

    async def revision_generations(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> dict[str, str]:
        rows = await self.generations.for_revision(session, connector_id, revision_id)
        return {row.target_id: row.generation for row in rows}

    async def save(self, session: DatabaseSession, key: ManagedTargetKey, row: Credential, version: UUID) -> None:
        await session.upsert(self.credentials.table, UpsertCommand(key=key, row=row))
        await self._record_generation(session, key, version)

    async def remove(self, session: DatabaseSession, key: ManagedTargetKey) -> None:
        await session.delete(self.credentials.table, DeleteQuery(self.credentials.matching(key)))
        await self._record_generation(session, key, uuid4())

    async def _record_generation(self, session: DatabaseSession, key: ManagedTargetKey, version: UUID) -> None:
        row = TargetBindingGeneration(**key.model_dump(), generation=str(version))
        await session.upsert(self.generations.table, UpsertCommand(key=key, row=row))

    async def clear(self, session: DatabaseSession, connector_id: str) -> None:
        await self.credentials.clear(session, connector_id)
        await self.generations.clear(session, connector_id)
        await self.declarations.clear(session, connector_id)

    async def replace[Declaration: TargetDeclaration](
        self, session: DatabaseSession, connector_id: UUID, revision_id: UUID, targets: Sequence[Declaration],
        install: Callable[[ManagedTargetKey, Declaration], Awaitable[None]],
    ) -> None:
        await self.clear(session, str(connector_id))
        await self.declarations.insert(session, connector_id, revision_id, targets, self.conflict)
        for target in targets:
            await install(ManagedTargetKey.for_revision(connector_id, revision_id, target.target_id), target)
