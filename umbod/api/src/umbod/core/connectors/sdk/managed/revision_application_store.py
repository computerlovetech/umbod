from collections.abc import Awaitable, Callable
from enum import Enum
from functools import partial
from uuid import UUID

from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.system_settings.store import sdk_authoring_disabled_in_session
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRecord
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE, PublicationStateResult,
)

from ..queries import matches_text
from ..draft_validation.models import ValidatedToolSnapshot
from ..drafts import DraftReceipt
from ..drafts.queries import DraftReadFailure, find_shared_draft
from ..installed.models import InstalledOrigin, InstalledOriginUnavailable, McpOrigin
from ..installed.queries import connector_origin
from ..installed.store import consume_candidate
from .evidence import authored_description_row, inventory_row
from .revision_additions import clear_added_access
from .revision_strategy import RevisionRequest, TargetRevisionStrategy, TargetRevisionUnavailable
from .pinned_source import (
    EffectiveSdkPin,
    PinnedTargets,
    _VerifiedCatalog,
    _verified_catalog,
    find_effective_pin_metadata,
    find_managed_connector,
    pinned_revision_available,
)
from .readiness_ports import SavedConfigurationGeneration
from .readiness_store import install_ready_generation
from .revision_application import PreparedRevisionSwitch, RevisionApplyError, RevisionApplyErrorCode, RevisionApplySnapshot
from .revision_inspection import valid_delivery
from .revision_review import CandidateAvailability, SdkRevisionStatus, RevisionReviewSnapshot
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_INVENTORY_TABLE,
    READINESS_CONNECTOR_ID,
    ManagedConfigurationRow,
    ManagedReadinessRow,
    ManagedActiveRevision,
    ManagedActiveRevisionKey,
    ManagedCapabilityDescriptionKey,
    ManagedConnectorKey,
    ManagedConnectorRow,
    ManagedInventoryKey,
)


class _RevisionReadFailure(Enum):
    CONNECTOR_MISSING = RevisionApplyErrorCode.CONNECTOR_NOT_FOUND
    INELIGIBLE_EVIDENCE = RevisionApplyErrorCode.NOT_ELIGIBLE
    UNAVAILABLE_EVIDENCE = RevisionApplyErrorCode.UNAVAILABLE


def _require_revision_read[T](result: T | _RevisionReadFailure) -> T:
    if isinstance(result, _RevisionReadFailure):
        raise RevisionApplyError(result.value)
    return result


async def _read_revision[T](
    database: Database, connector_id: UUID, find: Callable[[ReadSession, UUID], Awaitable[T | _RevisionReadFailure]],
) -> T:
    try:
        async with database.read_session() as session:
            result = await find(session, connector_id)
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, InstalledOriginUnavailable, TargetRevisionUnavailable):
        result = _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return _require_revision_read(result)


class DatabaseRevisionApplicationStore[Command: RevisionRequest, Review]:
    def __init__(self, database: Database, strategy: TargetRevisionStrategy[Command, Review]) -> None:
        self._database = database
        self._strategy = strategy

    async def read_snapshot(self, connector_id: UUID) -> RevisionApplySnapshot[Command, Review]:
        return await _read_revision(self._database, connector_id, partial(_find_application_snapshot, strategy=self._strategy))

    async def switch(self, revision: PreparedRevisionSwitch[Command, Review]) -> None:
        connector_id = revision.previous.connector_id
        write_started = False
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                managed, current = _require_revision_read(await _find_snapshot_metadata(session, connector_id, self._strategy))
                if current.origin is McpOrigin.MCP and await sdk_authoring_disabled_in_session(session):
                    raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
                if not await pinned_revision_available(session, current.active_pin.revision):
                    raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
                if current.active_pin != revision.previous.active_pin:
                    raise RevisionApplyError(RevisionApplyErrorCode.STALE)
                if not current.matches(revision.previous):
                    raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
                await _verify_switch(session, current, revision)
                write_started = True
                if isinstance(current.origin, InstalledOrigin):
                    await consume_candidate(session, revision.candidate.revision)
                await clear_added_access(
                    session, connector_id, revision.catalog.capabilities.identities - current.catalog.capabilities.identities,
                )
                await _write_switch(session, managed, revision)
                await revision.changes.replace(session)
                await install_ready_generation(session, connector_id)
                await revision.changes.emit_provider_changes(session)
        except (PersistenceDecodingError, InstalledOriginUnavailable, TargetRevisionUnavailable):
            failure = RevisionApplyErrorCode.UNAVAILABLE
        except (PersistenceBusyError, PersistenceOperationError):
            failure = RevisionApplyErrorCode.WRITE_UNCONFIRMED if write_started else RevisionApplyErrorCode.UNAVAILABLE
        else:
            return
        raise RevisionApplyError(failure) from None


