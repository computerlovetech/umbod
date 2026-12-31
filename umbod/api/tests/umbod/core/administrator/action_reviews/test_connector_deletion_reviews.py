import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from unittest.mock import Mock
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_deletion_grants import seed_existing_sdk_grants
from tests.support.sdk_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.domain import GroupPermissionSet
from tests.support.downstream_mcp_aggregates import AggregateHarness, command, database_harness
from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.action_reviews import (
    ACTION_REVIEWS, ActionReviews, Review, ReviewActor, ReviewDecision, create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import INTERACTION_ID, RecordedDecision, ReviewPayload
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.invocation import ApprovalNonceConsumption, DatabaseApprovalNonceStore
from umbod.core.permissions import (
    ConnectorCapabilityRef,
)
from tests.support.connector_permissions import register_group_with_grants
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, Equals, PersistenceOperationError, Query, TransactionMode, Unordered,
)


_INITIATOR = ReviewActor("initiator", "issuer")
_ADMIN = ReviewActor("other-admin", "issuer")
_CLIENT = "admin-client"
_FORM = Mechanism.FORM_CONFIRMATION
_BROWSER = Mechanism.BROWSER_REVIEW
_APPROVE = ReviewDecision.APPROVE
_CANCEL = ReviewDecision.CANCEL


@dataclass(frozen=True)
class Case:
    database: Database
    harness: AggregateHarness
    target: PreparedConnectorDeletion
    reviews: ActionReviews


async def _prepare(database: Database) -> Case:
    harness = await database_harness(database, lambda phase: None)
    await harness.unit_of_work.create(command())
    target = await ConnectorDeletion(database).prepare("downstream_mcp", "alpha")
    if isinstance(target, DeletionRejected):
        pytest.fail(target.value)
    return Case(database, harness, target, create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY))


@pytest_asyncio.fixture
async def case() -> AsyncIterator[Case]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield await _prepare(runtime.database)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_workspace_reserves_one_browser_review_per_actor_independently_of_mcp(case: Case) -> None:
    service = case.reviews
    first, second = await asyncio.gather(
        service.prepare_workspace("downstream_mcp", "alpha", _INITIATOR),
        create_action_reviews(case.database, registry=DEFAULT_TARGET_REGISTRY).prepare_workspace("downstream_mcp", "alpha", _INITIATOR),
    )
    assert isinstance(first, Review) and first == second
    assert first.mechanism == "browser_review" and first.status == "pending"
    assert await service.pending(case.target, _INITIATOR, "") is None
    other = await service.prepare_workspace("downstream_mcp", "alpha", _ADMIN)
    assert isinstance(other, Review) and other.interaction_id != first.interaction_id
    native = await service.reserve(case.target, _INITIATOR, "", _FORM, "issued")
    assert native.created and native.attempt.interaction_id != first.interaction_id
    assert await service.prepare_workspace("downstream_mcp", "alpha", _INITIATOR) == first
    assert await service.native("issued", _INITIATOR, "") == native.attempt


@pytest.mark.asyncio
async def test_legacy_browser_payload_without_source_belongs_to_mcp(case: Case) -> None:
    attempt = (await case.reviews.reserve(case.target, _INITIATOR, "", _BROWSER, "")).attempt
    async with case.database.read_session() as session:
        row = await session.find_one(
            ACTION_REVIEWS, Query(Equals(INTERACTION_ID, str(attempt.interaction_id)), AllFields(), Unordered()),
        )
    assert row
    legacy = ReviewPayload.model_validate_json(row.payload.model_dump_json(exclude={"source"}))
    assert legacy.root.source == "mcp" and legacy == row.payload


