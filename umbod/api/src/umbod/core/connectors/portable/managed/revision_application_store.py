from uuid import UUID

from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRecord
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, Query, ReadSession, TransactionMode, Unordered, UpsertCommand
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE, PublicationStateResult,
)

from ..drafts.queries import shared_draft
from .catalog_models import ManagedToolInventoryAvailable
from .evidence import authored_description_row, read_authored_description, read_tool_inventory
from .pinned_source import PinnedPortableSourceUnavailable, read_effective_pin_metadata, read_managed_connector, read_pinned_revision
from .ports import ManagedConnectorNotFound
from .readiness_ports import SavedConfigurationGeneration
from .readiness_store import emit_discovery_change, install_ready_generation
from .revision_application import PreparedRevisionSwitch, RevisionApplyError, RevisionApplyErrorCode, RevisionApplySnapshot
from .revision_review import CandidateAvailability, PortableRevisionStatus, RevisionReviewSnapshot
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    READINESS_CONNECTOR_ID,
    ManagedActiveRevision,
    ManagedActiveRevisionKey,
    ManagedCapabilityDescriptionKey,
    ManagedConnectorKey,
    ManagedConnectorRow,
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


class DatabaseRevisionReviewStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_status(self, connector_id: UUID, *, authoring_enabled: bool) -> PortableRevisionStatus:
        try:
            async with self._database.read_session() as session:
                managed = await _read_managed(session, connector_id)
                pin = await read_effective_pin_metadata(session, managed)
                publication = await _read_publication(session, connector_id)
                published = publication is not None and publication.published
                active = pin.revision.revision_id
                candidate = CandidateAvailability.NO_CANDIDATE
                if published and authoring_enabled:
                    candidate = await _read_distinct_shared_head(session, pin.revision.draft_id, active)
                return PortableRevisionStatus(active, candidate, published, authoring_enabled)
        except RevisionApplyError:
            raise
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None

    async def read_review_snapshot(self, connector_id: UUID) -> RevisionReviewSnapshot:
        try:
            async with self._database.read_session() as session:
                managed, snapshot = await _read_snapshot_metadata(session, connector_id)
                policies = tuple([
                    await _read_tool_policy(session, connector_id, name)
                    for name in sorted(tool.operation_name for tool in snapshot.tools)
                ])
                return RevisionReviewSnapshot(snapshot, managed.configuration_schema_json, policies)
        except RevisionApplyError:
            raise
        except Exception:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None


async def _read_distinct_shared_head(session: ReadSession, draft_id: UUID, active: UUID) -> UUID | CandidateAvailability:
    draft = await shared_draft(session, draft_id)
    head = UUID(draft.head_revision_id)
    return head if head != active else CandidateAvailability.NO_CANDIDATE


async def _read_managed(session: ReadSession, connector_id: UUID) -> ManagedConnectorRow:
    try:
        return await read_managed_connector(session, connector_id)
    except ManagedConnectorNotFound:
        raise RevisionApplyError(RevisionApplyErrorCode.CONNECTOR_NOT_FOUND) from None


async def _read_publication(session: ReadSession, connector_id: UUID) -> PublicationStateResult | None:
    return await session.find_one(
        PUBLICATION_STATE_TABLE,
        Query(Equals(PUBLICATION_STATE_CONNECTOR_ID, portable_permission_id(connector_id)), PUBLICATION_STATE_PROJECTION, Unordered()),
    )


async def _read_snapshot(session: ReadSession, connector_id: UUID) -> tuple[ManagedConnectorRow, RevisionApplySnapshot]:
    managed, snapshot = await _read_snapshot_metadata(session, connector_id)
    await read_pinned_revision(session, snapshot.active_pin.revision)
    return managed, snapshot


async def _read_snapshot_metadata(
    session: ReadSession, connector_id: UUID,
) -> tuple[ManagedConnectorRow, RevisionApplySnapshot]:
    managed = await _read_managed(session, connector_id)
    published = await _read_publication(session, connector_id)
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE, Query(Equals(CONFIGURATION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    if published is None or not published.published or readiness is None or not readiness.ready or configuration is None:
        raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
    inventory = await read_tool_inventory(session, managed.connector_id)
    if not isinstance(inventory, ManagedToolInventoryAvailable) or not inventory.tools:
        raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
    if await read_authored_description(session, managed.connector_id) is None:
        raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
    try:
        pin = await read_effective_pin_metadata(session, managed)
    except PinnedPortableSourceUnavailable:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    return managed, RevisionApplySnapshot(
        connector_id, pin, managed.declared_connector_id, inventory.tools, published.revision,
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
    active_operations = {tool.operation_name for tool in current.tools}
    candidate_operations = {tool.operation_name for tool in revision.catalog.tools}
    if revision.catalog.declared_connector_id != current.declared_connector_id or not active_operations <= candidate_operations:
        raise RevisionApplyError(RevisionApplyErrorCode.INCOMPATIBLE)
    try:
        await read_pinned_revision(session, candidate)
    except PinnedPortableSourceUnavailable:
        raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED) from None
    for tool in current.tools:
        policy = await _read_tool_policy(session, current.connector_id, tool.operation_name)
        if policy.mode == "ask":
            raise RevisionApplyError(RevisionApplyErrorCode.ASK_POLICY)


async def _read_tool_policy(session: ReadSession, connector_id: UUID, operation_name: str) -> ConnectorInvocationPolicyRecord:
    key = ConnectorInvocationPolicyKey("portable", portable_permission_id(connector_id), operation_name)
    return await read_effective_connector_invocation_policy(session, key)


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
            row=ManagedToolCatalogRow.from_descriptions(identifier, ManagedToolDescriptions(tools=list(catalog.tools))),
        ),
    )
    await session.upsert(
        MANAGED_CAPABILITY_DESCRIPTION_TABLE,
        UpsertCommand(
            key=ManagedCapabilityDescriptionKey(connector_id=identifier),
            row=authored_description_row(identifier, catalog.capability_description),
        ),
    )
