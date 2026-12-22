import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.skill_snapshot_persistence import configure_skill_source, preview_skill_snapshot
from umbod.core.administrator.action_reviews import (
    ACTION_REVIEWS, ActionReviews, ReviewActor, ReviewDecision, SkillSourceReceipt, SkillSourceReview,
    create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import INTERACTION_ID, ReviewRow
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.persistence import AllFields, Equals, Query, Unordered
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.deletion import SourceDeletionFailure, SourceDeletionTarget
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


_ACTOR = ReviewActor("admin", "identity")
type Case = tuple[ActionReviews, ConfiguredSkillSource, SkillSourceReview]


@pytest_asyncio.fixture
async def case() -> AsyncIterator[Case]:
    runtime = await prepared_inmemory_runtime()
    try:
        reviews = create_action_reviews(runtime.database)
        source = await configure_skill_source(runtime.database)
        pending = await reviews.prepare_workspace_skill_source(source.id, source.configuration_version, _ACTOR)
        assert isinstance(pending, SkillSourceReview)
        yield reviews, source, pending
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_workers_recover_one_bound_skill_source_receipt(case: Case) -> None:
    reviews, source, pending = case
    worker = create_action_reviews(reviews.database)
    interaction = pending.interaction_id
    assert await worker.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_namespace") is None
    first, second = await asyncio.gather(*(
        service.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_skill_source")
        for service in (reviews, worker)
    ))
    assert first == second == await reviews.inspect(interaction)
    assert isinstance(first, SkillSourceReview) and first.status == "completed"
    assert first.receipt == SkillSourceReceipt(source_id=source.id, deleted=True)
    assert await worker.prepare_skill_source(source.id, source.configuration_version) is SourceDeletionFailure.MISSING


@pytest.mark.asyncio
async def test_persisted_skill_source_review_rejects_mismatched_projection_and_receipt(case: Case) -> None:
    reviews, source, pending = case
    await reviews.decide_gui(pending.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation="delete_skill_source")
    async with reviews.database.read_session() as session:
        row = await session.find_one(
            ACTION_REVIEWS, Query(Equals(INTERACTION_ID, str(pending.interaction_id)), AllFields(), Unordered()),
        )
    assert row and row.target_key == f"skill_source:{source.id}"
    assert ReviewRow.model_validate_json(row.model_dump_json()) == row
    for field, change in (
        ("target", {"pending": uuid4()}),
        ("target", {"configuration_version": True}),
        ("target", {"grant_count": False}),
        ("receipt", {"source_id": uuid4()}),
        ("receipt", {"deleted": 1}),
    ):
        data = row.model_dump()
        data["payload"]["review"][field].update(change)
        with pytest.raises(ValidationError):
            ReviewRow.model_validate(data)


@pytest.mark.asyncio
async def test_preview_drift_blocks_reservation_and_marks_pending_approval_stale(case: Case) -> None:
    reviews, source, pending = case
    target = await reviews.prepare_skill_source(source.id, source.configuration_version)
    assert isinstance(target, SourceDeletionTarget)
    assert pending.target.model_dump() == target.model_dump(exclude={"grant_revision"})
    assert "rejection" not in pending.model_dump()
    await preview_skill_snapshot(DatabaseSkillSnapshotStore(reviews.database), source, "next")
    refused = await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert refused is SourceDeletionFailure.CHANGED
    stale = await reviews.decide_gui(pending.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation="delete_skill_source")
    assert isinstance(stale, SkillSourceReview) and stale.status == "stale"
    assert stale.rejection == "skill_source_changed" and stale.receipt is None
    assert stale.mutation == "not_started" and stale.next_action == "new_request"
    assert await reviews.inspect(pending.interaction_id) == stale
