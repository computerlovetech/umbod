from uuid import UUID

from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, Query, ReadSession, TransactionMode, Unordered, UpsertCommand
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE

from ..drafts import DraftRevisionNotFound
from ..drafts.queries import shared_draft
from .pinned_source import PinnedPortableSourceUnavailable, read_effective_pin, read_managed_connector, read_pinned_revision
from .ports import ManagedConnectorNotFound
from .readiness_ports import SavedConfigurationGeneration
from .readiness_store import emit_discovery_change, install_ready_generation
from .revision_application import PreparedRevisionSwitch, RevisionApplyError, RevisionApplyErrorCode, RevisionApplySnapshot
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    READINESS_CONNECTOR_ID,
    ManagedActiveRevision,
    ManagedActiveRevisionKey,
    ManagedCapabilityDescriptionKey,
    ManagedCapabilityDescriptionRow,
    ManagedConnectorKey,
    ManagedConnectorRow,
    ManagedStoredTools,
    ManagedToolCatalogKey,
    ManagedToolCatalogRow,
    ManagedToolDescriptions,
)


class DatabaseRevisionApplicationStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_snapshot(self, connector_id: UUID) -> RevisionApplySnapshot:
        try:
            async with self._database.read_session() as session:
                _, snapshot = await _read_snapshot(session, connector_id)
                return snapshot
        except RevisionApplyError:
            raise
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def switch(self, revision: PreparedRevisionSwitch) -> None:
        connector_id = revision.previous.connector_id
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                managed, current = await _read_snapshot(session, connector_id)
                if current.active_pin != revision.previous.active_pin:
                    raise RevisionApplyError(RevisionApplyErrorCode.STALE)
                if current != revision.previous:
                    raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
                await _verify_switch(session, current, revision)
                await _write_switch(session, managed, revision)
                await install_ready_generation(session, connector_id)
                await emit_discovery_change(session, connector_id)
        except RevisionApplyError:
            raise
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.WRITE_UNCONFIRMED) from None


async def _read_snapshot(session: ReadSession, connector_id: UUID) -> tuple[ManagedConnectorRow, RevisionApplySnapshot]:
    try:
        managed = await read_managed_connector(session, connector_id)
    except ManagedConnectorNotFound:
        raise RevisionApplyError(RevisionApplyErrorCode.CONNECTOR_NOT_FOUND) from None
    scoped_id = portable_permission_id(connector_id)
    published = await session.find_one(
        PUBLICATION_STATE_TABLE,
        Query(Equals(PUBLICATION_STATE_CONNECTOR_ID, scoped_id), PUBLICATION_STATE_PROJECTION, Unordered()),
    )
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE, Query(Equals(CONFIGURATION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    if published is None or not published.published or readiness is None or not readiness.ready or configuration is None:
        raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
    catalog = await session.find_one(
        MANAGED_TOOL_CATALOG_TABLE, Query(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    if catalog is None or not isinstance(catalog.tool_keys.root, ManagedToolDescriptions) or not catalog.tool_keys.root.tools:
        raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
    try:
        await shared_draft(session, UUID(managed.draft_id))
    except DraftRevisionNotFound:
        raise RevisionApplyError(RevisionApplyErrorCode.CANDIDATE_NOT_FOUND) from None
    pin, _ = await read_effective_pin(session, managed)
    return managed, RevisionApplySnapshot(
        connector_id, pin, managed.declared_connector_id, tuple(catalog.tool_keys.root.tools), published.revision,
        SavedConfigurationGeneration(UUID(readiness.generation), dict(configuration.configuration.root)),
    )


async def _verify_switch(
    session: ReadSession, current: RevisionApplySnapshot, revision: PreparedRevisionSwitch,
) -> None:
    candidate = revision.candidate.revision
    active = current.active_pin.revision
    if candidate.draft_id != active.draft_id:
        raise RevisionApplyError(RevisionApplyErrorCode.CANDIDATE_NOT_FOUND)
    if candidate.revision_id == active.revision_id:
        raise RevisionApplyError(RevisionApplyErrorCode.ALREADY_ACTIVE)
    if revision.catalog.declared_connector_id != current.declared_connector_id or sorted(
        tool.operation_name for tool in revision.catalog.tools
    ) != sorted(tool.operation_name for tool in current.tools):
        raise RevisionApplyError(RevisionApplyErrorCode.INCOMPATIBLE)
    try:
        await read_pinned_revision(session, candidate)
    except PinnedPortableSourceUnavailable:
        raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED) from None
    scoped_id = portable_permission_id(current.connector_id)
    for tool in current.tools:
        key = ConnectorInvocationPolicyKey("portable", scoped_id, tool.operation_name)
        policy = await read_effective_connector_invocation_policy(session, key)
        if policy.mode == "ask":
            raise RevisionApplyError(RevisionApplyErrorCode.ASK_POLICY)


async def _write_switch(
    session: DatabaseSession, managed: ManagedConnectorRow, revision: PreparedRevisionSwitch,
) -> None:
    candidate = revision.candidate.revision
    catalog = revision.catalog
    identifier = managed.connector_id
    await session.upsert(
        MANAGED_ACTIVE_REVISION_TABLE,
        UpsertCommand(
            key=ManagedActiveRevisionKey(connector_id=identifier),
            row=ManagedActiveRevision(
                connector_id=identifier, revision_id=str(candidate.revision_id),
                source_sha256=candidate.source_sha256, profile_id=revision.candidate.profile_id,
            ),
        ),
    )
    await session.upsert(
        MANAGED_CONNECTOR_TABLE,
        UpsertCommand(
            key=ManagedConnectorKey(draft_id=managed.draft_id),
            row=managed.model_copy(update={
                "display_name": catalog.display_name,
                "description": catalog.description,
                "configuration_schema_json": catalog.configuration_schema_json,
            }),
        ),
    )
    await session.upsert(
        MANAGED_TOOL_CATALOG_TABLE,
        UpsertCommand(
            key=ManagedToolCatalogKey(connector_id=identifier),
            row=ManagedToolCatalogRow(
                connector_id=identifier, tool_keys=ManagedStoredTools(ManagedToolDescriptions(tools=list(catalog.tools))),
            ),
        ),
    )
    if isinstance(catalog.capability_description, str):
        await session.upsert(
            MANAGED_CAPABILITY_DESCRIPTION_TABLE,
            UpsertCommand(
                key=ManagedCapabilityDescriptionKey(connector_id=identifier),
                row=ManagedCapabilityDescriptionRow(connector_id=identifier, description=catalog.capability_description),
            ),
        )
