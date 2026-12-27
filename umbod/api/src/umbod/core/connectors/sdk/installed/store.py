from dataclasses import replace
from uuid import UUID, uuid4

from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, Equals, InsertCommand, NoFilter, Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)

from ..drafts import DraftAuthor, DraftReceipt
from ..drafts.store import insert_installed_revision
from ..managed.availability import emit_availability_change
from ..managed.configuration_schema import inactive_connector_snapshot
from ..managed.models import SdkConnectorSubmission
from ..managed.pinned_source import pinned_revision_available, read_managed_connector
from ..managed.schema import (
    CONFIGURATION_GENERATIONS, MANAGED_ACTIVE_REVISION_TABLE, MANAGED_READINESS_TABLE, READINESS_CONNECTOR_ID,
    ConfigurationGeneration, ManagedActiveRevision, ManagedConfigurationKey, ManagedReadinessKey,
)
from ..managed.store import insert_inactive_submission
from ..source import as_bundle, source_digest
from .models import (
    DeliveryFailure, InstalledBatch, InstalledDelivery, InstalledKey, InstalledOrigin, InstalledOriginUnavailable, NoCandidate,
    ReconcileResult,
)
from .queries import SYSTEM_ISSUER, SYSTEM_SUBJECT, decode_origin, installed_origin, installed_pin
from .schema import FENCE, INSTALLATIONS, SINGLETON, FenceKey, FenceRow, InstallationKey, InstallationRow

_ACTOR = DraftAuthor(SYSTEM_ISSUER, SYSTEM_SUBJECT)
_FENCE = FenceKey(singleton="selection")


class AssociationChanged(Exception):
    pass


async def _mappings(session: ReadSession) -> dict[InstalledKey, InstalledOrigin]:
    rows = await session.find_many(INSTALLATIONS, Query(NoFilter(), AllFields(), Unordered()))
    return {origin.key: origin for origin in map(decode_origin, rows)}


class DatabaseInstalledStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def draft_ids(self) -> dict[InstalledKey, UUID]:
        async with self._database.read_session() as session:
            mappings = await _mappings(session)
        return {key: origin.draft_id for key, origin in mappings.items()}

    async def reconcile(self, batch: InstalledBatch) -> ReconcileResult:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                current = await session.find_one(FENCE, Query(Equals(SINGLETON, _FENCE.singleton), AllFields(), Unordered()))
                proposed = FenceRow(
                    singleton=_FENCE.singleton, generation=batch.generation, selection_sha256=batch.selection_sha256,
                    snapshot_sha256=batch.snapshot_sha256,
                )
                if current is not None and current.generation >= batch.generation:
                    if current.generation > batch.generation:
                        return ReconcileResult.STALE
                    return ReconcileResult.UNCHANGED if current == proposed else ReconcileResult.CONFLICT
                await _apply(session, batch)
                await session.upsert(FENCE, UpsertCommand(key=_FENCE, row=proposed))
        except AssociationChanged:
            raise
        except Exception:
            return ReconcileResult.UNAVAILABLE
        return ReconcileResult.APPLIED


async def _apply(session: DatabaseSession, batch: InstalledBatch) -> None:
    mappings = await _mappings(session)
    for outcome in batch.outcomes:
        if isinstance(outcome, InstalledDelivery) and outcome.key in mappings:
            if mappings[outcome.key].draft_id != outcome.revision.receipt.draft_id:
                raise AssociationChanged()
    for outcome in batch.outcomes:
        if outcome.key not in mappings:
            if isinstance(outcome, InstalledDelivery):
                origin = await _initial(session, outcome, batch.generation)
                await _save(session, origin)
                await emit_availability_change(session, origin.connector_id)
            continue
        previous = mappings.pop(outcome.key)
        if await installed_origin(session, previous.draft_id) != previous:
            raise InstalledOriginUnavailable()
        updated = await _update(session, previous, outcome, batch.generation)
        await _save(session, updated)
        if updated.selected != previous.selected:
            await emit_availability_change(session, previous.connector_id)
    for previous in mappings.values():
        if previous.selected:
            await _withdraw(session, previous, batch.generation)


