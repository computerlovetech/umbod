import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import PrefixedTestCipher
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp, PortableHttpAuthenticationKey, UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.models import (
    InactiveConnectorSnapshot, ManagedConnectorReceipt, ManagedHttpTargetDeclaration, PortableConnectorSubmission,
)
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.setup import (
    HttpSetupService, NeedsAttention, PrepareHttpSetup, Ready, SetupFailure, WaitingForUser,
)
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, TransactionMode
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.system_settings import UpdatePortableConnectorSettings, create_system_settings_service


pytestmark = pytest.mark.asyncio

_PUBLIC = UnauthenticatedPortableHttp(origin="https://public.example", authentication_type="none")
_PRIVATE = BearerPortableHttp(
    origin="https://private.example", authentication_type="bearer", bearer_token=SecretStr("test-only-token"),
)


@dataclass
class Setup:
    database: Database
    store: DatabasePortableHttpAuthenticationStore
    command: PrepareHttpSetup
    now: datetime

    @property
    def key(self) -> PortableHttpAuthenticationKey:
        return PortableHttpAuthenticationKey(self.command.connector_id, self.command.expected_active_revision_id, "listings")


@pytest_asyncio.fixture
async def setup() -> Setup:
    return await _setup('{"type":"object","properties":{},"additionalProperties":false}')


async def _setup(schema: str) -> Setup:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    database = runtime.database
    author = DraftAuthor("test-issuer", "test-admin")
    receipt = await PortableConnectorDrafts(DatabaseDraftStore(database)).create(AdministratorDraftAuthor(author), "source")
    managed = await DatabaseManagedConnectorStore(database).submit(PortableConnectorSubmission(
        receipt, "offline-profile",
        InactiveConnectorSnapshot(
            declared_connector_id="listings", display_name="Listings", description="Find listings",
            configuration_schema_json=schema,
            tools=(PortableToolDescription(operation_name="find", description="Find listings", input_schema={}),),
            capability_description="Read listings",
            http_targets=(ManagedHttpTargetDeclaration(target_id="listings", description="Read listings"),),
        ), author,
    ))
    assert isinstance(managed, ManagedConnectorReceipt)
    store = DatabasePortableHttpAuthenticationStore(database, PrefixedTestCipher(), bearer_encryption_available=True)
    command = PrepareHttpSetup(
        managed.connector_id, receipt.revision_id, "listings", "https://LISTINGS.example/", "bearer", uuid4(), {},
    )
    return Setup(database, store, command, datetime.now(UTC))


@pytest.fixture
def service(setup: Setup) -> HttpSetupService:
    return HttpSetupService(setup.database, setup.store, clock=lambda: setup.now)


@pytest_asyncio.fixture
async def review(service: HttpSetupService, setup: Setup) -> WaitingForUser:
    result = await service.prepare(setup.command)
    assert isinstance(result, WaitingForUser)
    return result


async def test_setup_idempotency_keys_are_exclusive_across_connector_types(setup: Setup, service: HttpSetupService) -> None:
    downstream = DownstreamSetupService(setup.database, clock=utc_now)
    request = PrepareDownstreamSetup(
        "https://mcp.example/server", "Listings", setup.command.idempotency_key,
        "Search listings", "listings", "/mcp/proxies/listings",
    )
    assert isinstance(await service.prepare(setup.command), WaitingForUser)
    assert await downstream.prepare(request) == SetupFailure("idempotency_conflict")
    other = replace(request, idempotency_key=uuid4())
    assert isinstance(await downstream.prepare(other), PendingDownstreamSetup)
    assert await service.prepare(replace(setup.command, idempotency_key=other.idempotency_key)) == SetupFailure("idempotency_conflict")


async def valid_defaults(_connector_id: UUID, _values: dict[str, str]) -> bool:
    return True


async def test_suggestions_are_partial_validated_and_order_independent() -> None:
    setup = await _setup(
        '{"type":"object","properties":{"team":{"type":"string","minLength":2},"region":{"type":"string","enum":["EU","US"]},'
        '"tag":{"type":"string"}},"required":["team","region"],"additionalProperties":false}'
    )
    service = HttpSetupService(setup.database, setup.store, clock=lambda: setup.now)
    for invalid in ({"token": "private"}, {"team": "x"}, {"region": "invalid"}, {"tag": "line\nbreak"}):
        assert await service.prepare(replace(setup.command, configuration=invalid)) == SetupFailure("ineligible")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")
    request = replace(setup.command, configuration={"team": "suggested", "tag": ""})
    review = await service.prepare(request)
    assert isinstance(review, WaitingForUser) and review.configuration == request.configuration
    assert await service.prepare(replace(request, configuration={"tag": "", "team": "suggested"})) == review
    assert await service.prepare(replace(request, configuration={"team": "other"})) == SetupFailure("idempotency_conflict")
    assert await service.approve(review.setup_id, _PRIVATE, request.configuration, valid_defaults) == SetupFailure("configuration_failed")
    assert not (await setup.store.read(review.connector_id)).configured


