from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import UUID

import pytest
import pytest_asyncio
from pydantic import ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_configuration import allow_commit, binding_selection, put_binding, save_settings, valid_settings
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.administrator.action_reviews import (
    BindingReview, ActionReviews, Reservation, ReviewActor, ReviewDecision, create_action_reviews,
)
from umbod.core.administrator.action_reviews.schema import ReviewRow
from umbod.core.administrator.action_reviews.store import lookup_stored
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.configuration_submission import ConfigurationUnavailable
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed.binding_batch import BindingBatch, BindingBatchMismatch, BindingBatchService
from umbod.core.connectors.sdk.managed.binding_deletion import BindingFailure, PreparedBindingDeletion
from umbod.core.connectors.sdk.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore, KeepSettings
from umbod.core.connectors.sdk.managed.configuration import (
    CheckedCandidate, CommitGuard, ConfigurationAccessDenied, PreparedConfiguration,
)
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationKey, UnauthenticatedSdkHttp
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.target_binding_store import RemoveBinding
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession
from umbod.core.publishing.factories import create_connector_publishing_store


pytestmark = pytest.mark.asyncio
_ACTOR = ReviewActor("admin", "identity")
_AUTH = UnauthenticatedSdkHttp(origin="https://private.example", authentication_type="none")
type Case = tuple[ActionReviews, DatabaseSdkHttpAuthenticationStore, BindingBatch]


@pytest_asyncio.fixture
async def case() -> AsyncIterator[Case]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        author = DraftAuthor("identity", "admin")
        draft = await SdkConnectorDrafts(DatabaseDraftStore(database)).create(AdministratorDraftAuthor(author), "source")
        snapshot = InactiveConnectorSnapshot(
            "probe", "Probe", "Test", '{"type":"object","properties":{},"additionalProperties":false}',
            tool_capabilities("probe", "Test", {}), "Test",
            http_inventory(*(ManagedHttpTargetDeclaration(target_id=name, description=name) for name in ("old", "new"))),
        )
        receipt = await DatabaseManagedConnectorStore(database).submit(SdkConnectorSubmission(draft, "profile", snapshot, author))
        assert isinstance(receipt, ManagedConnectorReceipt)
        connector = receipt.connector_id
        http = DatabaseSdkHttpAuthenticationStore(database, AuthenticatedTextCipher("test"), bearer_encryption_available=True)
        await put_binding(database, http, SdkHttpAuthenticationKey(connector, draft.revision_id, "old"), _AUTH)
        version = (await http.read(connector)).configured["old"].version
        current = await DatabaseManagedConnectorCatalogStore(database).read_configuration(connector)
        yield create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY), http, BindingBatch(
            connector, draft.revision_id, current.revision, {}, {"old": RemoveBinding.REMOVE, "new": _AUTH}, {"old": version},
            frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
        )
    finally:
        await runtime.shutdown()


async def test_replaced_binding_blocks_reservation_and_approval(case: Case) -> None:
    reviews, http, command = case
    key = SdkHttpAuthenticationKey(command.connector_id, command.expected_active_revision_id, "old")
    target = await reviews.prepare_binding(binding_selection(key, command.expected_http_versions["old"]))
    assert isinstance(target, PreparedBindingDeletion)
    reservation = await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert isinstance(reservation, Reservation)
    await put_binding(reviews.database, http, key, _AUTH)
    assert await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "") is BindingFailure.CHANGED
    result = await reviews.decide_gui(
        reservation.attempt.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation="delete_sdk_target_binding",
    )
    assert isinstance(result, BindingReview) and result.status == "stale" and result.rejection == BindingFailure.CHANGED
    assert "old" in (await http.read(command.connector_id)).configured


@pytest.mark.parametrize("outcome", ["completed", "expired", "invalid", "stale", "cancelled"])
async def test_only_winner_validates_and_rechecks_before_writing(case: Case, outcome: str) -> None:
    reviews, http, command = case
    now = 100
    reviews = replace(reviews, clock=lambda: now)
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    pending = await reviews.prepare_binding_batch(command, _ACTOR, service)
    interaction = pending.interaction_id
    worker = replace(reviews)

    async def check(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        nonlocal now
        other = await worker.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings, guard=allow_commit)
        assert other and other.status == "indeterminate" and other.next_action == "inspect_before_retry"
        if outcome == "cancelled":
            stopped = await worker.cancel_binding_batch(interaction, _ACTOR)
            assert stopped and stopped.status == "cancelled"
        if outcome == "expired":
            now += 300
            expired = await worker.inspect_binding_batch(interaction, _ACTOR)
            assert expired and expired.status == "expired"
        if outcome == "stale":
            await put_binding(reviews.database, http, SdkHttpAuthenticationKey(connector, revision, "old"), _AUTH)
        return ConnectorConfigurationCheckResult(valid=outcome != "invalid")

    result = await reviews.approve_binding_batch(interaction, _ACTOR, command, service, check, guard=allow_commit)
    assert result and result == await worker.inspect_binding_batch(interaction, _ACTOR)
    assert result.status == outcome
    assert (await http.read(command.connector_id)).configured.keys() == ({"new"} if outcome == "completed" else {"old"})


