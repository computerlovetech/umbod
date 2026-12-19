from collections.abc import Awaitable, Callable
from enum import Enum
from functools import partial
from uuid import UUID

from umbod.core.identity.portable import portable_permission_id
from umbod.core.system_settings.store import portable_authoring_disabled_in_session
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRecord
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, Equals, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE, PublicationStateResult,
)

from ..drafts import DraftReceipt
from ..drafts.queries import DraftReadFailure, find_shared_draft
from .catalog_models import ManagedToolInventoryAvailable
from .evidence import authored_description_row, read_authored_description, read_tool_inventory, tool_catalog_row
from .http_authentication import PortableHttpAuthenticationError, PortableHttpAuthorizationUnavailable
from .http_authentication_store import DatabasePortableHttpAuthenticationStore
from .http_binding_store import HTTP_BINDINGS, emit_provider_change
from .http_inventory import HTTP_INVENTORY
from .inventory_store import read_target_inventory
from .pinned_source import (
    EffectivePortablePin,
    PinnedTargets,
    PinnedPortableSource,
    _InvalidPinIdentity,
    find_effective_pin_metadata,
    find_managed_connector,
    find_pinned_revision,
)
from .readiness_ports import SavedConfigurationGeneration
from .readiness_store import install_ready_generation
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
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, _InvalidPinIdentity):
        result = _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return _require_revision_read(result)


class DatabaseRevisionApplicationStore:
    def __init__(self, database: Database, http_store: DatabasePortableHttpAuthenticationStore) -> None:
        self._database = database
        self._http_store = http_store

    async def read_snapshot(self, connector_id: UUID) -> RevisionApplySnapshot:
        return await _read_revision(self._database, connector_id, partial(_find_application_snapshot, http_store=self._http_store))

    async def switch(self, revision: PreparedRevisionSwitch) -> None:
        connector_id = revision.previous.connector_id
        write_started = False
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                if await portable_authoring_disabled_in_session(session):
                    raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
                managed, current = _require_revision_read(await _find_snapshot_metadata(session, connector_id, self._http_store))
                if not await _pinned_revision_available(session, current.active_pin.revision):
                    raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
                if current.active_pin != revision.previous.active_pin:
                    raise RevisionApplyError(RevisionApplyErrorCode.STALE)
                if current != revision.previous:
                    raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
                await _verify_switch(session, current, revision)
                write_started = True
                await _write_switch(session, managed, revision)
                declarations = revision.catalog.targets.for_kind(HTTP_INVENTORY).declarations
                await self._http_store.replace_in_session(
                    session, connector_id, current.authentication, revision.candidate.revision.revision_id,
                    declarations, revision.http_authentication,
                )
                await install_ready_generation(session, connector_id)
                retained_targets = {target.target_id for target in declarations}
                await emit_provider_change(
                    session, connector_id,
                    providers=((key, value.authentication_type) for key, value in revision.http_authentication.items()),
                    revoked=tuple(sorted(current.authentication.configured.keys() - retained_targets)),
                )
        except (PersistenceDecodingError, _InvalidPinIdentity, PortableHttpAuthorizationUnavailable, PortableHttpAuthenticationError):
            failure = RevisionApplyErrorCode.UNAVAILABLE
        except (PersistenceBusyError, PersistenceOperationError):
            failure = RevisionApplyErrorCode.WRITE_UNCONFIRMED if write_started else RevisionApplyErrorCode.UNAVAILABLE
        else:
            return
        raise RevisionApplyError(failure) from None


class DatabaseRevisionReviewStore:
    def __init__(self, database: Database, http_store: DatabasePortableHttpAuthenticationStore) -> None:
        self._database = database
        self._http_store = http_store

    async def read_status(self, connector_id: UUID, *, authoring_enabled: bool) -> PortableRevisionStatus:
        return await _read_revision(self._database, connector_id, partial(_find_status, authoring_enabled=authoring_enabled))

    async def read_review_snapshot(self, connector_id: UUID) -> RevisionReviewSnapshot:
        return await _read_revision(self._database, connector_id, partial(_find_review_snapshot, http_store=self._http_store))


