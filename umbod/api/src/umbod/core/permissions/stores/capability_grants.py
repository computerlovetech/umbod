from typing import TypedDict, Unpack
from uuid import uuid4

from umbod.core.group_grants.models import GrantTarget
from umbod.core.permissions.domain import CapabilityPermissionUpdate
from umbod.core.persistence import AllOf, DatabaseSession, DeleteQuery, Equals, InsertCommand, UpsertCommand

from .reads import read_capability_revision, recipient_filter, revision_filter
from .schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_KEY,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_TABLE,
    CAPABILITY_REVISION_TABLE,
    CapabilityPermissionRecord,
    CapabilityRecipient,
    CapabilityRevisionRecord,
)


class _UpdateOptions(TypedDict, total=False):
    advance_on_noop: bool


async def apply_capability_updates(
    session: DatabaseSession,
    recipient: CapabilityRecipient,
    updates: tuple[CapabilityPermissionUpdate, ...],
    **options: Unpack[_UpdateOptions],
) -> int:
    revision = await read_capability_revision(session, recipient)
    changed = False
    for update in updates:
        changed |= await _apply_update(session, recipient, update)
    if changed or options.get("advance_on_noop", False):
        revision += 1
        row = CapabilityRevisionRecord(**recipient.model_dump(), revision=revision)
        await session.upsert(CAPABILITY_REVISION_TABLE, UpsertCommand(key=recipient, row=row))
    return revision


async def _apply_update(
    session: DatabaseSession, recipient: CapabilityRecipient, update: CapabilityPermissionUpdate,
) -> bool:
    ref = update.capability
    if update.permission_status == "enabled":
        row = CapabilityPermissionRecord(
            target_kind=recipient.target_kind,
            target_id=recipient.target_id,
            connector_id=ref.connector_id,
            capability_kind=ref.capability_kind,
            capability_key=ref.capability_key,
            grant_id=uuid4().hex,
        )
        return await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=row))
    predicate = AllOf((
        recipient_filter(recipient),
        Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, ref.connector_id),
        Equals(CAPABILITY_PERMISSION_KIND, ref.capability_kind),
        Equals(CAPABILITY_PERMISSION_KEY, ref.capability_key),
    ))
    return await session.delete(CAPABILITY_PERMISSION_TABLE, DeleteQuery(predicate)) > 0


async def delete_capability_grants_for_target(session: DatabaseSession, target: GrantTarget) -> None:
    recipient = CapabilityRecipient(target_kind=target.kind, target_id=target.target_id)
    await session.delete(CAPABILITY_PERMISSION_TABLE, DeleteQuery(recipient_filter(recipient)))
    await session.delete(CAPABILITY_REVISION_TABLE, DeleteQuery(revision_filter(recipient)))