async def test_receipt_must_match_the_frozen_target_without_private_values(case: Case) -> None:
    reviews, http, command = case
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    pending = await reviews.prepare_binding_batch(command, _ACTOR, service)
    interaction = pending.interaction_id
    result = await reviews.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings, guard=allow_commit)
    assert result and result.status == "completed"
    async with reviews.database.read_session() as session:
        row = await lookup_stored(session, interaction)
    assert row and ReviewRow.model_validate_json(row.model_dump_json()) == row
    assert "private.example" not in row.model_dump_json()
    assert result.receipt and result.receipt.model_dump(exclude={"saved"}) == pending.target.model_dump()
    data = row.model_dump()
    data["payload"]["review"]["receipt"]["removed"] = ("new",)
    with pytest.raises(ValidationError):
        ReviewRow.model_validate(data)


class _FailedWrite(BindingBatchService):
    async def apply_in_session(
        self, session: DatabaseSession, prepared: PreparedConfiguration, checked: CheckedCandidate, *, guard: CommitGuard,
    ) -> None:
        await super().apply_in_session(session, prepared, checked, guard=guard)
        raise PersistenceOperationError("Failed after sibling write")


async def test_failed_write_rolls_back_every_target_and_cannot_reclaim(case: Case) -> None:
    reviews, http, command = case
    service = _FailedWrite(http, "key", create_target_readiness(reviews.database, http))
    interaction = (await reviews.prepare_binding_batch(command, _ACTOR, service)).interaction_id
    with pytest.raises(PersistenceOperationError):
        await reviews.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings, guard=allow_commit)
    retry_service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    retry = await reviews.approve_binding_batch(interaction, _ACTOR, command, retry_service, valid_settings, guard=allow_commit)
    assert retry and retry.status == "indeterminate" and retry.receipt is None
    assert (await http.read(command.connector_id)).configured.keys() == {"old"}


@pytest.mark.parametrize("settings_only", [True, False])
async def test_ordinary_save_requires_exact_intent_even_on_replay(case: Case, settings_only: bool) -> None:
    reviews, http, command = case
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    previous = command.expected_http_versions["old"]
    if settings_only:
        command = replace(command, http_targets={}, expected_http_versions={}, supplied=command.supplied - {"expected_http_versions"})
    else:
        command = replace(command, configuration=KeepSettings.UNCHANGED, supplied=command.supplied - {"configuration"}, http_targets={"old": _AUTH})
    pending = await reviews.prepare_binding_batch(command, _ACTOR, service)
    assert not pending.target.removed
    assert pending.target.updated == (() if settings_only else ("old",))
    assert "remove" not in " ".join(pending.consequences)
    interaction = pending.interaction_id
    changed = replace(command, supplied=command.supplied ^ {"expected_http_versions"})
    with pytest.raises(BindingBatchMismatch):
        await reviews.approve_binding_batch(interaction, _ACTOR, changed, service, valid_settings, guard=allow_commit)
    assert await reviews.inspect_binding_batch(interaction, _ACTOR) == pending
    result = await reviews.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings, guard=allow_commit)
    assert result and result.status == "completed" and result.receipt and result.receipt.saved
    catalog = DatabaseManagedConnectorCatalogStore(reviews.database)
    saved = await catalog.read_configuration(command.connector_id)
    assert saved.revision != command.expected_revision
    version = (await http.read(command.connector_id)).configured["old"].version
    assert (version == previous) == settings_only
    with pytest.raises(BindingBatchMismatch):
        await reviews.approve_binding_batch(interaction, _ACTOR, changed, service, valid_settings, guard=allow_commit)
    assert await reviews.approve_binding_batch(interaction, _ACTOR, command, service, valid_settings, guard=allow_commit) == result
    assert await catalog.read_configuration(command.connector_id) == saved