async def _record(session: DatabaseSession, delivery: InstalledDelivery, *, initial: bool) -> None:
    revision = delivery.revision
    if not delivery.profile_id or source_digest(as_bundle(revision.source)).hex() != revision.receipt.source_sha256:
        raise InstalledOriginUnavailable()
    await insert_installed_revision(session, _ACTOR, revision, delivery.profile_id, initial=initial)


async def _initial(session: DatabaseSession, delivery: InstalledDelivery, generation: int) -> InstalledOrigin:
    receipt = delivery.revision.receipt
    snapshot = inactive_connector_snapshot(delivery.snapshot)
    await _record(session, delivery, initial=True)
    submission = SdkConnectorSubmission(receipt, delivery.profile_id, snapshot, _ACTOR)
    connector = await insert_inactive_submission(session, submission)
    active = ManagedActiveRevision(
        connector_id=str(connector.connector_id), revision_id=str(receipt.revision_id),
        source_sha256=receipt.source_sha256, profile_id=delivery.profile_id,
    )
    if not await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=active)):
        raise InstalledOriginUnavailable()
    return InstalledOrigin(delivery.key, receipt.draft_id, connector.connector_id, generation, True, "current", NoCandidate.NONE)


async def _update(
    session: DatabaseSession, previous: InstalledOrigin, outcome: InstalledDelivery | DeliveryFailure, generation: int,
) -> InstalledOrigin:
    failed = replace(previous, generation=generation, status="failed", candidate=NoCandidate.NONE)
    if isinstance(outcome, DeliveryFailure):
        return failed
    managed = await read_managed_connector(session, previous.connector_id)
    if outcome.snapshot.connector_id != managed.declared_connector_id:
        return failed
    receipt = outcome.revision.receipt
    active = await installed_pin(session, previous)
    if not await pinned_revision_available(session, active):
        return failed
    if active.source_sha256 == receipt.source_sha256:
        return replace(failed, selected=True, status="current")
    candidate = previous.candidate
    if isinstance(candidate, DraftReceipt) and candidate.source_sha256 == receipt.source_sha256:
        if not await pinned_revision_available(session, candidate):
            return failed
        return replace(previous, generation=generation)
    inactive_connector_snapshot(outcome.snapshot)
    await _record(session, outcome, initial=False)
    return replace(previous, selected=True, generation=generation, status="pending", candidate=receipt)


async def _withdraw(session: DatabaseSession, previous: InstalledOrigin, generation: int) -> None:
    if await installed_origin(session, previous.draft_id) != previous:
        raise InstalledOriginUnavailable()
    await _save(session, replace(previous, generation=generation, selected=False, status="current", candidate=NoCandidate.NONE))
    connector = str(previous.connector_id)
    token = str(uuid4())
    await session.upsert(CONFIGURATION_GENERATIONS, UpsertCommand(
        key=ManagedConfigurationKey(connector_id=connector),
        row=ConfigurationGeneration(connector_id=connector, generation=token),
    ))
    readiness = await session.find_one(
        MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, connector), AllFields(), Unordered()),
    )
    if readiness is not None:
        await session.upsert(MANAGED_READINESS_TABLE, UpsertCommand(
            key=ManagedReadinessKey(connector_id=connector), row=readiness.model_copy(update={"generation": token}),
        ))
    await emit_availability_change(session, previous.connector_id)


async def _save(session: DatabaseSession, origin: InstalledOrigin) -> None:
    key = InstallationKey(name=origin.key.name, directory=origin.key.directory)
    candidate = origin.candidate
    row = InstallationRow(
        name=key.name, directory=key.directory, draft_id=str(origin.draft_id), connector_id=str(origin.connector_id),
        generation=origin.generation, selected=origin.selected, status=origin.status,
        candidate_id=str(candidate.revision_id) if isinstance(candidate, DraftReceipt) else "",
        candidate_sha256=candidate.source_sha256 if isinstance(candidate, DraftReceipt) else "",
    )
    await session.upsert(INSTALLATIONS, UpsertCommand(key=key, row=row))


async def consume_candidate(session: DatabaseSession, candidate: DraftReceipt) -> None:
    origin = await installed_origin(session, candidate.draft_id)
    if not isinstance(origin, InstalledOrigin) or not origin.selected or origin.candidate != candidate:
        raise InstalledOriginUnavailable()
    if not await pinned_revision_available(session, candidate):
        raise InstalledOriginUnavailable()
    await _save(session, replace(origin, status="current", candidate=NoCandidate.NONE))
