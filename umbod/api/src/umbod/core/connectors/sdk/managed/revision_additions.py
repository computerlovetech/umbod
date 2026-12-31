from uuid import UUID

from messaging.events import McpGroupPermissionChanged

from umbod.core.activation.domain import ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.service import get_status_in_session, set_statuses_in_session
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID, CAPABILITY_RECIPIENT_PROJECTION, CapabilityRecipient,
    CAPABILITY_PERMISSION_KEY, CAPABILITY_PERMISSION_KIND, CAPABILITY_PERMISSION_TABLE,
)
from umbod.core.persistence import AllOf, DatabaseSession, Equals, Query, Unordered


async def clear_added_access(
    session: DatabaseSession, connector_id: UUID, additions: frozenset[tuple[CapabilityKind, str]],
) -> None:
    identifier = sdk_permission_id(connector_id)
    revocations: dict[CapabilityRecipient, list[CapabilityPermissionUpdate]] = {}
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
        recipients = await session.find_many(
            CAPABILITY_PERMISSION_TABLE, Query(predicate, CAPABILITY_RECIPIENT_PROJECTION, Unordered()),
        )
        update = CapabilityPermissionUpdate(ConnectorCapabilityRef(identifier, kind, key), "disabled")
        for recipient in recipients:
            revocations.setdefault(recipient, []).append(update)
    for recipient, updates in revocations.items():
        await apply_capability_updates(session, recipient, tuple(updates))
        if recipient.target_kind != "group":
            continue
        for update in updates:
            kind, key = update.capability.capability_kind, update.capability.capability_key
            await append_event_in_session(session, McpGroupPermissionChanged(
                group_id=recipient.target_id, action="revoke", target_kind=kind, connector_id=identifier,
                capability_kind=kind, capability_key=key, operation_name=key if kind == "tool" else None,
            ).to_messaging_event())
