from typing import cast

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet, _capability_sort_key
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_TARGET_KIND,
    CAPABILITY_PERMISSION_TARGET_ID,
    CAPABILITY_REVISION_TABLE,
    CAPABILITY_REVISION_TARGET_ID,
    CAPABILITY_REVISION_TARGET_KIND,
    CapabilityRevisionRecord,
    CapabilityRecipient,
    CAPABILITY_PERMISSION_KEY,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_CAPABILITY_PROJECTION,
    CONNECTOR_ID_PROJECTION,
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID,
    CONNECTOR_PERMISSION_TABLE,
    CapabilityPermissionRecord,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence.plan import ManyRead, ReadPlanOperations
from umbod.core.persistence.ports import ReadSession
from umbod.core.persistence.query import AllFields, AllOf, Equals, OneOf, OrderBy, PersistenceDecodingError, Query, Unordered

PERMISSION_READ_BATCH_SIZE = 200


def recipient_filter(recipient: CapabilityRecipient) -> AllOf[CapabilityPermissionRecord]:
    return AllOf((
        Equals(CAPABILITY_PERMISSION_TARGET_KIND, recipient.target_kind),
        Equals(CAPABILITY_PERMISSION_TARGET_ID, recipient.target_id),
    ))


def group_ids_filter(group_ids: tuple[str, ...]) -> AllOf[CapabilityPermissionRecord]:
    return AllOf((
        Equals(CAPABILITY_PERMISSION_TARGET_KIND, "group"),
        OneOf(CAPABILITY_PERMISSION_TARGET_ID, group_ids),
    ))


def revision_filter(recipient: CapabilityRecipient) -> AllOf[CapabilityRevisionRecord]:
    return AllOf((
        Equals(CAPABILITY_REVISION_TARGET_KIND, recipient.target_kind),
        Equals(CAPABILITY_REVISION_TARGET_ID, recipient.target_id),
    ))


_CAPABILITY_ORDER = OrderBy((
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_KEY,
))


async def read_capability_rows(
    session: ReadSession, recipient: CapabilityRecipient,
) -> tuple[CapabilityPermissionRecord, ...]:
    return tuple(await session.find_many(
        CAPABILITY_PERMISSION_TABLE,
        Query(recipient_filter(recipient), AllFields(), _CAPABILITY_ORDER),
    ))


async def read_capability_revision(session: ReadSession, recipient: CapabilityRecipient) -> int:
    row = await session.find_one(
        CAPABILITY_REVISION_TABLE, Query(revision_filter(recipient), AllFields(), Unordered()),
    )
    return row.revision if row else 0


async def read_connector_ids(
    session: ReadSession,
    group_id: str,
) -> tuple[str, ...]:
    rows = await session.find_many(
        CONNECTOR_PERMISSION_TABLE,
        Query(
            filter=Equals(CONNECTOR_PERMISSION_GROUP_ID, group_id),
            projection=CONNECTOR_ID_PROJECTION,
            ordering=OrderBy((CONNECTOR_PERMISSION_CONNECTOR_ID,)),
        ),
    )
    return tuple(row.connector_id for row in rows)


async def read_connector_capabilities(
    session: ReadSession,
    group_id: str,
) -> tuple[ConnectorCapabilityRef, ...]:
    rows = await session.find_many(
        CAPABILITY_PERMISSION_TABLE,
        Query(
            filter=recipient_filter(CapabilityRecipient(target_kind="group", target_id=group_id)),
            projection=CONNECTOR_CAPABILITY_PROJECTION,
            ordering=_CAPABILITY_ORDER,
        ),
    )
    return tuple(
        ConnectorCapabilityRef(
            connector_id=row.connector_id,
            capability_kind=_capability_kind(row.capability_kind),
            capability_key=row.capability_key,
        )
        for row in rows
    )


def plan_connector_permission_reads(
    plan: ReadPlanOperations, group_ids: tuple[str, ...]
) -> tuple[ManyRead[GroupConnectorPermissionRecord], ...]:
    identifiers = tuple(sorted(set(group_ids)))
    return tuple(
        plan.find_many(
            CONNECTOR_PERMISSION_TABLE,
            Query(
                filter=OneOf(CONNECTOR_PERMISSION_GROUP_ID, identifiers[start:start + PERMISSION_READ_BATCH_SIZE]),
                projection=AllFields[GroupConnectorPermissionRecord](),
                ordering=Unordered(),
            ),
        )
        for start in range(0, len(identifiers), PERMISSION_READ_BATCH_SIZE)
    )


def plan_capability_permission_reads(
    plan: ReadPlanOperations, group_ids: tuple[str, ...]
) -> tuple[ManyRead[CapabilityPermissionRecord], ...]:
    identifiers = tuple(sorted(set(group_ids)))
    return tuple(
        plan.find_many(
            CAPABILITY_PERMISSION_TABLE,
            Query(
                filter=group_ids_filter(identifiers[start:start + PERMISSION_READ_BATCH_SIZE]),
                projection=AllFields[CapabilityPermissionRecord](),
                ordering=Unordered(),
            ),
        )
        for start in range(0, len(identifiers), PERMISSION_READ_BATCH_SIZE)
    )


class PermissionReadState:
    def __init__(
        self,
        connector_rows: tuple[GroupConnectorPermissionRecord, ...],
        capability_rows: tuple[CapabilityPermissionRecord, ...],
    ) -> None:
        connectors: dict[str, set[str]] = {}
        capabilities: dict[str, set[ConnectorCapabilityRef]] = {}
        for connector_row in connector_rows:
            connectors.setdefault(connector_row.group_id, set()).add(connector_row.connector_id)
        for row in capability_rows:
            if row.target_kind != "group":
                continue
            capabilities.setdefault(row.target_id, set()).add(ConnectorCapabilityRef(
                row.connector_id, _capability_kind(row.capability_kind), row.capability_key,
            ))
        self._permissions = {
            group_id: GroupPermissionSet(
                group_id=group_id,
                connector_ids=tuple(sorted(connectors.get(group_id, ()))),
                capabilities=tuple(sorted(capabilities.get(group_id, ()), key=_capability_sort_key)),
            )
            for group_id in connectors.keys() | capabilities.keys()
        }

    async def list_group_permissions(self, group_id: str) -> GroupPermissionSet:
        return self.for_group(group_id)

    def for_group(self, group_id: str) -> GroupPermissionSet:
        return self._permissions.get(group_id) or GroupPermissionSet(group_id, (), ())


def _capability_kind(value: str) -> CapabilityKind:
    if value not in {"tool", "prompt", "resource", "resource_template"}:
        raise PersistenceDecodingError(
            CAPABILITY_PERMISSION_TABLE.name,
            CAPABILITY_PERMISSION_KIND.name,
            ValueError(f"Unsupported capability kind: {value}"),
        )
    return cast(CapabilityKind, value)
