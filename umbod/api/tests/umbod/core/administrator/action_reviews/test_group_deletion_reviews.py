from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.action_reviews import (
    ActionReviews, GroupReview, Reservation, ReviewActor, ReviewDecision, create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import ReviewRow
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupRevisionConflict, PreparedGroupDeletion, RegisterGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.system_settings.provider_exposure import InternalExposureSettings
from umbod.core.tool_exposure import Exposure, ProviderExposure


_GROUP = RegisterGroupMetadata(group_id=" Team/One ", label="Team", description="Private metadata")
_INITIATOR = ReviewActor("initiator", "issuer")
_OTHER = ReviewActor("other", "issuer")


def test_persisted_group_review_keeps_its_original_binding() -> None:
    row = ReviewRow.model_validate_json("""
        {"interaction_id":"cafecafe-0000-4000-8000-000000000001","expires_at":1893456000,"target_key":"group:Team",
         "payload":{"purpose":"admin_delete_group:v1","source":"workspace","initiator":{"subject":"admin","issuer":"issuer"},
         "client_id":"","challenge_digest":"","decision":"undecided","target":{"instance_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
         "group":{"group_id":"Team","label":"Team","revision":1,"description":""},"exposure_overrides":[]},
         "review":{"interaction_id":"cafecafe-0000-4000-8000-000000000001","operation":"delete_group",
         "mechanism":"browser_review","status":"pending","expires_at":"2030-01-01T00:00:00Z","mutation":"not_started",
         "next_action":"await_decision","consequences":["This permanently deletes the Umbod group and its group exposure overrides.",
         "The upstream identity provider group is not deleted."],"receipt":null,"target":{"group_id":"Team","label":"Team","revision":1}}}}
    """)
    assert isinstance(row.action.target, PreparedGroupDeletion)
    assert row.action.target.instance_id == "a" * 32
    assert isinstance(row.action.review, GroupReview) and row.action.review.status == "pending"


@pytest_asyncio.fixture
async def reviews() -> AsyncIterator[ActionReviews]:
    runtime = await prepared_inmemory_runtime()
    try:
        await create_group_management(runtime.database).create_group(_GROUP)
        yield create_action_reviews(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_group_lookup_and_decision_are_isolated_by_source_owner_and_operation(reviews: ActionReviews) -> None:
    target = await reviews.prepare_group(_GROUP.group_id, 1)
    assert isinstance(target, PreparedGroupDeletion)
    reservation = await reviews.reserve(target, _INITIATOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert isinstance(reservation, Reservation)
    interaction_id = reservation.attempt.interaction_id
    assert await reviews.inspect_mcp(interaction_id, _OTHER, "client") is None
    assert await reviews.inspect_mcp(interaction_id, _INITIATOR, "other") is None
    assert await reviews.decide_gui(interaction_id, _OTHER, ReviewDecision.APPROVE, operation="delete_connector") is None
    assert await reviews.inspect_mcp(interaction_id, _INITIATOR, "client") == reservation.attempt.review
    assert await reviews.prepare_group(_GROUP.group_id, 1) == target


@pytest.mark.asyncio
async def test_identical_replacement_invalidates_both_reservation_and_pending_approval(reviews: ActionReviews) -> None:
    target = await reviews.prepare_group(_GROUP.group_id, 1)
    assert isinstance(target, PreparedGroupDeletion)
    first = await reviews.prepare_workspace_group(_GROUP.group_id, 1, _INITIATOR)
    assert isinstance(first, GroupReview)
    assert await reviews.inspect_mcp(first.interaction_id, _INITIATOR, "") is None
    assert first.target.model_dump() == {"group_id": _GROUP.group_id, "label": _GROUP.label, "revision": 1}
    other = await reviews.prepare_workspace_group(_GROUP.group_id, 1, _OTHER)
    assert isinstance(other, GroupReview)
    completed = await reviews.decide_gui(other.interaction_id, _OTHER, ReviewDecision.APPROVE, operation="delete_group")
    assert isinstance(completed, GroupReview) and completed.receipt
    assert completed.receipt.model_dump() == {"group_id": _GROUP.group_id, "deleted": True}
    catalogue = create_group_management(reviews.database)
    assert await catalogue.create_group(_GROUP) == target.group

    worker = create_action_reviews(reviews.database, registry=DEFAULT_TARGET_REGISTRY)
    assert await worker.reserve(target, _INITIATOR, "client", Mechanism.FORM_CONFIRMATION, "challenge") == GroupRevisionConflict()
    stale = await worker.decide_gui(first.interaction_id, _INITIATOR, ReviewDecision.APPROVE, operation="delete_group")
    assert stale and stale.status == "stale" and stale.receipt is None
    assert await reviews.inspect(first.interaction_id) == stale
    assert await catalogue.list_groups() == (target.group,)


_DIRECT = {_GROUP.group_id: Exposure(mode="direct")}


@pytest.mark.asyncio
@pytest.mark.parametrize("before,after", [
    ({}, _DIRECT),
    (_DIRECT, {_GROUP.group_id: Exposure(mode="deferred")}),
    (_DIRECT, {}),
])
async def test_exposure_drift_invalidates_approval_without_removing_overrides(
    reviews: ActionReviews, before: dict[str, Exposure], after: dict[str, Exposure],
) -> None:
    settings = InternalExposureSettings(reviews.database, "direct")
    await seed_provider_exposure(reviews.database, {"internal:filesystem": ProviderExposure(groups=before)})
    pending = await reviews.prepare_workspace_group(_GROUP.group_id, 1, _INITIATOR)
    assert isinstance(pending, GroupReview) and "rejection" not in pending.model_dump()
    await seed_provider_exposure(reviews.database, {"internal:filesystem": ProviderExposure(groups=after)})
    changed = await settings.read("filesystem")
    assert changed.policy.groups == after

    stale = await reviews.decide_gui(pending.interaction_id, _OTHER, ReviewDecision.APPROVE, operation="delete_group")
    assert isinstance(stale, GroupReview) and stale.status == "stale" and stale.receipt is None
    assert stale.rejection == "group_revision_conflict"
    assert await reviews.inspect(pending.interaction_id) == stale
    assert await settings.read("filesystem") == changed
    assert isinstance(await reviews.prepare_group(_GROUP.group_id, 1), PreparedGroupDeletion)
