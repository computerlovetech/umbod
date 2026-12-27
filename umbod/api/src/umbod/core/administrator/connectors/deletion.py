import json
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Literal
from uuid import UUID

from umbod.core.activation.stores.schema import (
    CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, CAPABILITY_ACTIVATION_STATE_TABLE,
)
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.connectors.downstream_mcp.management.delete import (
    DownstreamConnectorDeleteBlocked, DownstreamConnectorDeleter,
)
from umbod.core.connectors.downstream_mcp.stores.definitions import read_definition_in_session
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionMissing
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_TABLE
from umbod.core.connectors.downstream_mcp.stores.discovery_generation import discovery_generation
from umbod.core.connectors.downstream_mcp.stores.personal.deletion import personal_deletion_revision
from umbod.core.connectors.sdk.installed.models import InstalledOriginUnavailable, McpOrigin
from umbod.core.connectors.sdk.installed.queries import connector_origin
from umbod.core.connectors.sdk.managed.deletion_store import DatabaseManagedConnectorDeletion
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorDeletionResult
from umbod.core.connectors.sdk.managed.pinned_source import find_managed_connector
from umbod.core.connectors.sdk.managed.readiness_store import configuration_generation
from umbod.core.connectors.sdk.managed.schema import (
    ACTIVE_REVISION_CONNECTOR_ID, GENERATION_CONNECTOR, HTTP_BINDING_GENERATIONS, MANAGED_ACTIVE_REVISION_TABLE, ManagedConnectorRow,
)
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.invocation.policy_store import connector_policy_revisions
from umbod.core.permissions.stores.connector_grants import connector_grant_groups
from umbod.core.persistence import AllFields, AllOf, Database, DatabaseSession, Equals, Query, TransactionMode, Unordered
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_TABLE

from ..models import AdministratorModel


type DeletableKind = Literal["downstream_mcp", "sdk"]


class DeletionRejected(StrEnum):
    MISSING = "connector_not_found"
    HAS_GRANTS = "connector_has_grants"
    CHANGED = "connector_changed"


class PreparedConnectorDeletion(AdministratorModel):
    connector_kind: DeletableKind
    connector_id: str
    display_name: str
    personal: bool
    published: bool
    revision: str


@dataclass(frozen=True)
class _Identity:
    name: str
    personal: bool
    version: str


async def _sdk(session: DatabaseSession, managed_id: UUID) -> _Identity | DeletionRejected:
    try:
        origin = await connector_origin(session, managed_id)
    except InstalledOriginUnavailable:
        return DeletionRejected.MISSING
    if origin is not McpOrigin.MCP:
        return DeletionRejected.MISSING
    managed = await find_managed_connector(session, managed_id)
    if not isinstance(managed, ManagedConnectorRow):
        return DeletionRejected.MISSING
    active = await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE, Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    bindings = await session.find_many(
        HTTP_BINDING_GENERATIONS, Query(Equals(GENERATION_CONNECTOR, managed.connector_id), AllFields(), Unordered()),
    )
    version = (
        managed.draft_id, managed.revision_id, active.revision_id if active else managed.revision_id,
        await configuration_generation(session, managed_id), sorted(row.model_dump_json() for row in bindings),
    )
    return _Identity(managed.display_name, False, json.dumps(version))


async def _downstream(session: DatabaseSession, connector_id: str) -> _Identity | DeletionRejected:
    current = await read_definition_in_session(session, CONNECTOR_DEFINITION_TABLE, connector_id)
    if isinstance(current, ConnectorDefinitionMissing):
        return DeletionRejected.MISSING
    definition = current.definition
    if definition.connector_id != connector_id:
        return DeletionRejected.CHANGED
    generation = str(await discovery_generation(session, connector_id))
    if definition.is_personal:
        generation += ":" + await personal_deletion_revision(session, connector_id)
    return _Identity(definition.display_name, definition.is_personal, generation)


async def _prepare(
    session: DatabaseSession, kind: DeletableKind, connector_id: str,
) -> PreparedConnectorDeletion | DeletionRejected:
    if kind == "sdk":
        identity = await _sdk(session, managed_id_from_permission_id(connector_id))
    else:
        identity = await _downstream(session, connector_id)
    if isinstance(identity, DeletionRejected):
        return identity
    publication = await session.find_one(
        PUBLICATION_STATE_TABLE, Query(Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id), AllFields(), Unordered()),
    )
    description = await session.find_one(
        CAPABILITY_DESCRIPTION_OVERRIDE_TABLE, Query(Equals(CAPABILITY_DESCRIPTION_OVERRIDE_CONNECTOR_ID, connector_id), AllFields(), Unordered()),
    )
    if description and description.connector_kind != kind:
        return DeletionRejected.CHANGED
    activations = await session.find_many(CAPABILITY_ACTIVATION_STATE_TABLE, Query(AllOf((
        Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_KIND, kind), Equals(CAPABILITY_ACTIVATION_STATE_CONNECTOR_ID, connector_id),
    )), AllFields(), Unordered()))
    version = (
        identity.version, publication.revision if publication else 0, description.revision if description else 0,
        sorted(row.model_dump_json() for row in activations), await connector_policy_revisions(session, kind, connector_id),
    )
    return PreparedConnectorDeletion(
        connector_kind=kind, connector_id=connector_id, display_name=identity.name, personal=identity.personal,
        published=publication is not None and publication.published, revision=sha256(json.dumps(version).encode()).hexdigest(),
    )


@dataclass(frozen=True)
class ConnectorDeletion:
    database: Database

    async def prepare(self, kind: DeletableKind, connector_id: str) -> PreparedConnectorDeletion | DeletionRejected:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self.prepare_in_session(session, kind, connector_id)

    @staticmethod
    async def prepare_in_session(
        session: DatabaseSession, kind: DeletableKind, connector_id: str,
    ) -> PreparedConnectorDeletion | DeletionRejected:
        target = await _prepare(session, kind, connector_id)
        if isinstance(target, PreparedConnectorDeletion) and await connector_grant_groups(session, connector_id, capabilities="all"):
            return DeletionRejected.HAS_GRANTS
        return target

    @staticmethod
    async def delete_in_session(
        session: DatabaseSession, target: PreparedConnectorDeletion,
    ) -> PreparedConnectorDeletion | DeletionRejected:
        current = await _prepare(session, target.connector_kind, target.connector_id)
        if isinstance(current, DeletionRejected):
            return current
        if current != target:
            return DeletionRejected.CHANGED
        if target.connector_kind == "sdk":
            result = await DatabaseManagedConnectorDeletion.delete_in_session(
                session, managed_id_from_permission_id(target.connector_id),
            )
            if result == ManagedConnectorDeletionResult.HAS_GRANTS:
                return DeletionRejected.HAS_GRANTS
        else:
            removed = await DownstreamConnectorDeleter.delete_in_session(session, target.connector_id)
            if isinstance(removed, DownstreamConnectorDeleteBlocked):
                return DeletionRejected.HAS_GRANTS
            if isinstance(removed, ConnectorDefinitionMissing):
                return DeletionRejected.MISSING
        return target