@pytest.mark.asyncio
async def test_workspace_cancel_and_expiry_require_new_reviews_before_deletion(case: Case) -> None:
    service = replace(case.reviews, clock=lambda: 100)
    first = await service.prepare_workspace("downstream_mcp", "alpha", _INITIATOR)
    assert isinstance(first, Review)
    cancelled = await service.decide_gui(first.interaction_id, _INITIATOR, _CANCEL, operation="delete_connector")
    assert cancelled and cancelled.status == "cancelled"
    assert await service.decide_gui(first.interaction_id, _ADMIN, _APPROVE, operation="delete_connector") == cancelled
    second = await service.prepare_workspace("downstream_mcp", "alpha", _INITIATOR)
    assert isinstance(second, Review) and second.interaction_id != first.interaction_id
    later = replace(service, clock=lambda: 400)
    expired = await later.decide_gui(second.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    assert expired and expired.status == "expired"
    fresh = await later.prepare_workspace("downstream_mcp", "alpha", _INITIATOR)
    assert isinstance(fresh, Review) and fresh.interaction_id != second.interaction_id
    completed = await later.decide_gui(fresh.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    assert completed and completed.status == "completed" and completed.receipt
    assert completed.receipt.connector.connector_id == "alpha"
    assert await later.decide_gui(fresh.interaction_id, _ADMIN, _CANCEL, operation="delete_connector") == completed
    assert await later.prepare_workspace("downstream_mcp", "alpha", _INITIATOR) == DeletionRejected.MISSING


@pytest.mark.asyncio
async def test_workspace_rechecks_non_tool_grants_before_reuse_and_approval(case: Case) -> None:
    review = await case.reviews.prepare_workspace("downstream_mcp", "alpha", _INITIATOR)
    assert isinstance(review, Review)
    grant = ConnectorCapabilityRef("alpha", "prompt", "summarize")
    await register_group_with_grants(case.database, "team", (), (grant,))
    assert await case.reviews.prepare_workspace("downstream_mcp", "alpha", _INITIATOR) == DeletionRejected.HAS_GRANTS
    result = await case.reviews.decide_gui(review.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    assert result and result.status == "stale" and result.mutation == "not_started"


@pytest.mark.asyncio
async def test_concurrent_reservations_cannot_start_competing_mechanisms(case: Case) -> None:
    requests = await asyncio.gather(
        case.reviews.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, ""),
        create_action_reviews(case.database, registry=DEFAULT_TARGET_REGISTRY).reserve(case.target, _INITIATOR, _CLIENT, _FORM, "challenge"),
    )
    assert sum(request.created for request in requests) == 1
    assert requests[0].attempt == requests[1].attempt
    assert await case.reviews.pending(case.target, _INITIATOR, _CLIENT) == requests[0].attempt
    assert await case.reviews.pending(case.target, _ADMIN, _CLIENT) is None
    assert await case.reviews.pending(case.target, _INITIATOR, "other") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", [_CANCEL, _APPROVE])
async def test_shared_gui_decisions_commit_one_outcome_with_actual_decider(case: Case, decision: ReviewDecision) -> None:
    service = replace(case.reviews, clock=lambda: 100)
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, Mechanism.EMBEDDED_REVIEW, "")).attempt
    before = len(await case.harness.events.list_after(0, 100))
    assert await service.decide_native(attempt, _APPROVE) is None
    first, second = await asyncio.gather(
        service.decide_gui(attempt.interaction_id, _ADMIN, decision, operation="delete_connector"),
        replace(service).decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector"),
    )
    assert first == second == await service.inspect(attempt.interaction_id)
    assert first and first.status in {"completed", "cancelled"}
    if decision == _APPROVE:
        assert first.status == "completed"
    assert len(await case.harness.events.list_after(0, 100)) == before + (first.status == "completed")
    async with case.database.read_session() as session:
        row = await session.find_one(
            ACTION_REVIEWS, Query(Equals(INTERACTION_ID, str(attempt.interaction_id)), AllFields(), Unordered()),
        )
    assert row and row.action.initiator == _INITIATOR
    assert isinstance(row.action.decision, RecordedDecision)
    assert row.action.decision.actor == _ADMIN and row.action.decision.decided_at == 100
    assert row.action.decision.decision == (_APPROVE if first.status == "completed" else _CANCEL)
    assert not any(value in first.model_dump_json() for value in ("secret-token", "initiator", "other-admin", "revision", _CLIENT))


