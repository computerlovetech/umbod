from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.provider_group_mappings import set_mappings
from umbod.core.administrator.action_reviews import (
    ActionReviews, MappingResetReview, Reservation, ReviewActor, ReviewDecision, create_action_reviews,
)
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, TransactionMode
from umbod.core.system_settings.provider_group_mappings import (
    PreparedMappingReset, ProviderGroupMappingsRevisionConflict, create_provider_group_mappings_service,
)


pytestmark = pytest.mark.asyncio
_ACTOR = ReviewActor("admin", "identity")


@pytest_asyncio.fixture
async def reviews() -> AsyncIterator[ActionReviews]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield create_action_reviews(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
    finally:
        await runtime.shutdown()


async def test_identical_replacement_invalidates_reservation_and_native_approval(reviews: ActionReviews) -> None:
    service = create_provider_group_mappings_service(reviews.database)
    saved = await set_mappings(service, ())
    target = await reviews.prepare_mapping_reset(saved.revision)
    assert isinstance(target, PreparedMappingReset)
    reserved = await reviews.reserve(target, _ACTOR, "client", Mechanism.FORM_CONFIRMATION, "")
    assert isinstance(reserved, Reservation)
    reused = await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert reused == Reservation(reserved.attempt, False)

    assert await set_mappings(service, ()) == saved
    assert await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "") == ProviderGroupMappingsRevisionConflict()
    stale = await reviews.decide_native(reserved.attempt, ReviewDecision.APPROVE)
    assert isinstance(stale, MappingResetReview) and stale.status == "stale" and stale.receipt is None
    assert stale.rejection == "provider_group_mappings_revision_conflict"
    assert await reviews.inspect(stale.interaction_id) == stale
    assert await service.get("administrator") == saved


async def test_completed_reset_keeps_original_default_receipt_after_recreation(reviews: ActionReviews) -> None:
    service = create_provider_group_mappings_service(reviews.database)
    default = await service.get("administrator")
    saved = await set_mappings(service, ())
    pending = await reviews.prepare_workspace_mapping_reset(saved.revision, _ACTOR)
    assert isinstance(pending, MappingResetReview) and pending.target == saved
    assert "generation" not in pending.model_dump_json() and "rejection" not in pending.model_dump()
    completed = await reviews.decide_gui(pending.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation=pending.operation)
    assert isinstance(completed, MappingResetReview) and completed.receipt == default
    assert await service.get("administrator") == default

    await set_mappings(service, ())
    worker = create_action_reviews(reviews.database, registry=DEFAULT_TARGET_REGISTRY)
    assert await worker.decide_gui(pending.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation=pending.operation) == completed
    assert await service.get("administrator") == saved
    for field in ("target", "receipt"):
        payload = completed.model_dump(mode="json")
        payload[field]["revision"] = "0" * 64
        with pytest.raises(ValidationError):
            MappingResetReview.model_validate(payload)


async def test_receipt_write_failure_rolls_back_override_and_decision(reviews: ActionReviews) -> None:
    service = create_provider_group_mappings_service(reviews.database)
    saved = await set_mappings(service, ())
    pending = await reviews.prepare_workspace_mapping_reset(saved.revision, _ACTOR)
    assert isinstance(pending, MappingResetReview)

    @asynccontextmanager
    async def fail_receipt(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with reviews.database.session(mode=mode) as session:
            failing = Mock(wraps=session, spec=DatabaseSession)
            failing.upsert.side_effect = PersistenceOperationError("receipt unavailable")
            yield failing

    database = Mock(spec=Database)
    database.session.side_effect = fail_receipt
    with pytest.raises(PersistenceOperationError, match="receipt unavailable"):
        await replace(reviews, database=database).decide_gui(
            pending.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation=pending.operation,
        )
    assert await service.get("administrator") == saved
    assert await reviews.inspect(pending.interaction_id) == pending
