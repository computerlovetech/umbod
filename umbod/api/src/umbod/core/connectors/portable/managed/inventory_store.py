from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from umbod.core.persistence import (
    AllFields, AllOf, DatabaseSession, DeleteQuery, Equals, Field, InsertCommand, PersistenceDecodingError,
    Query, ReadSession, Table, Unordered,
)

from .catalog_models import ManagedToolInventory, ManagedToolInventoryAvailable
from .http_inventory import HTTP_INVENTORY, HttpCatalogEvidence
from .inventory_registry import MANAGED_TARGETS
from .schema import (
    HTTP_TARGET_CONNECTOR_ID, HTTP_TARGET_REVISION_ID, MANAGED_HTTP_TARGET_TABLE, ManagedTargetKey, ManagedTargetRow,
)
from .target_inventory import InventoryKind, TargetDeclaration, TargetEvidence, TargetGroup, TargetInventory


@dataclass(frozen=True, slots=True)
class InventoryRows:
    key: InventoryKind[Any]
    table: Table[ManagedTargetRow, ManagedTargetKey]
    connector: Field[ManagedTargetRow, str]
    revision: Field[ManagedTargetRow, str]
    empty: TargetEvidence

    async def insert(
        self, session: DatabaseSession, connector_id: UUID, revision_id: UUID, targets: Sequence[TargetDeclaration],
        conflict: type[Exception],
    ) -> None:
        for target in targets:
            row = ManagedTargetRow(
                connector_id=str(connector_id), revision_id=str(revision_id),
                target_id=target.target_id, description=target.description,
            )
            if not await session.insert(self.table, InsertCommand(row=row)):
                raise conflict()

    async def clear(self, session: DatabaseSession, connector_id: str) -> None:
        condition = cast(Equals[ManagedTargetRow, object], Equals(self.connector, connector_id))
        await session.delete(self.table, DeleteQuery(condition))

    async def read(
        self, session: ReadSession, connector_id: UUID, revision_id: UUID, inventory: ManagedToolInventory,
    ) -> TargetGroup[Any]:
        rows = await session.find_many(
            self.table,
            Query[ManagedTargetRow, ManagedTargetRow](AllOf((
                cast(Equals[ManagedTargetRow, object], Equals(self.connector, str(connector_id))),
                cast(Equals[ManagedTargetRow, object], Equals(self.revision, str(revision_id))),
            )), AllFields(), Unordered()),
        )
        descriptions = {row.target_id: row.description for row in rows}
        try:
            if len(descriptions) != len(rows):
                raise ValueError("Duplicate stored target")
            if isinstance(inventory, ManagedToolInventoryAvailable):
                return inventory.restore(self.key, descriptions)
            return self.empty.restore(descriptions)
        except ValueError:
            failure = PersistenceDecodingError(self.table.name, "target", ValueError("Invalid stored target"))
        raise failure from None


HTTP_ROWS = InventoryRows(
    HTTP_INVENTORY, MANAGED_HTTP_TARGET_TABLE, HTTP_TARGET_CONNECTOR_ID, HTTP_TARGET_REVISION_ID,
    HttpCatalogEvidence("", {}, {}),
)
INVENTORY_ROWS = (HTTP_ROWS,)

if {rows.key for rows in INVENTORY_ROWS} != set(MANAGED_TARGETS.kinds) or len(INVENTORY_ROWS) != len(MANAGED_TARGETS.kinds):
    raise ValueError("Missing or duplicate managed inventory storage")


async def insert_target_inventory(
    session: DatabaseSession, connector_id: UUID, revision_id: UUID, inventory: TargetInventory, conflict: type[Exception],
) -> None:
    MANAGED_TARGETS.require_complete(inventory)
    for rows in INVENTORY_ROWS:
        await rows.insert(session, connector_id, revision_id, inventory.for_kind(rows.key).declarations, conflict)


async def read_target_inventory(
    session: ReadSession, connector_id: UUID, revision_id: UUID, inventory: ManagedToolInventory,
) -> TargetInventory:
    groups = [await rows.read(session, connector_id, revision_id, inventory) for rows in INVENTORY_ROWS]
    result = TargetInventory(tuple(groups))
    MANAGED_TARGETS.require_complete(result)
    return result
