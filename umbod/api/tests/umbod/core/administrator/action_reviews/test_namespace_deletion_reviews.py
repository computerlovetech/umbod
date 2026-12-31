import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.action_reviews import (
    ACTION_REVIEWS, ActionReviews, NamespaceReceipt, NamespaceReview, Reservation, ReviewActor, ReviewDecision,
    create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import INTERACTION_ID, ReviewRow
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace, NamespaceDeletionRejection, PreparedNamespaceDeletion, SharedNamespaceView,
)
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import AllFields, Equals, Query, Unordered


_ISSUER = "filesystem"
_ACTOR = ReviewActor("admin", "identity")
type Case = tuple[ActionReviews, SharedNamespaceView]


@pytest_asyncio.fixture
async def case() -> AsyncIterator[Case]:
    runtime = await prepared_inmemory_runtime()
    try:
        view = await DatabaseNamespaceRegistry(runtime.database).create(
            CreateSharedNamespace(name="Team", description="Private"), _ISSUER,
        )
        assert isinstance(view, SharedNamespaceView)
        yield create_action_reviews(runtime.database, namespace_issuer=_ISSUER, registry=DEFAULT_TARGET_REGISTRY), view
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_workers_recover_one_committed_namespace_receipt(case: Case) -> None:
    reviews, view = case
    worker = create_action_reviews(reviews.database, namespace_issuer=_ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    pending = await reviews.prepare_workspace_namespace(view.id, view.revision, view.root_revision, _ACTOR)
    assert isinstance(pending, NamespaceReview)
    assert pending.target.model_dump() == {
        "namespace_id": view.id, "name": view.name, "revision": view.revision, "root_revision": view.root_revision,
    }
    assert "rejection" not in pending.model_dump()
    interaction = pending.interaction_id
    assert await worker.inspect_mcp(interaction, _ACTOR, "") is None
    assert await worker.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_group") is None
    first, second = await asyncio.gather(*(
        service.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_namespace")
        for service in (reviews, worker)
    ))
    assert first == second == await reviews.inspect(interaction)
    assert isinstance(first, NamespaceReview) and first.status == "completed"
    assert first.receipt == NamespaceReceipt(namespace_id=view.id, deleted=True)
    assert await DatabaseNamespaceRegistry(reviews.database).list() == []


@pytest.mark.asyncio
async def test_persisted_namespace_review_rejects_mismatched_target_and_receipt(case: Case) -> None:
    reviews, view = case
    pending = await reviews.prepare_workspace_namespace(view.id, view.revision, view.root_revision, _ACTOR)
    assert isinstance(pending, NamespaceReview)
    interaction = pending.interaction_id
    await reviews.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_namespace")
    async with reviews.database.read_session() as session:
        row = await session.find_one(
            ACTION_REVIEWS, Query(Equals(INTERACTION_ID, str(interaction)), AllFields(), Unordered()),
        )
    assert row and row.target_key == f"namespace:{view.id}"
    assert ReviewRow.model_validate(row.model_dump()) == row
    for field, change in (
        ("target", {"root_revision": view.root_revision + 1}),
        ("target", {"revision": True}),
        ("receipt", {"namespace_id": uuid4()}),
        ("receipt", {"deleted": 1}),
    ):
        data = row.model_dump()
        data["payload"]["review"][field].update(change)
        with pytest.raises(ValidationError):
            ReviewRow.model_validate(data)


@pytest.mark.asyncio
async def test_executing_worker_cannot_use_persisted_namespace_issuer_as_authority(case: Case) -> None:
    reviews, view = case
    target = await reviews.prepare_namespace(view.id, view.revision, view.root_revision)
    assert isinstance(target, PreparedNamespaceDeletion)
    worker = create_action_reviews(reviews.database, registry=DEFAULT_TARGET_REGISTRY)
    denied = await worker.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert denied == NamespaceDeletionRejection(code="namespace_unavailable")
    reserved = await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert isinstance(reserved, Reservation) and reserved.created
    interaction = reserved.attempt.interaction_id
    assert await reviews.inspect_mcp(interaction, _ACTOR, "other") is None
    stale = await worker.decide_gui(interaction, _ACTOR, ReviewDecision.APPROVE, operation="delete_namespace")
    assert isinstance(stale, NamespaceReview) and stale.status == "stale" and stale.receipt is None
    assert stale.rejection == "namespace_unavailable"
    assert await reviews.inspect(interaction) == stale
    assert await reviews.prepare_namespace(view.id, view.revision, view.root_revision) == target