@pytest.mark.asyncio
async def test_native_lookup_requires_issued_challenge_and_bound_identity_and_has_one_winner(case: Case) -> None:
    service = case.reviews
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, _FORM, "issued")).attempt
    assert await service.decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector") is None
    assert await service.native("issued ", _INITIATOR, _CLIENT) is None
    assert await service.native("issued", ReviewActor("initiator", "other"), _CLIENT) is None
    assert await service.native("issued", _ADMIN, _CLIENT) is None
    assert await service.native("issued", _INITIATOR, "other") is None
    assert await service.native("issued", _INITIATOR, _CLIENT) == attempt
    assert await service.decide_native(attempt, _APPROVE) is None
    nonce = ApprovalNonceConsumption(nonce="single-use", expires_at=int(attempt.review.expires_at.timestamp()))
    approve = Mock(return_value=_APPROVE)
    for challenge, actor, client in (("other", _INITIATOR, _CLIENT), ("issued", _ADMIN, _CLIENT), ("issued", _INITIATOR, "other")):
        assert await service.decide_modern(attempt, challenge, actor, client, nonce, approve) is None
    approve.assert_not_called()
    results = await asyncio.gather(*(
        reviews.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, approve)
        for reviews in (service, create_action_reviews(case.database, registry=DEFAULT_TARGET_REGISTRY))
    ))
    approve.assert_called_once_with()
    assert not await DatabaseApprovalNonceStore(case.database).consume(nonce)
    recovered = await create_action_reviews(case.database, registry=DEFAULT_TARGET_REGISTRY).native("issued", _INITIATOR, _CLIENT)
    assert recovered and recovered.review in results
    assert recovered.review.status == "completed"
    assert await service.decide_native(recovered, _APPROVE) is None
    assert await service.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, approve) == recovered.review
    approve.assert_called_once_with()


@pytest.mark.asyncio
async def test_previously_consumed_nonce_cannot_authorize_an_existing_pending_review(case: Case) -> None:
    service = replace(case.reviews, clock=lambda: 100)
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, _FORM, "issued")).attempt
    nonce = ApprovalNonceConsumption(nonce="consumed", expires_at=400)
    assert await DatabaseApprovalNonceStore(case.database).consume(nonce)
    approve = Mock(return_value=_APPROVE)
    review = await service.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, approve)
    assert review and review.status == "indeterminate" and review.next_action == "inspect_before_retry"
    assert await service.inspect(attempt.interaction_id) == review
    approve.assert_not_called()
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,status", [
    (_CANCEL, "cancelled"), (ReviewDecision.DECLINE, "declined"), (ReviewDecision.INVALID, "invalid"),
])
async def test_negative_modern_answer_consumes_nonce_and_prevents_reapproval(
    case: Case, decision: ReviewDecision, status: str,
) -> None:
    service = replace(case.reviews, clock=lambda: 100)
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, _FORM, "issued")).attempt
    nonce = ApprovalNonceConsumption(nonce="negative", expires_at=400)
    review = await service.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, lambda: decision)
    assert review and review.status == status and review.mutation == "not_started"
    assert not await DatabaseApprovalNonceStore(case.database).consume(nonce)
    assert await service.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, lambda: _APPROVE) == review
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target


