from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.persistence import Database, ReadSession
from umbod.proxies import Model

from .pinned_source import PinnedRead, PinnedTargets, require_pinned_read
from .ports import ManagedCatalogUnavailable
from .target_inventory import InventoryKind, InventoryRegistry


class MissingBinding(Model):
    status: Literal["missing"]


@dataclass(frozen=True, slots=True)
class SavedBinding[Metadata: Model]:
    status: Literal["available", "unavailable"]
    version: UUID
    metadata: Metadata


@dataclass(frozen=True, slots=True)
class BindingGroup[Metadata: Model]:
    ready: bool
    bindings: Mapping[str, MissingBinding | SavedBinding[Metadata]]


@dataclass(frozen=True, slots=True)
class BindingInventory[Metadata: Model]:
    active_revision_id: UUID
    ready: bool
    bindings: Mapping[TargetRef, MissingBinding | SavedBinding[Metadata]]


@dataclass(frozen=True, slots=True)
class BindingSelection:
    connector_id: UUID
    active_revision_id: UUID
    target: TargetRef
    version: UUID


class Removal(Enum):
    CHANGED = "changed"
    DELETED = "deleted"
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True, slots=True)
class BindingStrategy[Metadata: Model]:
    key: InventoryKind[Any]
    read: Callable[[ReadSession, UUID, PinnedTargets], Awaitable[BindingGroup[Metadata]]]
    remove: Callable[[BindingSelection], Awaitable[Removal]]
    consequence: str


class BindingManagement[Metadata: Model]:
    def __init__(
        self, database: Database, inventory: InventoryRegistry,
        find: Callable[[ReadSession, UUID], Awaitable[PinnedRead[PinnedTargets]]], *strategies: BindingStrategy[Metadata],
    ) -> None:
        if not strategies or len(strategies) != len(inventory.kinds) or {s.key for s in strategies} != set(inventory.kinds):
            raise ValueError("Incomplete portable binding management")
        self._database = database
        self._find = find
        self._inventory = inventory
        self._strategies: dict[TargetKindId, BindingStrategy[Metadata]] = {s.key.kind: s for s in strategies}

    async def inspect(self, connector_id: UUID) -> BindingInventory[Metadata]:
        async with self._database.read_session() as session:
            scope = require_pinned_read(await self._find(session, connector_id))
            return await self.inspect_in_session(session, connector_id, scope)

    async def inspect_in_session(
        self, session: ReadSession, connector_id: UUID, scope: PinnedTargets,
    ) -> BindingInventory[Metadata]:
        self._inventory.require_complete(scope.targets)
        bindings: dict[TargetRef, MissingBinding | SavedBinding[Metadata]] = {}
        ready = True
        for group in scope.targets.groups:
            result = await self._strategies[group.key.kind].read(session, connector_id, scope)
            if result.bindings.keys() != {item.target_id for item in group.declarations}:
                raise ManagedCatalogUnavailable()
            ready = ready and result.ready
            for item in group.declarations:
                bindings[TargetRef(group.key.kind, item.target_id)] = result.bindings[item.target_id]
        return BindingInventory(scope.pin.revision.revision_id, ready, bindings)

    async def prepare(self, selection: BindingSelection) -> str | Removal:
        inventory = await self.inspect(selection.connector_id)
        saved = inventory.bindings.get(selection.target)
        if inventory.active_revision_id != selection.active_revision_id or not isinstance(saved, SavedBinding) or saved.version != selection.version:
            return Removal.CHANGED
        return self._strategies[selection.target.kind].consequence

    async def delete(self, selection: BindingSelection) -> Removal:
        strategy = self._strategies.get(selection.target.kind)
        if strategy is None:
            return Removal.CHANGED
        return await strategy.remove(selection)