class DatabaseRevisionReviewStore[Command: RevisionRequest, Review]:
    def __init__(self, database: Database, strategy: TargetRevisionStrategy[Command, Review]) -> None:
        self._database = database
        self._strategy = strategy

    async def read_status(self, connector_id: UUID, *, authoring_enabled: bool) -> SdkRevisionStatus:
        return await _read_revision(self._database, connector_id, partial(_find_status, authoring_enabled=authoring_enabled))

    async def read_review_snapshot(self, connector_id: UUID) -> RevisionReviewSnapshot[Command, Review]:
        return await _read_revision(self._database, connector_id, partial(_find_review_snapshot, strategy=self._strategy))


async def _find_status(
    session: ReadSession, connector_id: UUID, *, authoring_enabled: bool,
) -> SdkRevisionStatus | _RevisionReadFailure:
    managed = await find_managed_connector(session, connector_id)
    if not isinstance(managed, ManagedConnectorRow):
        return _RevisionReadFailure.CONNECTOR_MISSING
    pin = await find_effective_pin_metadata(session, managed)
    if not isinstance(pin, EffectiveSdkPin):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    publication = await _read_publication(session, connector_id)
    published = publication is not None and publication.published
    active = pin.revision.revision_id
    origin = await connector_origin(session, connector_id)
    candidate: UUID | CandidateAvailability = CandidateAvailability.NO_CANDIDATE
    if isinstance(origin, InstalledOrigin):
        if not origin.selected:
            return _RevisionReadFailure.INELIGIBLE_EVIDENCE
        if isinstance(origin.candidate, DraftReceipt):
            candidate = origin.candidate.revision_id
    elif published and authoring_enabled:
        head = await _read_distinct_shared_head(session, pin.revision.draft_id, active)
        if isinstance(head, _RevisionReadFailure):
            return head
        candidate = head
    return SdkRevisionStatus(active, candidate, published, authoring_enabled, origin)


async def _read_distinct_shared_head(
    session: ReadSession, draft_id: UUID, active: UUID,
) -> UUID | CandidateAvailability | _RevisionReadFailure:
    draft = await find_shared_draft(session, draft_id)
    if isinstance(draft, DraftReadFailure):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    try:
        head = UUID(draft.head_revision_id)
    except ValueError:
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return head if head != active else CandidateAvailability.NO_CANDIDATE


async def _read_publication(session: ReadSession, connector_id: UUID) -> PublicationStateResult | None:
    return await session.find_one(
        PUBLICATION_STATE_TABLE,
        Query(matches_text(PUBLICATION_STATE_CONNECTOR_ID, sdk_permission_id(connector_id)), PUBLICATION_STATE_PROJECTION, Unordered()),
    )


async def _find_application_snapshot[Command: RevisionRequest, Review](
    session: ReadSession, connector_id: UUID, *, strategy: TargetRevisionStrategy[Command, Review],
) -> RevisionApplySnapshot[Command, Review] | _RevisionReadFailure:
    result = await _find_snapshot_metadata(session, connector_id, strategy)
    if isinstance(result, _RevisionReadFailure):
        return result
    _, snapshot = result
    if not await pinned_revision_available(session, snapshot.active_pin.revision):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return snapshot


async def _find_review_snapshot[Command: RevisionRequest, Review](
    session: ReadSession, connector_id: UUID, *, strategy: TargetRevisionStrategy[Command, Review],
) -> RevisionReviewSnapshot[Command, Review] | _RevisionReadFailure:
    result = await _find_snapshot_metadata(session, connector_id, strategy)
    if isinstance(result, _RevisionReadFailure):
        return result
    _, snapshot = result
    policies = snapshot.installed_policies or await _read_policies(session, connector_id, snapshot.catalog.capabilities.tools)
    return RevisionReviewSnapshot(snapshot, policies)


