from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import UUID

import pytest
import pytest_asyncio
from pydantic import ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.portable_configuration import binding_selection, valid_settings
from tests.support.portable_inventory import http_inventory
from umbod.core.administrator.action_reviews import (
    BindingReview, ActionReviews, Reservation, ReviewActor, ReviewDecision, create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import ReviewRow
from umbod.core.administrator.action_reviews.store import lookup_stored
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, PortableConnectorDrafts
from umbod.core.connectors.portable.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.portable.managed.binding_deletion import BindingFailure, PreparedBindingDeletion
from umbod.core.connectors.portable.managed.catalog_models import CheckedSettings, SavedConfiguration
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore, KeepSettings
from umbod.core.connectors.portable.managed.configuration import PreparedConfiguration
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationKey, UnauthenticatedPortableHttp
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.target_binding_store import RemoveBinding
from umbod.core.persistence import DatabaseSession, PersistenceOperationError


pytestmark = pytest.mark.asyncio
_ACTOR = ReviewActor("admin", "identity")
_AUTH = UnauthenticatedPortableHttp(origin="https://private.example", authentication_type="none")
type Case = tuple[ActionReviews, DatabasePortableHttpAuthenticationStore, BindingBatch]


@pytest_asyncio.fixture
async def case() -> AsyncIterator[Case]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        author = DraftAuthor("identity", "admin")
        draft = await PortableConnectorDrafts(DatabaseDraftStore(database)).create(AdministratorDraftAuthor(author), "source")
        snapshot = InactiveConnectorSnapshot(
            "probe", "Probe", "Test", '{"type":"object","properties":{},"additionalProperties":false}',
            (PortableToolDescription(operation_name="probe", description="Test", input_schema={}),), "Test",
            http_inventory(*(ManagedHttpTargetDeclaration(target_id=name, description=name) for name in ("old", "new"))),
        )
        receipt = await DatabaseManagedConnectorStore(database).submit(PortableConnectorSubmission(draft, "profile", snapshot, author))
        assert isinstance(receipt, ManagedConnectorReceipt)
        connector = receipt.connector_id
        http = DatabasePortableHttpAuthenticationStore(database, AuthenticatedTextCipher("test"), bearer_encryption_available=True)
        await http.put(PortableHttpAuthenticationKey(connector, draft.revision_id, "old"), _AUTH)
        version = (await http.read(connector)).configured["old"].version
        current = await DatabaseManagedConnectorCatalogStore(database).read_configuration(connector)
        yield create_action_reviews(database), http, BindingBatch(
            connector, draft.revision_id, current.revision, {}, {"old": RemoveBinding.REMOVE, "new": _AUTH}, {"old": version},
            frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
        )
    finally:
        await runtime.shutdown()


async def test_replaced_binding_blocks_reservation_and_approval(case: Case) -> None:
    reviews, http, command = case
    key = PortableHttpAuthenticationKey(command.connector_id, command.expected_active_revision_id, "old")
    target = await reviews.prepare_binding(binding_selection(key, command.expected_http_versions["old"]))
    assert isinstance(target, PreparedBindingDeletion)
    reservation = await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert isinstance(reservation, Reservation)
    await http.put(key, _AUTH)
    assert await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "") is BindingFailure.CHANGED
    result = await reviews.decide_gui(
        reservation.attempt.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation="delete_portable_target_binding",
    )
    assert isinstance(result, BindingReview) and result.status == "stale" and result.rejection == BindingFailure.CHANGED
    assert "old" in (await http.read(command.connector_id)).configured


@pytest.mark.parametrize("outcome", ["completed", "expired", "invalid", "stale"])
async def test_only_winner_validates_and_rechecks_before_writing(case: Case, outcome: str) -> None:
    reviews, http, command = case
    now = 100
    reviews = replace(reviews, clock=lambda: now)
    service = BindingBatchService(http, "key")
    pending = await reviews.prepare_binding_batch(command, _ACTOR, service)
    interaction = pending.interaction_id
    worker = replace(reviews)

    async def check(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        nonlocal now
        other = await worker.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings)
        assert other and other.status == "indeterminate" and other.next_action == "inspect_before_retry"
        assert await worker.cancel_binding_batch(interaction, _ACTOR) == other
        if outcome == "expired":
            now += 300
        if outcome == "stale":
            await http.put(PortableHttpAuthenticationKey(connector, revision, "old"), _AUTH)
        return ConnectorConfigurationCheckResult(valid=outcome != "invalid")

    result = await reviews.approve_binding_batch(interaction, _ACTOR, command, service, check)
    assert result and result == await worker.inspect_binding_batch(interaction, _ACTOR)
    assert result.status == outcome
    assert (await http.read(command.connector_id)).configured.keys() == ({"new"} if outcome == "completed" else {"old"})
    async with reviews.database.read_session() as session:
        row = await lookup_stored(session, interaction)
    assert row and ReviewRow.model_validate_json(row.model_dump_json()) == row
    assert "private.example" not in row.model_dump_json()
    if outcome == "completed":
        assert result.receipt and result.receipt.model_dump(exclude={"saved"}) == pending.target.model_dump()
        data = row.model_dump()
        data["payload"]["review"]["receipt"]["removed"] = ("new",)
        with pytest.raises(ValidationError):
            ReviewRow.model_validate(data)


class _FailedWrite(BindingBatchService):
    async def apply_in_session(
        self, session: DatabaseSession, prepared: PreparedConfiguration, checked: CheckedSettings | KeepSettings,
    ) -> None:
        await super().apply_in_session(session, prepared, checked)
        raise PersistenceOperationError("Failed after sibling write")


async def test_failed_write_rolls_back_every_target_and_cannot_reclaim(case: Case) -> None:
    reviews, http, command = case
    service = _FailedWrite(http, "key")
    interaction = (await reviews.prepare_binding_batch(command, _ACTOR, service)).interaction_id
    with pytest.raises(PersistenceOperationError):
        await reviews.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings)
    retry = await reviews.approve_binding_batch(interaction, _ACTOR, command, BindingBatchService(http, "key"), valid_settings)
    assert retry and retry.status == "indeterminate" and retry.receipt is None
    assert (await http.read(command.connector_id)).configured.keys() == {"old"}
