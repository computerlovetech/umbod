from dataclasses import dataclass
from typing import Protocol

from umbod.core.groups.models import GroupCatalogueEntry, GroupInstance, GroupInstanceId
from umbod.core.groups.ports import GroupInstanceLookup
from umbod.core.persistence import Database, ReadSession
from umbod.core.persistence.plan import ManyRead, ReadPlanOperations
from umbod.core.persistence.query import AllFields, Equals, NoFilter, OneOf, Query, Unordered

from .schema import (
    GROUP_ID,
    GROUP_ID_PROJECTION,
    GROUP_INSTANCE_ID,
    GROUP_INSTANCE_PROJECTION,
    GROUP_LABEL_PROJECTION,
    GROUP_TABLE,
    GroupIdResult,
)


_GROUP_IDS = Query(
    filter=NoFilter(), projection=GROUP_ID_PROJECTION, ordering=Unordered()
)


def plan_group_inventory_read(plan: ReadPlanOperations) -> ManyRead[GroupIdResult]:
    return plan.find_many(GROUP_TABLE, _GROUP_IDS)


async def read_group_catalogue(session: ReadSession) -> tuple[GroupCatalogueEntry, ...]:
    rows = await session.find_many(GROUP_TABLE, Query(NoFilter(), AllFields(), Unordered()))
    return tuple(sorted(rows, key=lambda row: row.group_id))


async def read_registered_group_ids(session: ReadSession) -> frozenset[str]:
    records = await session.find_many(GROUP_TABLE, _GROUP_IDS)
    return frozenset(record.group_id for record in records)


async def read_group_labels(
    session: ReadSession, group_ids: tuple[str, ...]
) -> dict[str, str]:
    rows = await session.find_many(
        GROUP_TABLE, Query(OneOf(GROUP_ID, group_ids), GROUP_LABEL_PROJECTION, Unordered())
    )
    return {row.group_id: row.label for row in rows}


async def read_group_instance(session: ReadSession, group_id: str) -> GroupInstance | None:
    return await session.find_one(
        GROUP_TABLE, Query(Equals(GROUP_ID, group_id), GROUP_INSTANCE_PROJECTION, Unordered())
    )


async def read_group_by_instance_id(
    session: ReadSession, instance_id: GroupInstanceId
) -> GroupInstance | None:
    return await session.find_one(
        GROUP_TABLE,
        Query(Equals(GROUP_INSTANCE_ID, instance_id), GROUP_INSTANCE_PROJECTION, Unordered()),
    )


class RegisteredGroupRead(Protocol):
    @property
    def session(self) -> ReadSession: ...

    @property
    def group(self) -> GroupInstance: ...

    async def resolve_instance(self, instance_id: GroupInstanceId) -> GroupInstance | None: ...


@dataclass(frozen=True, slots=True)
class _RegisteredGroupRead:
    session: ReadSession
    group: GroupInstance

    async def resolve_instance(self, instance_id: GroupInstanceId) -> GroupInstance | None:
        return self.group if self.group.instance_id == instance_id else None


async def bind_registered_group_read(session: ReadSession, group_id: str) -> RegisteredGroupRead | None:
    group = await read_group_instance(session, group_id)
    if group is None:
        return None
    return _RegisteredGroupRead(session, group)


class DatabaseGroupInstanceLookup(GroupInstanceLookup):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def find_group_instance(self, group_id: str) -> GroupInstance | None:
        async with self._database.read_session() as session:
            return await read_group_instance(session, group_id)