@pytest.mark.asyncio
async def test_interrupted_claim_survives_rollback_and_blocks_new_prompts_until_the_deadline(case: Case) -> None:
    service = replace(case.reviews, clock=lambda: 100)
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, _FORM, "issued")).attempt
    nonce = ApprovalNonceConsumption(nonce="interrupted", expires_at=400)
    before = await case.harness.events.list_after(0, 100)
    approved = Mock(return_value=_APPROVE)

    @asynccontextmanager
    async def interrupt_final_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with case.database.session(mode=mode) as session:
            yield session
            if approved.called:
                raise PersistenceOperationError("transaction aborted")

    failing = Mock(spec=Database)
    failing.session.side_effect = interrupt_final_commit
    with pytest.raises(PersistenceOperationError, match="transaction aborted"):
        await replace(service, database=failing).decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, approved)
    assert await case.harness.events.list_after(0, 100) == before
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target
    review = await service.inspect(attempt.interaction_id)
    assert review and review.status == "indeterminate" and review.receipt is None
    assert review.mutation == "unknown" and review.next_action == "inspect_before_retry"
    assert await service.decide_modern(attempt, "issued", _INITIATOR, _CLIENT, nonce, approved) == review
    approved.assert_called_once_with()
    assert await DatabaseApprovalNonceStore(case.database).consume(nonce)
    blocked = await service.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, "")
    assert not blocked.created and blocked.attempt.review == review
    assert await service.pending(case.target, _INITIATOR, _CLIENT) == blocked.attempt
    expired = replace(service, clock=lambda: 400)
    assert await expired.inspect(attempt.interaction_id) == review
    assert await expired.pending(case.target, _INITIATOR, _CLIENT) is None
    assert (await expired.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, "")).created


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,status", [
    (_CANCEL, "cancelled"), (ReviewDecision.DECLINE, "declined"),
    (ReviewDecision.INVALID, "invalid"), (ReviewDecision.INDETERMINATE, "indeterminate"),
])
async def test_stopped_native_decisions_cannot_be_overwritten(case: Case, decision: ReviewDecision, status: str) -> None:
    attempt = (await case.reviews.reserve(case.target, _INITIATOR, _CLIENT, _FORM, "")).attempt
    assert await case.reviews.native("", _INITIATOR, _CLIENT) is None
    result = await case.reviews.decide_native(attempt, decision)
    assert result and result.status == status and result.receipt is None
    assert result.mutation == ("unknown" if status == "indeterminate" else "not_started")
    assert await case.reviews.decide_native(attempt, _APPROVE) is None
    assert await case.reviews.inspect(attempt.interaction_id) == result
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target


@pytest.mark.asyncio
@pytest.mark.parametrize("mechanism", list(Mechanism))
async def test_exact_deadline_ends_review_without_extension_or_execution(case: Case, mechanism: Mechanism) -> None:
    now = 120
    service = replace(case.reviews, clock=lambda: now)
    attempt = (await service.reserve(case.target, _INITIATOR, _CLIENT, mechanism, "")).attempt
    now += 299
    assert await service.inspect(attempt.interaction_id) == attempt.review
    now += 1
    assert await service.pending(case.target, _INITIATOR, _CLIENT) is None
    expired = await service.inspect(attempt.interaction_id)
    assert expired and expired.status == "expired" and expired.mutation == "not_started"
    if mechanism is _FORM:
        assert await service.decide_native(attempt, _APPROVE) == expired
    else:
        assert await service.decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector") == expired
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["grant", "publication"])
async def test_changed_connector_is_permanently_stale(case: Case, change: str) -> None:
    attempt = (await case.reviews.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, "")).attempt
    if change == "grant":
        await register_group_with_grants(case.database, "team", ("alpha",), ())
    else:
        await case.harness.publishing.publish_connector("alpha")
    result = await case.reviews.decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    assert result and result.status == "stale" and result.mutation == "not_started"
    assert await case.reviews.decide_gui(attempt.interaction_id, _ADMIN, _CANCEL, operation="delete_connector") == result
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") != DeletionRejected.MISSING


@pytest.mark.asyncio
async def test_rollback_restores_both_connector_and_pending_review(case: Case) -> None:
    attempt = (await case.reviews.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, "")).attempt

    @asynccontextmanager
    async def fail_before_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with case.database.session(mode=mode) as session:
            yield session
            raise PersistenceOperationError("transaction aborted")

    failing = Mock(spec=Database)
    failing.session.side_effect = fail_before_commit
    with pytest.raises(PersistenceOperationError, match="transaction aborted"):
        await create_action_reviews(failing, registry=DEFAULT_TARGET_REGISTRY).decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    assert await case.reviews.inspect(attempt.interaction_id) == attempt.review
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == case.target


