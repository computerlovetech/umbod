from uuid import UUID

from umbod.core.activation.stores.schema import (
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID,
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND,
    CAPABILITY_ACTIVATION_STATE_TABLE,
)
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.stores.schema import CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.system_settings.target_exposure import remove_connector_target_exposures
from umbod.core.invocation.policy_store import delete_connector_invocation_policies
from umbod.core.permissions.stores.connector_grants import has_connector_grants
from umbod.core.persistence import (
    AllOf,
    DatabaseSession,
    DeleteQuery,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_TABLE

from ..installed.models import InstalledOriginUnavailable, McpOrigin
from ..installed.queries import connector_origin
from .binding_registry import BINDING_STORES
from .pinned_source import read_managed_connector
from .ports import ManagedConnectorDeletionResult, ManagedConnectorDeletionUnconfirmed
from .readiness_store import emit_discovery_change
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    CONFIGURATION_CONNECTOR_ID,
    CONFIGURATION_GENERATION_CONNECTOR,
    CONFIGURATION_GENERATIONS,
    CONFIGURATION_REJECTION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_INVENTORY_CONNECTOR_ID,
    MANAGED_INVENTORY_TABLE,
    READINESS_CONNECTOR_ID,
    SUBMISSION_ACTOR_DRAFT_ID,
)


class DatabaseManagedConnectorDeletion:
    @staticmethod
    async def delete_in_session(
        session: DatabaseSession, connector_id: UUID,
    ) -> ManagedConnectorDeletionResult:
        managed = await read_managed_connector(session, connector_id)
        try:
            if await connector_origin(session, connector_id) is not McpOrigin.MCP:
                raise ManagedConnectorDeletionUnconfirmed()
        except InstalledOriginUnavailable:
            raise ManagedConnectorDeletionUnconfirmed() from None
        permission_id = sdk_permission_id(connector_id)
        if await has_connector_grants(session, permission_id):
            return ManagedConnectorDeletionResult.HAS_GRANTS
        try:
            await _delete_shared_state(session, permission_id)
            await _delete_managed_state(session, managed.connector_id, managed.draft_id)
            await emit_discovery_change(session, connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedConnectorDeletionUnconfirmed() from None
        return ManagedConnectorDeletionResult.DELETED


async def _delete_shared_state(session: DatabaseSession, permission_id: str) -> None:
    await session.delete(PUBLICATION_STATE_TABLE, DeleteQuery(Equals(PUBLICATION_STATE_CONNECTOR_ID, permission_id)))
    await session.delete(
        CAPABILITY_ACTIVATION_STATE_TABLE,
        DeleteQuery(AllOf((
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, "sdk"),
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, permission_id),
        ))),
    )
    await remove_connector_target_exposures(session, permission_id)
    await delete_connector_invocation_policies(session, "sdk", permission_id)
    await ConnectorCapabilityDescriptionOverrideStoreService.delete_in_session(
        session, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
        ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=permission_id),
    )


async def _delete_managed_state(session: DatabaseSession, connector_id: str, draft_id: str) -> None:
    for store in BINDING_STORES:
        await store.clear(session, connector_id)
    for table, field in (
        (MANAGED_ACTIVE_REVISION_TABLE, ACTIVE_REVISION_CONNECTOR_ID),
        (MANAGED_CONFIGURATION_REJECTION_TABLE, CONFIGURATION_REJECTION_CONNECTOR_ID),
        (MANAGED_CONFIGURATION_TABLE, CONFIGURATION_CONNECTOR_ID),
        (CONFIGURATION_GENERATIONS, CONFIGURATION_GENERATION_CONNECTOR),
        (MANAGED_READINESS_TABLE, READINESS_CONNECTOR_ID),
        (MANAGED_INVENTORY_TABLE, MANAGED_INVENTORY_CONNECTOR_ID),
        (MANAGED_CAPABILITY_DESCRIPTION_TABLE, CAPABILITY_DESCRIPTION_CONNECTOR_ID),
    ):
        await session.delete(table, DeleteQuery(Equals(field, connector_id)))
    await session.delete(MANAGED_SUBMISSION_ACTOR_TABLE, DeleteQuery(Equals(SUBMISSION_ACTOR_DRAFT_ID, draft_id)))
    if await session.delete(MANAGED_CONNECTOR_TABLE, DeleteQuery(Equals(CONNECTOR_ID, connector_id))) != 1:
        raise ManagedConnectorDeletionUnconfirmed()
