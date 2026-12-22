from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum, auto
from types import MappingProxyType
from typing import cast
from uuid import UUID, uuid4

from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Field, Fields, Query, ReadSession,
    PersistenceDecodingError, PersistenceOperationError, Table, TransactionMode, Unordered, UpsertCommand,
)

from umbod.proxies import Model

from ..queries import matches_text
from .catalog_models import StaleConfiguration
from .inventory_store import InventoryRows
from .pinned_source import PinnedRead, PinnedTargets, require_pinned_read
from .target_inventory import InventoryKind, TargetDeclaration
from .schema import ManagedTargetKey, TargetBindingGeneration


class StaleBindingRevision(Exception):
    pass


class UndeclaredBindingTarget(Exception):
    pass


class RemoveBinding(Enum):
    REMOVE = auto()


@dataclass(frozen=True, slots=True)
class PreparedBindingChange:
    generations: Mapping[str, str]
    removes: bool
    require: Callable[[ReadSession, UUID, PinnedTargets], Awaitable[None]]
    write: Callable[[DatabaseSession], Awaitable[None]]


type BindingChange = Callable[[ReadSession, UUID, PinnedTargets], Awaitable[PreparedBindingChange]]


def binding_changes[D: TargetDeclaration, C](
    kind: InventoryKind[D], changes: Mapping[str, C | RemoveBinding],
    save: Callable[[DatabaseSession, ManagedTargetKey, C, D], Awaitable[UUID]],
    remove: Callable[[DatabaseSession, ManagedTargetKey], Awaitable[None]],
    undeclared: Callable[[], Exception], expected_versions: Mapping[str, UUID],
    versions: Callable[[ReadSession, UUID, UUID], Awaitable[Mapping[str, UUID]]],
    generations: Callable[[ReadSession, UUID, UUID], Awaitable[dict[str, str]]],
    validate: Callable[[D, C], None],
) -> BindingChange:
    selected = deepcopy(dict(changes))
    expected = dict(expected_versions)

    async def inspect(session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> dict[str, str]:
        if not selected and not expected:
            return {}
        declarations = {target.target_id: target for target in scope.targets.for_kind(kind).declarations}
        if selected.keys() - declarations.keys():
            raise undeclared()
        for name, change in selected.items():
            if change is RemoveBinding.REMOVE:
                if name not in expected:
                    raise StaleConfiguration()
            else:
                validate(declarations[name], change)
        revision_id = scope.pin.revision.revision_id
        current = await versions(session, connector_id, revision_id)
        if expected != {name: current[name] for name in selected if name in current}:
            raise StaleConfiguration()
        markers = await generations(session, connector_id, revision_id)
        return {name: markers.get(name, "initial") for name in selected}

    async def prepare(session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> PreparedBindingChange:
        markers = await inspect(session, connector_id, scope)

        async def require(session: ReadSession, identifier: UUID, current: PinnedTargets) -> None:
            if identifier != connector_id or current != scope or await inspect(session, identifier, current) != markers:
                raise StaleConfiguration()

        async def write(session: DatabaseSession) -> None:
            declarations = {target.target_id: target for target in scope.targets.for_kind(kind).declarations}
            for name, change in selected.items():
                key = ManagedTargetKey.for_revision(connector_id, scope.pin.revision.revision_id, name)
                if change is RemoveBinding.REMOVE:
                    await remove(session, key)
                else:
                    await save(session, key, change, declarations[name])

        return PreparedBindingChange(MappingProxyType(markers), RemoveBinding.REMOVE in selected.values(), require, write)

    return prepare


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
            matches_text(self.connector, key.connector_id), matches_text(self.revision, key.revision_id),
            matches_text(self.target, key.target_id),
        ))

    async def find(self, session: ReadSession, key: ManagedTargetKey) -> Row | None:
        return await session.find_one(self.table, Query[Row, Row](self.matching(key), AllFields(), Unordered()))

    def _revision(self, connector_id: UUID, revision_id: UUID) -> AllOf[Row]:
        return AllOf((matches_text(self.connector, str(connector_id)), matches_text(self.revision, str(revision_id))))

    async def target_ids(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> frozenset[str]:
        projection = Fields(_BoundTarget, (cast(Field[Row, object], self.target),))
        rows = await session.find_many(self.table, Query(self._revision(connector_id, revision_id), projection, Unordered()))
        return frozenset(row.target_id for row in rows)

    async def for_revision(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> Sequence[Row]:
        return await session.find_many(self.table, Query(AllOf((
            matches_text(self.connector, str(connector_id)), matches_text(self.revision, str(revision_id)),
        )), AllFields(), Unordered()))

    async def clear(self, session: DatabaseSession, connector_id: str) -> None:
        await session.delete(self.table, DeleteQuery(matches_text(self.connector, connector_id)))


def _generation(row: TargetBindingGeneration) -> str:
    try:
        if str(UUID(row.generation)) != row.generation:
            raise ValueError()
    except ValueError:
        raise PersistenceDecodingError("binding", "generation", ValueError("Invalid binding generation")) from None
    return row.generation


@dataclass(frozen=True)
class TargetBindingStore[Credential: ManagedTargetKey]:
    declarations: InventoryRows
    generations: BindingRows[TargetBindingGeneration]
    credentials: BindingRows[Credential]
    conflict: type[Exception]

    async def generation(self, session: ReadSession, key: ManagedTargetKey) -> str:
        row = await self.generations.find(session, key)
        return _generation(row) if row else "initial"

    async def revision_generations(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> dict[str, str]:
        rows = await self.generations.for_revision(session, connector_id, revision_id)
        return {row.target_id: _generation(row) for row in rows}

    async def save(self, session: DatabaseSession, key: ManagedTargetKey, row: Credential, version: UUID) -> None:
        await session.upsert(self.credentials.table, UpsertCommand(key=key, row=row))
        await self._record_generation(session, key, version)

    async def remove(self, session: DatabaseSession, key: ManagedTargetKey) -> None:
        if await session.delete(self.credentials.table, DeleteQuery(self.credentials.matching(key))) != 1:
            raise PersistenceOperationError("Unexpected binding removal count")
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