async def _find_status(
    session: ReadSession, connector_id: UUID, *, authoring_enabled: bool,
) -> PortableRevisionStatus | _RevisionReadFailure:
    managed = await find_managed_connector(session, connector_id)
    if not isinstance(managed, ManagedConnectorRow):
        return _RevisionReadFailure.CONNECTOR_MISSING
    pin = await find_effective_pin_metadata(session, managed)
    if not isinstance(pin, EffectivePortablePin):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    publication = await _read_publication(session, connector_id)
    published = publication is not None and publication.published
    active = pin.revision.revision_id
    candidate = (
        await _read_distinct_shared_head(session, pin.revision.draft_id, active)
        if published and authoring_enabled else CandidateAvailability.NO_CANDIDATE
    )
    if isinstance(candidate, _RevisionReadFailure):
        return candidate
    return PortableRevisionStatus(active, candidate, published, authoring_enabled)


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
        Query(Equals(PUBLICATION_STATE_CONNECTOR_ID, portable_permission_id(connector_id)), PUBLICATION_STATE_PROJECTION, Unordered()),
    )


async def _find_application_snapshot(
    session: ReadSession, connector_id: UUID, *, http_store: DatabasePortableHttpAuthenticationStore,
) -> RevisionApplySnapshot | _RevisionReadFailure:
    result = await _find_snapshot_metadata(session, connector_id, http_store)
    if isinstance(result, _RevisionReadFailure):
        return result
    _, snapshot = result
    if not await _pinned_revision_available(session, snapshot.active_pin.revision):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    return snapshot


async def _pinned_revision_available(session: ReadSession, receipt: DraftReceipt) -> bool:
    try:
        return isinstance(await find_pinned_revision(session, receipt), PinnedPortableSource)
    except UnicodeEncodeError:
        return False


async def _find_review_snapshot(
    session: ReadSession, connector_id: UUID, *, http_store: DatabasePortableHttpAuthenticationStore,
) -> RevisionReviewSnapshot | _RevisionReadFailure:
    result = await _find_snapshot_metadata(session, connector_id, http_store)
    if isinstance(result, _RevisionReadFailure):
        return result
    _, snapshot = result
    policies = tuple([
        await _read_tool_policy(session, connector_id, name)
        for name in sorted(tool.operation_name for tool in snapshot.tools)
    ])
    return RevisionReviewSnapshot(snapshot, policies)


async def _find_snapshot_metadata(
    session: ReadSession, connector_id: UUID, http_store: DatabasePortableHttpAuthenticationStore,
) -> tuple[ManagedConnectorRow, RevisionApplySnapshot] | _RevisionReadFailure:
    managed = await find_managed_connector(session, connector_id)
    if not isinstance(managed, ManagedConnectorRow):
        return _RevisionReadFailure.CONNECTOR_MISSING
    published = await _read_publication(session, connector_id)
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE, Query(Equals(CONFIGURATION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    if published is None or not published.published or readiness is None or not readiness.ready or configuration is None:
        return _RevisionReadFailure.INELIGIBLE_EVIDENCE
    inventory = await read_tool_inventory(session, managed.connector_id)
    if not isinstance(inventory, ManagedToolInventoryAvailable) or not inventory.tools:
        return _RevisionReadFailure.INELIGIBLE_EVIDENCE
    if await read_authored_description(session, managed.connector_id) is None:
        return _RevisionReadFailure.INELIGIBLE_EVIDENCE
    pin = await find_effective_pin_metadata(session, managed)
    if not isinstance(pin, EffectivePortablePin):
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    try:
        generation = UUID(readiness.generation)
    except ValueError:
        return _RevisionReadFailure.UNAVAILABLE_EVIDENCE
    targets = await read_target_inventory(session, connector_id, pin.revision.revision_id, inventory)
    authentication = await http_store.read_for_scope(session, connector_id, PinnedTargets(pin, targets))
    return managed, RevisionApplySnapshot(
        connector_id, pin, managed.declared_connector_id, inventory.tools, published.revision,
        SavedConfigurationGeneration(generation, dict(configuration.configuration.root)),
        managed.configuration_schema_json, authentication, targets,
        await HTTP_BINDINGS.revision_generations(session, connector_id, pin.revision.revision_id),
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
    if not await _pinned_revision_available(session, candidate):
        raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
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
            row=tool_catalog_row(identifier, catalog),
        ),
    )
    await session.upsert(
        MANAGED_CAPABILITY_DESCRIPTION_TABLE,
        UpsertCommand(
            key=ManagedCapabilityDescriptionKey(connector_id=identifier),
            row=authored_description_row(identifier, catalog.capability_description),
        ),
    )