async def test_non_owner_cannot_read_cancel_or_approve(case: Case) -> None:
    reviews, http, command = case
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    pending = await reviews.prepare_binding_batch(command, _ACTOR, service)
    interaction = pending.interaction_id
    stranger = ReviewActor("other", _ACTOR.issuer)
    assert await reviews.inspect_binding_batch(interaction, stranger) is None
    assert await reviews.cancel_binding_batch(interaction, stranger) is None
    assert await reviews.approve_binding_batch(interaction, stranger, command, service, valid_settings, guard=allow_commit) is None
    assert await reviews.inspect_binding_batch(interaction, _ACTOR) == pending


async def test_authority_lost_during_validation_denies_commit_and_replay(case: Case) -> None:
    reviews, http, command = case
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    interaction = (await reviews.prepare_binding_batch(command, _ACTOR, service)).interaction_id
    authorized = True

    async def guard(session: ReadSession) -> bool:
        return authorized

    async def check(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        nonlocal authorized
        authorized = False
        return ConnectorConfigurationCheckResult(valid=True)

    for _ in range(2):
        with pytest.raises(ConfigurationAccessDenied):
            await reviews.approve_binding_batch(interaction, _ACTOR, command, service, check, guard=guard)
    assert (await http.read(command.connector_id)).configured.keys() == {"old"}


async def test_validation_timeout_releases_claim_without_recording_success(case: Case) -> None:
    reviews, http, command = case
    service = BindingBatchService(http, "key", create_target_readiness(reviews.database, http))
    interaction = (await reviews.prepare_binding_batch(command, _ACTOR, service)).interaction_id

    async def timeout(connector: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        raise TimeoutError("private")

    with pytest.raises(ConfigurationUnavailable):
        await reviews.approve_binding_batch(interaction, _ACTOR, command, service, timeout, guard=allow_commit)
    stopped = await reviews.inspect_binding_batch(interaction, _ACTOR)
    assert stopped and stopped.status == "invalid" and stopped.receipt is None
    assert (await http.read(command.connector_id)).configured.keys() == {"old"}


async def test_settings_change_invalidates_single_deletion(case: Case) -> None:
    reviews, _, command = case
    key = SdkHttpAuthenticationKey(command.connector_id, command.expected_active_revision_id, "old")
    selection = binding_selection(key, command.expected_http_versions["old"])
    target = await reviews.prepare_binding(selection)
    assert isinstance(target, PreparedBindingDeletion)
    await save_settings(reviews.database, command.connector_id, {})
    assert await reviews.reserve(target, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "") is BindingFailure.CHANGED


@pytest.mark.parametrize("publication_aba", [True, False])
async def test_published_single_deletion_requires_the_same_publication_revision(case: Case, publication_aba: bool) -> None:
    reviews, http, command = case
    connector, revision = command.connector_id, command.expected_active_revision_id
    key = SdkHttpAuthenticationKey(connector, revision, "old")
    selection = binding_selection(key, command.expected_http_versions["old"])
    await put_binding(reviews.database, http, SdkHttpAuthenticationKey(connector, revision, "new"), _AUTH)
    await save_settings(reviews.database, connector, {})
    identity = sdk_permission_id(connector)
    publication = await create_connector_publishing_store(reviews.database)
    await publication.publish_connector(identity)
    catalog = DatabaseManagedConnectorCatalogStore(reviews.database)
    targets = create_target_readiness(reviews.database, http)
    before = await catalog.read_with_targets(connector, targets)
    assert before.published and before.targets.support == "supported"
    fresh = await reviews.prepare_binding(selection)
    assert isinstance(fresh, PreparedBindingDeletion)
    reservation = await reviews.reserve(fresh, _ACTOR, "client", Mechanism.BROWSER_REVIEW, "")
    assert isinstance(reservation, Reservation)
    if publication_aba:
        await publication.unpublish_connector(identity)
        await publication.publish_connector(identity)
    result = await reviews.decide_gui(
        reservation.attempt.interaction_id, _ACTOR, ReviewDecision.APPROVE, operation="delete_sdk_target_binding",
    )
    assert isinstance(result, BindingReview) and result.status == ("stale" if publication_aba else "completed")
    after = await catalog.read_with_targets(connector, targets)
    assert after.published and after.settings.configuration == before.settings.configuration
    assert (after.settings.generation == before.settings.generation) == publication_aba
    assert after.targets.support == ("supported" if publication_aba else "missing_http_authentication")
    assert (await http.read(connector)).configured.keys() == ({"old", "new"} if publication_aba else {"new"})
