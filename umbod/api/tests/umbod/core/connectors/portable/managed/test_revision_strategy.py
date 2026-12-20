from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from uuid import UUID

import pytest
import pytest_asyncio
from umbod_sdk.connectors.api.targets import TargetKindId

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.portable_revision_application import AUTHOR, RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.revision_registry import RevisionStrategies, RevisionTargetStrategy
from umbod.core.connectors.portable.managed.pinned_source import PinnedTargets
from umbod.core.connectors.portable.managed.revision_application import (
    PortableRevisionApplication, RevisionApplyError, RevisionApplyErrorCode, check_revision_evidence,
)
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionApplicationStore, DatabaseRevisionReviewStore
from umbod.core.connectors.portable.managed.revision_inspection import PortableRevisionInspection
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReview, RevisionDisposition
from umbod.core.connectors.portable.managed.revision_strategy import (
    InvalidReplacements, NoRevisionDependencies, RevisionContext, RevisionRequest, TargetRevisionPlan, TargetRevisionUnavailable,
)
from umbod.core.connectors.portable.managed.target_inventory import InventoryRegistry, TargetInventory
from umbod.core.persistence import DatabaseSession, ReadSession, TransactionMode


@dataclass(frozen=True, slots=True, kw_only=True)
class _LookupRequest(RevisionRequest):
    edition: int


@dataclass(frozen=True, slots=True)
class _LookupWrite:
    edition: int
    writes: list[tuple[str, DatabaseSession]]

    async def replace(self, session: DatabaseSession) -> None:
        self.writes.append(("replace", session))

    async def emit_provider_changes(self, session: DatabaseSession) -> None:
        self.writes.append(("notify", session))
        if self.edition == 2:
            raise TargetRevisionUnavailable()


@dataclass(frozen=True, slots=True)
class _LookupEvidence:
    edition: int
    targets: TargetInventory
    writes: list[tuple[str, DatabaseSession]] = field(compare=False)

    def matches(self, targets: TargetInventory) -> bool:
        return self.targets == targets

    def plan(self, context: RevisionContext) -> TargetRevisionPlan[_LookupRequest, int]:
        def prepare(command: _LookupRequest) -> _LookupWrite | InvalidReplacements:
            if command.edition != self.edition:
                return InvalidReplacements()
            return _LookupWrite(command.edition, self.writes)

        if self.edition == 0:
            return TargetRevisionPlan("", NoRevisionDependencies(), prepare)
        return TargetRevisionPlan(f"{context.connector_id}:{self.edition}", self.edition, prepare)


