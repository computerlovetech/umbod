from asyncio import Event, create_task, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.support.skill_grant_persistence import (
    preview_skills,
    publish_skills,
    register_skill_group,
)
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    skill_source_definition,
)
from umbod.core.administrator.action_reviews import (
    ReviewActor,
    ReviewDecision,
    SkillSourceReview,
    create_action_reviews,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    NoFilter,
    PersistenceOperationError,
    Query,
    TransactionMode,
    Unordered,
)
from umbod.core.skills import SkillImportConflict, SkillRef, SkillSourceReadFailure
from umbod.core.skills.configuration import ConfiguredSkillSource, GitHubSourceConfig
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.setup import (
    Closed,
    CreateSource,
    Pending,
    Saved,
    SetupFailure,
    SkillSourceSetup,
    UpdateSource,
)
from umbod.core.skills.setup_schema import Decision, SKILL_SOURCE_SETUP_TABLE
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Checker:
    def __init__(self) -> None:
        self.calls: list[GitHubSourceConfig] = []
        self.started = Event()
        self.resume = Event()
        self.resume.set()
        self.result: Literal[True] | SkillSourceReadFailure = True

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        self.calls.append(config)
        self.started.set()
        await self.resume.wait()
        return self.result


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def setup(database: Database, clock: Clock) -> SkillSourceSetup:
    return SkillSourceSetup(database, clock, registry=DEFAULT_TARGET_REGISTRY)


_CREATE = CreateSource(action="create", source=skill_source_definition("main"))
_EDITED = skill_source_definition("release")


def _update(target: ConfiguredSkillSource) -> UpdateSource:
    return UpdateSource(
        action="update",
        source_id=target.id,
        expected_configuration_version=target.configuration_version,
        source=_EDITED,
    )


def test_proposals_reject_secret_fields() -> None:
    raw = _CREATE.model_dump(mode="json")
    raw["source"]["config"]["access"]["private_key"] = "forbidden"
    with pytest.raises(ValidationError):
        CreateSource.model_validate(raw)


@pytest.mark.asyncio
async def test_instance_key_replays_exact_request_across_administrators_and_services(
    setup: SkillSourceSetup, database: Database, clock: Clock
) -> None:
    key = uuid4()
    pending = await setup.prepare("initiator", key, _CREATE)
    assert isinstance(pending, Pending)
    assert pending.expires_at == clock.now + timedelta(minutes=15)
    other = SkillSourceSetup(database, clock, registry=DEFAULT_TARGET_REGISTRY)
    assert await other.prepare("reviewer", key, _CREATE) == pending
    assert (
        await other.prepare(
            "reviewer", key, CreateSource(action="create", source=_EDITED)
        )
        is SetupFailure.CONFLICT
    )
    assert await other.recover(key) == pending
    assert await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).list_sources() == ()
    assert "initiator" not in pending.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_decision_is_single_use_and_both_actor_identities_stay_internal(
    setup: SkillSourceSetup, database: Database, cancel: bool
) -> None:
    key = uuid4()
    pending = await setup.prepare("initiator", key, _CREATE)
    assert isinstance(pending, Pending)
    checker = Checker()
    if cancel:
        result = await setup.cancel("reviewer", pending.setup_id)
        assert result == Closed(setup_id=pending.setup_id, status="cancelled")
    else:
        result = await setup.approve("reviewer", pending.setup_id, _EDITED, checker)
        assert isinstance(result, Saved)
        assert checker.calls == [_EDITED.config]
        assert await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).list_sources() == (
            ConfiguredSkillSource(
                id=result.source_id, configuration_version=1, source=_EDITED
            ),
        )
    assert (
        await setup.approve("third", pending.setup_id, _CREATE.source, checker)
        == (result if cancel else SetupFailure.ALREADY_SAVED)
    )
    assert await setup.cancel("third", pending.setup_id) == result
    assert await setup.prepare("third", key, _CREATE) == result
    assert await setup.recover(key) == result
    assert checker.calls == ([] if cancel else [_EDITED.config])
    assert "initiator" not in result.model_dump_json()
    assert "reviewer" not in result.model_dump_json()
    async with database.read_session() as session:
        row = await session.find_one(
            SKILL_SOURCE_SETUP_TABLE, Query(NoFilter(), AllFields(), Unordered())
        )
    assert row is not None
    assert row.record.initiator_digest == "initiator"
    assert row.record.decision == Decision(actor_digest="reviewer")
    assert "repository_url" not in row.record.model_dump_json()


@pytest.mark.asyncio
async def test_expired_review_is_retained_for_one_day_then_key_released(
    setup: SkillSourceSetup, clock: Clock
) -> None:
    key = uuid4()
    pending = await setup.prepare("initiator", key, _CREATE)
    assert isinstance(pending, Pending)
    clock.now = pending.expires_at
    checker = Checker()
    expired = Closed(setup_id=pending.setup_id, status="expired")
    assert await setup.approve("other", pending.setup_id, _EDITED, checker) == expired
    assert checker.calls == []
    clock.now += timedelta(hours=24, seconds=-1)
    assert await setup.recover(key) == expired
    clock.now += timedelta(seconds=1)
    assert await setup.status(pending.setup_id) is SetupFailure.NOT_FOUND
    assert await setup.recover(key) is SetupFailure.NOT_FOUND
    fresh = await setup.prepare("other", key, _CREATE)
    assert isinstance(fresh, Pending) and fresh.setup_id != pending.setup_id


