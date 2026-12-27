from uuid import UUID

from messaging.events import McpGroupPermissionChanged

from umbod.core.activation.domain import ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.service import get_status_in_session, set_statuses_in_session
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID, CAPABILITY_PERMISSION_GROUP_ID_PROJECTION,
    CAPABILITY_PERMISSION_KEY, CAPABILITY_PERMISSION_KIND, CAPABILITY_PERMISSION_TABLE,
)
from umbod.core.persistence import AllOf, DatabaseSession, DeleteQuery, Equals, Query, Unordered


async def clear_added_access(
    session: DatabaseSession, connector_id: UUID, additions: frozenset[tuple[CapabilityKind, str]],
) -> None:
    identifier = sdk_permission_id(connector_id)
    for kind, key in sorted(additions):
        ref = CapabilityRef("sdk", identifier, kind, key)
        if await get_status_in_session(session, ref) is ActivationStatus.ENABLED:
            await set_statuses_in_session(
                session, (CapabilityActivationState(ref, ActivationStatus.DISABLED),), publish_tool_events=True,
            )
        predicate = AllOf((
            Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, identifier),
            Equals(CAPABILITY_PERMISSION_KIND, kind),
            Equals(CAPABILITY_PERMISSION_KEY, key),
        ))
        groups = await session.find_many(
            CAPABILITY_PERMISSION_TABLE, Query(predicate, CAPABILITY_PERMISSION_GROUP_ID_PROJECTION, Unordered()),
        )
        if groups:
            await session.delete(CAPABILITY_PERMISSION_TABLE, DeleteQuery(predicate))
        for group in groups:
            await append_event_in_session(session, McpGroupPermissionChanged(
                group_id=group.group_id, action="revoke", target_kind=kind, connector_id=identifier,
                capability_kind=kind, capability_key=key, operation_name=key if kind == "tool" else None,
            ).to_messaging_event())