async def test_concurrent_settings_win_without_leaking_or_binding_unreviewed_configuration() -> None:
    setup = await _setup('{"type":"object","properties":{"team":{"type":"string"}},"additionalProperties":false}')
    service = HttpSetupService(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    request = replace(setup.command, configuration={"team": "suggested"})
    review = await service.prepare(request)
    assert isinstance(review, WaitingForUser)

    async def concurrent(connector_id: UUID, values: dict[str, str]) -> bool:
        assert values == {"team": "corrected"}
        await catalog.replace_configuration(connector_id, {"team": "existing"})
        return True

    result = await service.approve(review.setup_id, _PRIVATE, {"team": "corrected"}, concurrent)
    assert result == SetupFailure("configuration_failed")
    assert not (await setup.store.read(review.connector_id)).configured
    refreshed = await service.status_by_id(review.setup_id)
    assert isinstance(refreshed, WaitingForUser) and not refreshed.configuration_fields and not refreshed.configuration
    assert await service.prepare(replace(request, idempotency_key=uuid4())) == SetupFailure("ineligible")
    assert isinstance(await service.approve(review.setup_id, _PUBLIC, {}, concurrent), Ready)
    assert (await catalog.read_configuration(review.connector_id)).configuration == SavedConfiguration({"team": "existing"})


async def test_rejected_default_check_leaves_both_configuration_and_target_unsaved(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def rejected(connector_id: UUID, _values: dict[str, str]) -> bool:
        assert connector_id == review.connector_id
        return False

    result = await service.approve(review.setup_id, _PRIVATE, {}, rejected)
    assert result == SetupFailure("configuration_failed")
    assert await service.status_by_id(review.setup_id) == review
    assert not (await setup.store.read(review.connector_id)).configured
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "not_configured"


async def test_concurrent_admin_save_is_not_replaced_or_marked_ready_by_the_default_check(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def concurrent_save(connector_id: UUID, _values: dict[str, str]) -> bool:
        await DatabaseManagedConnectorCatalogStore(setup.database).replace_configuration(connector_id, {})
        return True

    assert isinstance(await service.approve(review.setup_id, _PUBLIC, {}, concurrent_save), Ready)
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "unchecked"


async def test_expiry_during_default_check_prevents_both_writes(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def slow_check(_connector_id: UUID, _values: dict[str, str]) -> bool:
        setup.now = review.expires_at
        return True

    result = await service.approve(review.setup_id, _PUBLIC, {}, slow_check)
    assert isinstance(result, NeedsAttention) and result.reason == "expired"
    assert not (await setup.store.read(review.connector_id)).configured
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "not_configured"


async def test_normalized_replay_recovers_original_pending_review_without_granting_access(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    setup.now += timedelta(minutes=5)
    assert review.origin == "https://listings.example"
    assert await service.prepare(replace(setup.command, origin=review.origin)) == review
    assert await service.status_by_key(setup.command.idempotency_key) == review
    assert await service.prepare(replace(setup.command, authentication_type="none")) == SetupFailure("idempotency_conflict")
    assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("change", [{"target_id": "other"}, {"expected_active_revision_id": uuid4()}, {"connector_id": uuid4()}])
async def test_invalid_target_cannot_be_prepared(
    service: HttpSetupService, setup: Setup, change: dict[str, object],
) -> None:
    assert await service.prepare(replace(setup.command, **change)) == SetupFailure("ineligible")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")


async def test_cancel_does_not_consume_a_new_request_or_allow_late_approval(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    cancelled = await service.cancel(review.setup_id)
    assert isinstance(cancelled, NeedsAttention) and cancelled.reason == "cancelled"
    assert await service.approve(review.setup_id, _PRIVATE, {}, valid_defaults) == cancelled
    assert await service.prepare(setup.command) == cancelled
    assert isinstance(await service.prepare(replace(setup.command, idempotency_key=uuid4())), WaitingForUser)


async def test_deadline_is_enforced_and_receipt_and_key_are_purged_together(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    setup.now = review.expires_at
    expired = await service.approve(review.setup_id, _PUBLIC, {}, valid_defaults)
    assert isinstance(expired, NeedsAttention) and expired.reason == "expired"
    assert not (await setup.store.read(setup.command.connector_id)).configured
    setup.now += timedelta(hours=24)
    assert await service.status_by_id(review.setup_id) == SetupFailure("not_found")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")


async def test_administration_add_then_remove_invalidates_pending_link(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    await setup.store.put(setup.key, _PRIVATE)
    assert await service.prepare(replace(setup.command, idempotency_key=uuid4())) == SetupFailure("ineligible")
    await setup.store.delete(setup.key)
    result = await service.approve(review.setup_id, _PUBLIC, {}, valid_defaults)
    assert isinstance(result, NeedsAttention) and result.reason == "binding_changed"
    assert not (await setup.store.read(setup.command.connector_id)).configured


async def test_user_correction_is_final_and_readiness_tracks_exact_binding_not_visible_values(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    ready = await service.approve(review.setup_id, _PRIVATE, {}, valid_defaults)
    assert isinstance(ready, Ready) and ready.connector_id == review.connector_id
    setup.now = review.expires_at
    assert await service.approve(review.setup_id, _PUBLIC, {}, valid_defaults) == ready
    assert await service.cancel(review.setup_id) == ready
    binding = (await setup.store.read(setup.command.connector_id)).configured["listings"]
    assert binding.authentication.origin == _PRIVATE.origin
    assert await setup.store.bearer_token_for(setup.key, binding.version) == _PRIVATE.bearer_token
    await setup.store.put(setup.key, _PRIVATE)
    result = await service.status_by_id(review.setup_id)
    assert isinstance(result, NeedsAttention) and result.reason == "binding_changed"


async def test_temporary_loss_of_decryption_does_not_invalidate_the_saved_receipt(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    ready = await service.approve(review.setup_id, _PRIVATE, {}, valid_defaults)
    assert isinstance(ready, Ready)
    offline = DatabasePortableHttpAuthenticationStore(setup.database, PrefixedTestCipher(), bearer_encryption_available=False)
    unavailable = HttpSetupService(setup.database, offline, clock=lambda: setup.now)
    assert await unavailable.status_by_id(review.setup_id) == SetupFailure("unavailable")
    assert await service.status_by_id(review.setup_id) == ready


async def test_disabling_authoring_blocks_review_and_approval_inside_the_transaction(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    settings = create_system_settings_service(setup.database)
    await settings.set_portable_connectors_enabled(
        "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=False),
    )
    assert await service.status_by_id(review.setup_id) == SetupFailure("not_found")
    assert await service.approve(review.setup_id, _PRIVATE, {}, valid_defaults) == SetupFailure("not_found")
    assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("saved", [True, False])
async def test_publication_invalidates_pending_but_not_completed_reviews(
    service: HttpSetupService, setup: Setup, review: WaitingForUser, saved: bool,
) -> None:
    if saved:
        await service.approve(review.setup_id, _PUBLIC, {}, valid_defaults)
    publisher = ConnectorPublishingStoreService(setup.database, PUBLICATION_STATE_TABLE)
    await publisher.publish_connector(portable_permission_id(setup.command.connector_id))
    result = await service.approve(review.setup_id, _PRIVATE, {}, valid_defaults)
    if saved:
        assert isinstance(result, Ready) and result.connector_id == review.connector_id
        assert (await setup.store.read(review.connector_id)).configured["listings"].authentication.origin == _PUBLIC.origin
    else:
        assert isinstance(result, NeedsAttention) and result.reason == "connector_unavailable"
        assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("committed", [True, False])
async def test_uncertain_commit_recovers_both_receipt_and_binding_or_neither(
    service: HttpSetupService, setup: Setup, review: WaitingForUser, monkeypatch: pytest.MonkeyPatch, committed: bool,
) -> None:
    session = setup.database.session

    @asynccontextmanager
    async def interrupted(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with session(mode=mode) as transaction:
            yield transaction
            if not committed:
                raise PersistenceOperationError("rollback")
        raise PersistenceOperationError("response lost")

    with monkeypatch.context() as patch:
        async def checked(_connector_id: UUID, _values: dict[str, str]) -> bool:
            patch.setattr(setup.database, "session", interrupted)
            return True

        assert await service.approve(review.setup_id, _PRIVATE, {}, checked) == SetupFailure("write_unconfirmed")
    result = await service.status_by_id(review.setup_id)
    assert result == (Ready(review.setup_id, review.expires_at, review.connector_id) if committed else review)
    bindings = await setup.store.read(setup.command.connector_id)
    assert ("listings" in bindings.configured) is committed
    status = await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id)
    assert status == ("ready" if committed else "not_configured")


async def test_independent_links_racing_for_one_target_cannot_overwrite_each_other(
    service: HttpSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    other = await service.prepare(replace(setup.command, idempotency_key=uuid4()))
    assert isinstance(other, WaitingForUser)
    outcomes = await asyncio.gather(service.approve(review.setup_id, _PUBLIC, {}, valid_defaults), service.approve(other.setup_id, _PRIVATE, {}, valid_defaults))
    winner, = [result for result in outcomes if isinstance(result, Ready)]
    loser, = [result for result in outcomes if isinstance(result, NeedsAttention)]
    assert loser.reason == "binding_changed"
    expected = _PUBLIC if winner.setup_id == review.setup_id else _PRIVATE
    assert (await setup.store.read(winner.connector_id)).configured["listings"].authentication.origin == expected.origin