@dataclass
class _LookupStrategy:
    edition: int
    writes: list[tuple[str, DatabaseSession]]

    async def read(self, session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> _LookupEvidence:
        return _LookupEvidence(self.edition, scope.targets, self.writes)


async def _enabled() -> bool:
    return True


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[RevisionApplyScenario]:
    persistence = await prepared_inmemory_runtime()
    try:
        yield RevisionApplyScenario(persistence.database, RevisionTestRuntime())
    finally:
        await persistence.shutdown()


@pytest.mark.asyncio
async def test_lookup_strategy_drives_review_validation_and_transactional_writes(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    strategy = _LookupStrategy(2, [])
    inspection = PortableRevisionInspection(scenario.drafts, scenario.validation)
    review = PortableRevisionReview(DatabaseRevisionReviewStore(scenario.database, strategy), inspection, _enabled)
    store = DatabaseRevisionApplicationStore(scenario.database, strategy)
    application = PortableRevisionApplication(store, inspection, scenario.runtime)
    request = _LookupRequest(command.connector_id, command.candidate_revision_id, original.revision_id, edition=1)
    report = await review.inspect(AUTHOR, request)
    assert report.dependencies == 2
    assert report.disposition == RevisionDisposition.BROWSER_REVIEW
    assert report.review_id == f"{command.connector_id}:2"
    reviewed = replace(request, review_id=f"{command.connector_id}:2")
    with pytest.raises(RevisionApplyError) as rejected:
        await application.apply(AUTHOR, reviewed)
    assert rejected.value.code == RevisionApplyErrorCode.INCOMPATIBLE
    assert not strategy.writes
    before = await store.read_snapshot(command.connector_id)
    with pytest.raises(RevisionApplyError) as failed:
        await application.apply(AUTHOR, replace(reviewed, edition=2))
    assert failed.value.code == RevisionApplyErrorCode.UNAVAILABLE
    assert await store.read_snapshot(command.connector_id) == before
    assert [action for action, _ in strategy.writes] == ["replace", "notify"]
    assert strategy.writes[0][1] is strategy.writes[1][1]
    strategy.edition = 3
    applied = await application.apply(AUTHOR, replace(request, review_id=f"{command.connector_id}:3", edition=3))
    assert applied.active_revision_id == command.candidate_revision_id
    assert [action for action, _ in strategy.writes] == ["replace", "notify"] * 2


@pytest.mark.asyncio
async def test_lookup_evidence_is_rechecked_under_the_write_lock(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    strategy = _LookupStrategy(3, [])
    store = DatabaseRevisionApplicationStore(scenario.database, strategy)
    application = PortableRevisionApplication(
        store, PortableRevisionInspection(scenario.drafts, scenario.validation), scenario.runtime,
    )
    request = _LookupRequest(
        command.connector_id, command.candidate_revision_id, original.revision_id, f"{command.connector_id}:3", edition=3,
    )

    async def change_edition() -> None:
        strategy.edition = 4

    scenario.runtime.after_check = change_edition
    with pytest.raises(RevisionApplyError) as changed:
        await application.apply(AUTHOR, request)
    assert changed.value.code == RevisionApplyErrorCode.STATE_CHANGED
    assert not strategy.writes
    assert (await store.read_snapshot(command.connector_id)).active_pin.revision == original


@pytest.mark.asyncio
async def test_mixed_revision_validates_every_part_before_writing_in_one_session(scenario: RevisionApplyScenario) -> None:
    _, original, command = await prepare_apply_scenario(scenario)
    snapshot = await scenario.store.read_snapshot(command.connector_id)
    pair = await check_revision_evidence(
        PortableRevisionInspection(scenario.drafts, scenario.validation), AUTHOR, command, snapshot,
    )
    left = replace(HTTP_INVENTORY, kind=TargetKindId("lookup"))
    right = replace(HTTP_INVENTORY, kind=TargetKindId("search"))
    declaration = ManagedHttpTargetDeclaration(target_id="shared", description="Shared name")
    targets = TargetInventory((left.group((declaration,), ""), right.group((declaration,), "")))
    scope = PinnedTargets(snapshot.active_pin, targets)
    context = RevisionContext(pair, targets, command.connector_id, snapshot.configuration.generation, snapshot.publication_revision)
    first, second = _LookupStrategy(3, []), _LookupStrategy(4, [])
    registry = RevisionStrategies(
        InventoryRegistry((left, right)),
        (RevisionTargetStrategy(right, second), RevisionTargetStrategy(left, first)),
        lambda _identifier, parts: parts,
    )
    with pytest.raises(ValueError, match="Incomplete"):
        replace(registry, entries=(registry.entries[0],))
    request = _LookupRequest(command.connector_id, command.candidate_revision_id, original.revision_id, edition=3)
    async with scenario.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        evidence = await registry.read(session, command.connector_id, scope)
        plan = evidence.plan(context)
        assert plan.review == (3, 4)
        assert isinstance(plan.prepare(request), InvalidReplacements)
        assert not first.writes and not second.writes
        second.edition = 0
        incomplete = await registry.read(session, command.connector_id, scope)
        with pytest.raises(TargetRevisionUnavailable):
            incomplete.plan(context)
        second.edition = 3
        updated = (await registry.read(session, command.connector_id, scope)).plan(context)
        assert updated.review_id != plan.review_id
        writes = updated.prepare(replace(request, review_id=updated.review_id))
        assert not isinstance(writes, InvalidReplacements)
        await writes.replace(session)
        await writes.emit_provider_changes(session)
        assert first.writes == second.writes == [("replace", session), ("notify", session)]