@pytest.mark.asyncio
async def test_new_services_recover_handoff_and_committed_receipt_without_deleting_replacement(case: Case) -> None:
    attempt = (await case.reviews.reserve(case.target, _INITIATOR, _CLIENT, _BROWSER, "")).attempt
    deciding = create_action_reviews(case.database, registry=DEFAULT_TARGET_REGISTRY)
    assert await deciding.inspect(attempt.interaction_id) == attempt.review
    await deciding.decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")
    replacement = await _prepare(case.database)
    reviews = replacement.reviews
    assert await reviews.inspect(uuid4()) is None
    completed = await reviews.inspect(attempt.interaction_id)
    assert completed and completed.status == "completed" and completed.mutation == "completed"
    assert completed.receipt and completed.receipt.model_dump() == {
        "connector": {"connector_kind": "downstream_mcp", "connector_id": "alpha"}, "deleted": True,
    }
    assert await reviews.decide_gui(attempt.interaction_id, _ADMIN, _APPROVE, operation="delete_connector") == completed
    assert await ConnectorDeletion(case.database).prepare("downstream_mcp", "alpha") == replacement.target


@pytest_asyncio.fixture
async def sdk_connector() -> AsyncIterator[tuple[Database, UUID]]:
    runtime = await prepared_inmemory_runtime()
    try:
        receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(runtime.database, RevisionTestRuntime()))
        yield runtime.database, receipt.connector_id
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [PersistenceOperationError, OSError])
async def test_sdk_delete_transaction_failure_preserves_pending_review_connector_and_outbox(
    sdk_connector: tuple[Database, UUID], failure: type[Exception],
) -> None:
    database, connector = sdk_connector
    permission_id = sdk_permission_id(connector)
    reviews = create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY)
    review = await reviews.prepare_workspace("sdk", permission_id, _INITIATOR)
    assert isinstance(review, Review)
    catalog = DatabaseManagedConnectorCatalogStore(database)
    saved = await catalog.read_configuration(connector)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)

    @asynccontextmanager
    async def fail_before_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        assert mode is TransactionMode.SERIALIZED_WRITE
        async with database.session(mode=mode) as session:
            yield session
            raise failure("transaction aborted")

    failing = Mock(spec=Database)
    failing.session.side_effect = fail_before_commit
    with pytest.raises(failure, match="transaction aborted"):
        await create_action_reviews(failing, registry=DEFAULT_TARGET_REGISTRY).decide_gui(review.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")

    assert await reviews.inspect(review.interaction_id) == review
    assert await catalog.read_configuration(connector) == saved
    assert await events.list_after(0, 100) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["connector", "tool", "prompt", "resource", "resource_template"])
async def test_existing_sdk_grants_block_deletion_and_stale_approval_without_events(
    sdk_connector: tuple[Database, UUID], kind: CapabilityKind | Literal["connector"],
) -> None:
    database, connector = sdk_connector
    permission_id = sdk_permission_id(connector)
    reviews = create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY)
    review = await reviews.prepare_workspace("sdk", permission_id, _INITIATOR)
    assert isinstance(review, Review)
    catalog = DatabaseManagedConnectorCatalogStore(database)
    saved = await catalog.read_configuration(connector)
    permissions = GroupPermissionSet(
        group_id="operators", connector_ids=(permission_id,) if kind == "connector" else (),
        capabilities=() if kind == "connector" else (ConnectorCapabilityRef(permission_id, kind, "greet"),),
    )
    await seed_existing_sdk_grants(database, permissions)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)

    assert await reviews.prepare_workspace("sdk", permission_id, _INITIATOR) == DeletionRejected.HAS_GRANTS
    result = await reviews.decide_gui(review.interaction_id, _ADMIN, _APPROVE, operation="delete_connector")

    assert isinstance(result, Review)
    assert result.status == "stale" and result.mutation == "not_started" and result.receipt is None
    store = await create_group_permission_store(database)
    assert await store.list_group_permissions(permissions.group_id) == permissions
    assert await catalog.read_configuration(connector) == saved
    assert await events.list_after(0, 100) == before