@pytest.mark.asyncio
async def test_access_denial_preserves_pending_review(
    setup: SkillSourceSetup, database: Database
) -> None:
    pending = await setup.prepare("initiator", uuid4(), _CREATE)
    assert isinstance(pending, Pending)
    checker = Checker()
    checker.result = SkillSourceReadFailure.ACCESS_DENIED
    assert (
        await setup.approve("reviewer", pending.setup_id, _EDITED, checker)
        is checker.result
    )
    assert await setup.status(pending.setup_id) == pending
    assert await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).list_sources() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("deleted", [False, True])
async def test_stale_targets_and_saved_receipts_never_authorize_another_write(
    setup: SkillSourceSetup, database: Database, saved: bool, deleted: bool
) -> None:
    target = await configure_skill_source(database)
    proposal = _update(target)
    key = uuid4()
    pending = await setup.prepare("initiator", key, proposal)
    assert isinstance(pending, Pending)
    if saved:
        receipt = await setup.approve("reviewer", pending.setup_id, _EDITED, Checker())
        assert isinstance(receipt, Saved)
        assert receipt.configuration_version == 2
    store = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    version = 2 if saved else 1
    if deleted:
        reviews = create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY)
        actor = ReviewActor("reviewer", "issuer")
        review = await reviews.prepare_workspace_skill_source(target.id, version, actor)
        assert isinstance(review, SkillSourceReview)
        result = await reviews.decide_gui(
            review.interaction_id, actor, ReviewDecision.APPROVE, operation=review.operation
        )
        assert isinstance(result, SkillSourceReview) and result.status == "completed"
    else:
        assert isinstance(
            await store.replace(target.id, version, skill_source_definition("next")),
            ConfiguredSkillSource,
        )
    changed = Closed(setup_id=pending.setup_id, status="changed")
    assert await setup.prepare("initiator", uuid4(), proposal) is SetupFailure.CHANGED
    assert await setup.status(pending.setup_id) == changed
    assert await setup.recover(key) == changed
    assert await setup.prepare("initiator", key, proposal) == changed
    checker = Checker()
    assert (
        await setup.approve("reviewer", pending.setup_id, _EDITED, checker) == changed
    )
    assert checker.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["cancelled", "expired", "changed", "saved"])
async def test_authoritative_recheck_after_access_io(
    database: Database, setup: SkillSourceSetup, clock: Clock, race: str
) -> None:
    target = await configure_skill_source(database)
    pending = await setup.prepare("initiator", uuid4(), _update(target))
    assert isinstance(pending, Pending)
    checker = Checker()
    checker.resume.clear()
    task = create_task(setup.approve("reviewer", pending.setup_id, _EDITED, checker))
    store = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    try:
        await wait_for(checker.started.wait(), 2)
        if race == "cancelled":
            await wait_for(setup.cancel("other", pending.setup_id), 2)
        elif race == "expired":
            clock.now = pending.expires_at
        elif race == "changed":
            await wait_for(
                store.replace(target.id, 1, skill_source_definition("next")), 2
            )
        else:
            await wait_for(
                setup.approve(
                    "other",
                    pending.setup_id,
                    skill_source_definition("winner"),
                    Checker(),
                ),
                2,
            )
        before = await store.get(target.id)
    finally:
        checker.resume.set()
        result = await wait_for(task, 2)
    if race == "saved":
        assert result is SetupFailure.ALREADY_SAVED
        assert isinstance(await setup.status(pending.setup_id), Saved)
    else:
        assert isinstance(result, Closed) and result.status == race
    assert await store.get(target.id) == before


@pytest.mark.asyncio
async def test_selector_edit_removes_grants_and_pending_preview(
    database: Database, setup: SkillSourceSetup
) -> None:
    target = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, target, "live", "triage")
    group = await register_skill_group(database, "group")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    assert (
        await grants.grant(group, SkillRef(source_id=target.id, name="triage")) is True
    )
    preview = await preview_skills(snapshots, target, "staged", "triage")
    pending = await setup.prepare("initiator", uuid4(), _update(target))
    assert isinstance(pending, Pending)
    assert await setup.approve("other", pending.setup_id, _EDITED, Checker()) == Saved(
        setup_id=pending.setup_id,
        status="saved",
        source_id=target.id,
        configuration_version=2,
    )
    assert await grants.list_for_group(group) == ()
    assert isinstance(
        await snapshots.approve_candidate(str(target.id), preview.candidate_id),
        SkillImportConflict,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True])
async def test_uncertain_commit_recovers_receipt_or_rolled_back_review(
    database: Database,
    setup: SkillSourceSetup,
    monkeypatch: pytest.MonkeyPatch,
    committed: bool,
) -> None:
    pending = await setup.prepare("initiator", uuid4(), _CREATE)
    assert isinstance(pending, Pending)
    session = database.session

    @asynccontextmanager
    async def interrupted(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            if not committed:
                raise PersistenceOperationError
        raise PersistenceOperationError

    class InterruptAfterCheck:
        async def verify_access(self, config: GitHubSourceConfig) -> Literal[True]:
            monkeypatch.setattr(database, "session", interrupted)
            return True

    result = await setup.approve(
        "reviewer", pending.setup_id, _EDITED, InterruptAfterCheck()
    )
    assert result is SetupFailure.UNCONFIRMED
    monkeypatch.undo()
    current = await setup.status(pending.setup_id)
    sources = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).list_sources()
    if committed:
        assert isinstance(current, Saved)
        assert sources == (
            ConfiguredSkillSource(
                id=current.source_id, configuration_version=1, source=_EDITED
            ),
        )
    else:
        assert current == pending
        assert sources == ()