async def _published_configuration(
    session: ReadSession, connector_id: UUID,
) -> tuple[int, SavedConfigurationGeneration] | _RevisionReadFailure:
    published = await _read_publication(session, connector_id)
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE, Query[ManagedReadinessRow, ManagedReadinessRow](matches_text(READINESS_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE, Query[ManagedConfigurationRow, ManagedConfigurationRow](matches_text(CONFIGURATION_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    if published is None or not published.published or readiness is None or not readiness.ready or configuration is None:
        return _RevisionReadFailure.INELIGIBLE_EVIDENCE
    try:
        generation = UUID(readiness.generation)
    except ValueError:
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return published.revision, SavedConfigurationGeneration(generation, dict(configuration.configuration.root))


async def _find_snapshot_metadata[Command: RevisionRequest, Review](
    session: ReadSession, connector_id: UUID, strategy: TargetRevisionStrategy[Command, Review],
) -> tuple[ManagedConnectorRow, RevisionApplySnapshot[Command, Review]] | _RevisionReadFailure:
    managed = await find_managed_connector(session, connector_id)
    if not isinstance(managed, ManagedConnectorRow):
        return _RevisionReadFailure.CONNECTOR_MISSING
    saved = await _published_configuration(session, connector_id)
    if isinstance(saved, _RevisionReadFailure):
        return saved
    publication_revision, configuration = saved
    pin = await find_effective_pin_metadata(session, managed)
    if not isinstance(pin, EffectiveSdkPin):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    verified = await _verified_catalog(session, managed, pin)
    if not isinstance(verified, _VerifiedCatalog) or not verified.snapshot.capabilities.supported:
        return _RevisionReadFailure.INELIGIBLE_EVIDENCE
    catalog = verified.snapshot
    origin = await connector_origin(session, connector_id)
    installed_policies: tuple[ConnectorInvocationPolicyRecord, ...] = ()
    if isinstance(origin, InstalledOrigin):
        if not origin.selected:
            return _RevisionReadFailure.INELIGIBLE_EVIDENCE
        if not await valid_delivery(session, pin.revision, pin.profile_id):
            return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
        installed_policies = await _read_policies(session, connector_id, catalog.capabilities.tools)
    evidence = await strategy.read(session, connector_id, PinnedTargets(pin, catalog.targets))
    return managed, RevisionApplySnapshot(
        connector_id, pin, catalog, publication_revision, configuration, evidence, origin, installed_policies,
    )


async def _verify_switch[Command: RevisionRequest, Review](
    session: ReadSession, current: RevisionApplySnapshot[Command, Review], revision: PreparedRevisionSwitch[Command, Review],
) -> None:
    candidate = revision.candidate.revision
    active = current.active_pin.revision
    if candidate.draft_id != active.draft_id:
        raise RevisionApplyError(RevisionApplyErrorCode.CANDIDATE_NOT_FOUND)
    if candidate.revision_id == active.revision_id:
        raise RevisionApplyError(RevisionApplyErrorCode.ALREADY_ACTIVE)
    if isinstance(current.origin, InstalledOrigin):
        if current.origin.candidate != candidate or not await valid_delivery(session, candidate, revision.candidate.profile_id):
            raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
    if (
        revision.catalog.declared_connector_id != current.catalog.declared_connector_id
        or not current.catalog.capabilities.identities <= revision.catalog.capabilities.identities
    ):
        raise RevisionApplyError(RevisionApplyErrorCode.INCOMPATIBLE)
    if not await pinned_revision_available(session, candidate):
        raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
    policies = current.installed_policies or await _read_policies(session, current.connector_id, current.catalog.capabilities.tools)
    if any(policy.mode == "ask" for policy in policies):
        raise RevisionApplyError(RevisionApplyErrorCode.ASK_POLICY)


async def _read_policies(
    session: ReadSession, connector_id: UUID, tools: tuple[ValidatedToolSnapshot, ...],
) -> tuple[ConnectorInvocationPolicyRecord, ...]:
    return tuple([
        await _read_tool_policy(session, connector_id, name)
        for name in sorted(tool.operation_name for tool in tools)
    ])


async def _read_tool_policy(session: ReadSession, connector_id: UUID, operation_name: str) -> ConnectorInvocationPolicyRecord:
    key = ConnectorInvocationPolicyKey("sdk", sdk_permission_id(connector_id), operation_name)
    return await read_effective_connector_invocation_policy(session, key)


async def _write_switch[Command: RevisionRequest, Review](
    session: DatabaseSession, managed: ManagedConnectorRow, revision: PreparedRevisionSwitch[Command, Review],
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
        MANAGED_INVENTORY_TABLE,
        UpsertCommand(
            key=ManagedInventoryKey(connector_id=identifier),
            row=inventory_row(identifier, catalog, revision.candidate),
        ),
    )
    await session.upsert(
        MANAGED_CAPABILITY_DESCRIPTION_TABLE,
        UpsertCommand(
            key=ManagedCapabilityDescriptionKey(connector_id=identifier),
            row=authored_description_row(identifier, catalog.capability_description),
        ),
    )
