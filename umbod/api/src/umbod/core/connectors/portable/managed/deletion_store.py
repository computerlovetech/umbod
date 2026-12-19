from typing import Literal
from uuid import UUID

from umbod.core.activation.stores.schema import (
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID,
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND,
    CAPABILITY_ACTIVATION_STATE_TABLE,
)
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.stores.schema import CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.policy_store import delete_connector_invocation_policies
from umbod.core.permissions.stores.connector_grants import connector_grant_groups
from umbod.core.persistence import (
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    TransactionMode,
)
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_TABLE

from .pinned_source import read_managed_connector
from .ports import ManagedCatalogUnavailable, ManagedConnectorDeletionResult, ManagedConnectorDeletionUnconfirmed
from .readiness_store import emit_discovery_change
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    CONFIGURATION_CONNECTOR_ID,
    CONFIGURATION_GENERATION_CONNECTOR,
    CONFIGURATION_GENERATIONS,
    CONFIGURATION_REJECTION_CONNECTOR_ID,
    CONNECTOR_ID,
    GENERATION_CONNECTOR,
    HTTP_BINDING_GENERATIONS,
    HTTP_AUTHENTICATION_CONNECTOR_ID,
    HTTP_TARGET_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_HTTP_AUTHENTICATION_TABLE,
    MANAGED_HTTP_TARGET_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    READINESS_CONNECTOR_ID,
    SUBMISSION_ACTOR_DRAFT_ID,
)


class DatabaseManagedConnectorDeletion:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def delete(self, connector_id: UUID) -> ManagedConnectorDeletionResult:
        write_started = False
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                result = await self.delete_in_session(session, connector_id, capabilities="tools")
                write_started = result == ManagedConnectorDeletionResult.DELETED
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            if write_started:
                raise ManagedConnectorDeletionUnconfirmed() from None
            raise ManagedCatalogUnavailable() from None
        return result

    @staticmethod
    async def delete_in_session(
        session: DatabaseSession, connector_id: UUID, *, capabilities: Literal["tools", "all"],
    ) -> ManagedConnectorDeletionResult:
        managed = await read_managed_connector(session, connector_id)
        permission_id = portable_permission_id(connector_id)
        if await connector_grant_groups(session, permission_id, capabilities=capabilities):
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
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, "portable"),
            Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, permission_id),
        ))),
    )
    await delete_connector_invocation_policies(session, "portable", permission_id)
    await ConnectorCapabilityDescriptionOverrideStoreService.delete_in_session(
        session, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
        ConnectorCapabilityDescriptionKey(kind="portable", connector_id=permission_id),
    )


async def _delete_managed_state(session: DatabaseSession, connector_id: str, draft_id: str) -> None:
    for table, field in (
        (MANAGED_ACTIVE_REVISION_TABLE, ACTIVE_REVISION_CONNECTOR_ID),
        (MANAGED_CONFIGURATION_REJECTION_TABLE, CONFIGURATION_REJECTION_CONNECTOR_ID),
        (MANAGED_CONFIGURATION_TABLE, CONFIGURATION_CONNECTOR_ID),
        (CONFIGURATION_GENERATIONS, CONFIGURATION_GENERATION_CONNECTOR),
        (HTTP_BINDING_GENERATIONS, GENERATION_CONNECTOR),
        (MANAGED_HTTP_TARGET_TABLE, HTTP_TARGET_CONNECTOR_ID),
        (MANAGED_HTTP_AUTHENTICATION_TABLE, HTTP_AUTHENTICATION_CONNECTOR_ID),
        (MANAGED_READINESS_TABLE, READINESS_CONNECTOR_ID),
        (MANAGED_TOOL_CATALOG_TABLE, MANAGED_TOOL_CATALOG_CONNECTOR_ID),
        (MANAGED_CAPABILITY_DESCRIPTION_TABLE, CAPABILITY_DESCRIPTION_CONNECTOR_ID),
    ):
        await session.delete(table, DeleteQuery(Equals(field, connector_id)))
    await session.delete(MANAGED_SUBMISSION_ACTOR_TABLE, DeleteQuery(Equals(SUBMISSION_ACTOR_DRAFT_ID, draft_id)))
    if await session.delete(MANAGED_CONNECTOR_TABLE, DeleteQuery(Equals(CONNECTOR_ID, connector_id))) != 1:
        raise ManagedConnectorDeletionUnconfirmed()
