import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.support.portable_configuration import save_settings
from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import PrefixedTestCipher
from tests.support.portable_inventory import http_inventory
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, PortableConnectorDrafts,
)
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.portable.managed.administration import PortableRuntimeUnavailable
from umbod.core.connectors.portable.managed.configuration import save_configuration
from umbod.core.connectors.portable.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.portable.managed.catalog_store import ConfigurationSnapshot, DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.factory import create_target_readiness
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationKey, UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.models import (
    InactiveConnectorSnapshot, ManagedConnectorReceipt, PortableConnectorSubmission,
)
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.setup import (
    create_portable_setup, http_approvals,
    PortableSetupService, HttpTargetProposal, NeedsAttention, PrepareSetup, Ready, SetupFailure, WaitingForUser,
)
from umbod.core.connectors.portable.setup.http import http_setup
from umbod.core.connectors.portable.setup.schema import PendingHttpTarget
from umbod.core.connectors.portable.setup.models import HttpTargetReview
from umbod.core.connectors.portable.setup.targets import SetupTargets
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
    command: PrepareSetup
    now: datetime

    @property
    def key(self) -> PortableHttpAuthenticationKey:
        return PortableHttpAuthenticationKey(self.command.connector_id, self.command.expected_active_revision_id, "listings")


@pytest_asyncio.fixture
async def setup() -> Setup:
    return await _setup('{"type":"object","properties":{},"additionalProperties":false}')


async def _setup(schema: str, target_ids: tuple[str, ...] = ("listings", "photos"), **token_headers: str) -> Setup:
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
            targets=http_inventory(*(
                ManagedHttpTargetDeclaration(target_id=name, description=f"Read {name}", token_headers=token_headers) for name in target_ids
            )),
        ), author,
    ))
    assert isinstance(managed, ManagedConnectorReceipt)
    store = DatabasePortableHttpAuthenticationStore(database, PrefixedTestCipher(), bearer_encryption_available=True)
    command = PrepareSetup(
        managed.connector_id, receipt.revision_id,
        (HttpTargetProposal("listings", "https://LISTINGS.example/", "bearer", "configure"),), uuid4(), {},
    )
    return Setup(database, store, command, datetime.now(UTC))


@pytest.fixture
def service(setup: Setup) -> PortableSetupService:
    return create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)


@pytest_asyncio.fixture
async def review(service: PortableSetupService, setup: Setup) -> WaitingForUser:
    result = await service.prepare(setup.command)
    assert isinstance(result, WaitingForUser)
    return result


async def test_legacy_setup_fingerprints_are_stable(setup: Setup) -> None:
    registry = SetupTargets[HttpTargetProposal, PendingHttpTarget, HttpTargetReview, PortableHttpAuthentication](http_setup(setup.store))
    proposal = HttpTargetProposal("shared", "https://TEST.example/", "none", "configure")
    connector, revision = UUID(int=1), UUID(int=2)
    settings = {"team": "blue"}
    configure = registry.normalize((proposal,))
    replacement = registry.normalize((replace(proposal, action="replace"),))

    assert registry.fingerprint(connector, revision, configure, settings) == "5726ae66bb8df340e922840ad5da8201c30eaa01a02c72c8a9e1e657a6775b91"
    assert registry.fingerprint(connector, revision, replacement, {}) == "e01088e340dcd68e9ea0dde1044045c22864b6a4448e9a135cd91a29bd2a26e2"
    assert registry.fingerprint(connector, revision, (), settings) == "06bfb60e46197421b28cd52bc8c4d4f68e6f20720796123e107ef82759c78e86"


async def test_setup_idempotency_keys_are_exclusive_across_connector_types(setup: Setup, service: PortableSetupService) -> None:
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


async def valid_defaults(_connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
    return ConnectorConfigurationCheckResult(valid=True)


_PHOTOS = HttpTargetProposal("photos", _PUBLIC.origin, "none", "configure")
_SETTINGS = (
    '{"type":"object","properties":{"team":{"type":"string"},"region":{"type":"string"}},'
    '"required":["team","region"],"additionalProperties":false}'
)


async def test_editing_an_unrelated_target_preserves_checked_settings_and_setup_receipt(
    setup: Setup, service: PortableSetupService, review: WaitingForUser,
) -> None:
    ready = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults)
    assert isinstance(ready, Ready)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    current = await catalog.read_configuration(review.connector_id)
    readiness = DatabaseManagedPortableReadinessStore(setup.database)
    before = await readiness.read_ready_configuration(review.connector_id)

    saved = await save_configuration(
        catalog, review.connector_id, {}, check=valid_defaults, expected_revision=current.revision, expected_active_revision_id=review.active_revision_id,
        targets=create_target_readiness(setup.database, setup.store), changes=(setup.store.changes({"photos": _PUBLIC}, {}),),
    )

    assert isinstance(saved, ConfigurationSnapshot) and saved.settings == current
    assert await readiness.read_ready_configuration(review.connector_id) == before
    assert await service.receipt_by_id(review.setup_id) == ready
    assert (await setup.store.read(review.connector_id)).ready


async def test_header_target_requires_header_authentication_at_proposal_and_approval() -> None:
    headers = {"key": "X-API-Key", "account": "X-Account"}
    setup = await _setup('{"type":"object","properties":{},"additionalProperties":false}', ("listings",), **headers)
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    assert await service.prepare(setup.command) == SetupFailure("ineligible")
    proposal = replace(setup.command.targets[0], authentication_type="header_token")
    review = await service.prepare(replace(setup.command, targets=(proposal,)))
    assert isinstance(review, WaitingForUser)
    assert review.targets[0].token_headers == headers
    partial = HeaderTokenPortableHttp(origin=_PRIVATE.origin, authentication_type="header_token", header_tokens={"key": SecretStr("!")})
    for invalid in (_PUBLIC, _PRIVATE, partial):
        assert await service.approve(review.setup_id, http_approvals({"listings": invalid}), {}, valid_defaults) == SetupFailure("ineligible")
    assert not (await setup.store.read(review.connector_id)).configured

    approved = HeaderTokenPortableHttp(
        origin=_PRIVATE.origin, authentication_type="header_token", header_tokens={"key": SecretStr("!"), "account": SecretStr("a")},
    )
    ready = await service.approve(review.setup_id, http_approvals({"listings": approved}), {}, valid_defaults)
    assert isinstance(ready, Ready)
    binding = (await setup.store.read(review.connector_id)).configured["listings"]
    assert await setup.store.header_tokens_for(setup.key, binding.version, headers) == approved.header_tokens


async def test_administrator_can_choose_oauth2_instead_of_proposed_bearer(
    setup: Setup, service: PortableSetupService, review: WaitingForUser,
) -> None:
    approved = OAuth2PortableHttp(
        origin="https://api.example", authentication_type="oauth2", token_endpoint="https://auth.example/token",
        client_id="private-client", client_secret=SecretStr("private-secret"), scopes=["issues:read"],
    )
    result = await service.approve(review.setup_id, http_approvals({"listings": approved}), {}, valid_defaults)

    assert isinstance(result, Ready)
    binding = (await setup.store.read(review.connector_id)).configured["listings"]
    assert binding.authentication.authentication_type == "oauth2"
    assert binding.authentication.scopes == ["issues:read"]
    assert binding.authentication.token_endpoint == approved.token_endpoint


async def test_ordinary_target_refuses_header_token_proposals_and_approvals(setup: Setup, service: PortableSetupService) -> None:
    proposal = replace(setup.command.targets[0], authentication_type="header_token")
    assert await service.prepare(replace(setup.command, targets=(proposal,))) == SetupFailure("ineligible")
    review = await service.prepare(setup.command)
    assert isinstance(review, WaitingForUser)
    invalid = HeaderTokenPortableHttp(origin=_PRIVATE.origin, authentication_type="header_token", header_tokens={"default": SecretStr("!")})
    assert await service.approve(review.setup_id, http_approvals({"listings": invalid}), {}, valid_defaults) == SetupFailure("ineligible")


async def test_settings_only_with_empty_suggestions_validates_and_tracks_saved_generation() -> None:
    setup = await _setup(_SETTINGS, ())
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    review = await service.prepare(replace(setup.command, targets=()))
    assert isinstance(review, WaitingForUser) and review.needs_configuration and not review.targets
    values = {"team": "blue", "region": "west"}
    assert await service.approve(review.setup_id, {}, {}, valid_defaults) == SetupFailure("configuration_failed")
    ready = await service.approve(review.setup_id, {}, values, valid_defaults)
    assert isinstance(ready, Ready)
    assert await service.status_by_id(review.setup_id) == ready
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    assert (await catalog.read_configuration(review.connector_id)).configuration == SavedConfiguration(values)
    await DatabaseManagedPortableReadinessStore(setup.database).begin_configuration_check(review.connector_id)
    assert await service.status_by_id(review.setup_id) == ready
    await save_settings(setup.database, review.connector_id, values)
    assert await service.status_by_id(review.setup_id) == ready
    await save_settings(setup.database, review.connector_id, {**values, "team": "red"})
    changed = await service.status_by_id(review.setup_id)
    assert isinstance(changed, NeedsAttention) and changed.reason == "configuration_changed"


async def test_review_cannot_silently_remove_a_saved_optional_setting() -> None:
    setup = await _setup(_SETTINGS.replace('["team","region"]', '["team"]'), ())
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    values = {"team": "red", "region": "west"}
    await save_settings(setup.database, setup.command.connector_id, values)
    proposal = await service.prepare(replace(setup.command, targets=(), configuration={"team": "blue"}))
    assert isinstance(proposal, WaitingForUser)
    review = await service.status_by_id(proposal.setup_id)
    assert isinstance(review, WaitingForUser)
    assert {field.name for field in review.configuration_fields if field.required} == values.keys()
    result = await service.approve(proposal.setup_id, {}, {"team": "blue"}, valid_defaults)
    assert result == SetupFailure("configuration_failed")
    assert (await catalog.read_configuration(review.connector_id)).configuration == SavedConfiguration(values)


async def test_only_browser_review_merges_saved_settings_with_suggestions() -> None:
    setup = await _setup(_SETTINGS)
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    await save_settings(setup.database, setup.command.connector_id, {"team": "red", "region": "west"})
    command = replace(setup.command, configuration={"team": "blue"})
    proposal = await service.prepare(command)
    assert isinstance(proposal, WaitingForUser) and proposal.configuration == command.configuration
    assert await service.status_by_key(command.idempotency_key) == proposal
    assert await service.receipt_by_id(proposal.setup_id) == proposal
    review = await service.status_by_id(proposal.setup_id)
    assert isinstance(review, WaitingForUser) and review.configuration == {"team": "blue", "region": "west"}
    approved = {"team": "green", "region": "west"}
    ready = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), approved, valid_defaults)
    assert isinstance(ready, Ready)
    assert (await catalog.read_configuration(review.connector_id)).configuration == SavedConfiguration(approved)


async def test_empty_settings_only_request_reviews_saved_values_and_detects_concurrent_replacement() -> None:
    setup = await _setup(_SETTINGS, ())
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    values = {"team": "red", "region": "west"}
    await save_settings(setup.database, setup.command.connector_id, values)
    proposal = await service.prepare(replace(setup.command, targets=()))
    assert isinstance(proposal, WaitingForUser) and proposal.needs_configuration and not proposal.configuration
    assert await service.receipt_by_id(proposal.setup_id) == proposal
    assert await service.status_by_id(proposal.setup_id) == replace(proposal, configuration=values)

    async def concurrent(connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        await save_settings(setup.database, connector_id, {**values, "team": "green"})
        await save_settings(setup.database, connector_id, values)
        return ConnectorConfigurationCheckResult(valid=True)

    result = await service.approve(proposal.setup_id, {}, {**values, "team": "blue"}, concurrent)
    assert isinstance(result, NeedsAttention) and result.reason == "configuration_changed"
    assert (await catalog.read_configuration(proposal.connector_id)).configuration == SavedConfiguration(values)


async def test_target_only_replacement_preserves_saved_configuration_and_requires_new_approval() -> None:
    setup = await _setup(_SETTINGS)
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    values = {"team": "red", "region": "west"}
    await save_settings(setup.database, setup.command.connector_id, values)
    await setup.store.put(setup.key, _PRIVATE)
    command = replace(setup.command, targets=(replace(setup.command.targets[0], action="replace"), _PHOTOS))
    review = await service.prepare(command)
    assert isinstance(review, WaitingForUser) and not review.needs_configuration and not review.configuration
    assert await service.status_by_id(review.setup_id) == review
    assert await service.prepare(replace(command, targets=command.targets[::-1])) == review
    assert await service.approve(review.setup_id, http_approvals({"photos": _PUBLIC}), {}, valid_defaults) == SetupFailure("ineligible")
    before = await catalog.read_configuration(review.connector_id)

    async def unexpected(_id: UUID, _revision: UUID, _configuration: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        pytest.fail("Target-only approval attempted to validate settings")

    ready = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC, "photos": _PRIVATE}), {}, unexpected)
    assert isinstance(ready, Ready)
    assert await catalog.read_configuration(review.connector_id) == before
    assert before.configuration == SavedConfiguration(values)
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "ready"
    bindings = (await setup.store.read(review.connector_id)).configured
    assert bindings["listings"].authentication.origin == _PUBLIC.origin
    assert bindings["photos"].authentication.origin == _PRIVATE.origin
    await setup.store.put(replace(setup.key, target_id="photos"), _PRIVATE)
    changed = await service.status_by_id(review.setup_id)
    assert isinstance(changed, NeedsAttention) and changed.reason == "binding_changed"


@pytest.mark.parametrize("targets", [(), (_PHOTOS, _PHOTOS), (replace(_PHOTOS, action="replace"),)])
async def test_empty_noop_duplicate_or_unbound_replacement_is_ineligible(
    setup: Setup, service: PortableSetupService, targets: tuple[HttpTargetProposal, ...],
) -> None:
    assert await service.prepare(replace(setup.command, targets=targets)) == SetupFailure("ineligible")


async def test_sixteen_targets_allowed_but_not_seventeen() -> None:
    names = tuple(f"target{i}" for i in range(17))
    setup = await _setup('{"type":"object","properties":{},"additionalProperties":false}', names)
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    targets = tuple(replace(_PHOTOS, target_id=name) for name in names)
    assert await service.prepare(replace(setup.command, targets=targets)) == SetupFailure("ineligible")
    result = await service.prepare(replace(setup.command, targets=targets[:16]))
    assert isinstance(result, WaitingForUser) and len(result.targets) == 16


@pytest.mark.parametrize("approvals", [{}, {"listings": _PRIVATE, "photos": _PUBLIC}])
async def test_approval_requires_exact_reviewed_set(
    service: PortableSetupService, review: WaitingForUser, approvals: dict[str, PortableHttpAuthentication],
) -> None:
    assert await service.approve(review.setup_id, http_approvals(approvals), {}, valid_defaults) == SetupFailure("ineligible")
    assert await service.status_by_id(review.setup_id) == review


async def test_second_target_failure_rolls_back_first_binding_and_settings(setup: Setup) -> None:
    offline = DatabasePortableHttpAuthenticationStore(setup.database, PrefixedTestCipher(), bearer_encryption_available=False)
    service = create_portable_setup(setup.database, offline, clock=lambda: setup.now)
    review = await service.prepare(replace(setup.command, targets=(*setup.command.targets, _PHOTOS)))
    assert isinstance(review, WaitingForUser)
    result = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC, "photos": _PRIVATE}), {}, valid_defaults)
    assert result == SetupFailure("write_unconfirmed")
    assert not (await setup.store.read(review.connector_id)).configured
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "not_configured"
    assert await service.status_by_id(review.setup_id) == review


async def test_second_target_change_during_runtime_check_invalidates_entire_review(
    setup: Setup, service: PortableSetupService,
) -> None:
    review = await service.prepare(replace(setup.command, targets=(*setup.command.targets, _PHOTOS)))
    assert isinstance(review, WaitingForUser)

    async def concurrent(_connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        key = replace(setup.key, target_id="photos")
        await setup.store.put(key, _PRIVATE)
        version = (await setup.store.read(key.connector_id)).configured[key.target_id].version
        await setup.store.delete_version(key, version)
        return ConnectorConfigurationCheckResult(valid=True)

    result = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC, "photos": _PRIVATE}), {}, concurrent)
    assert isinstance(result, NeedsAttention) and result.reason == "binding_changed"
    assert not (await setup.store.read(review.connector_id)).configured


async def test_suggestions_are_partial_validated_and_order_independent() -> None:
    setup = await _setup(
        '{"type":"object","properties":{"team":{"type":"string","minLength":2},"region":{"type":"string","enum":["EU","US"]},'
        '"tag":{"type":"string"}},"required":["team","region"],"additionalProperties":false}'
    )
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    for invalid in ({"token": "private"}, {"team": "x"}, {"region": "invalid"}, {"tag": "line\nbreak"}):
        assert await service.prepare(replace(setup.command, configuration=invalid)) == SetupFailure("ineligible")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")
    request = replace(setup.command, configuration={"team": "suggested", "tag": ""})
    review = await service.prepare(request)
    assert isinstance(review, WaitingForUser) and review.configuration == request.configuration
    assert await service.prepare(replace(request, configuration={"tag": "", "team": "suggested"})) == review
    assert await service.prepare(replace(request, configuration={"team": "other"})) == SetupFailure("idempotency_conflict")
    assert await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), request.configuration, valid_defaults) == SetupFailure("configuration_failed")
    assert not (await setup.store.read(review.connector_id)).configured


async def test_concurrent_settings_win_without_leaking_or_binding_unreviewed_configuration() -> None:
    setup = await _setup('{"type":"object","properties":{"team":{"type":"string"}},"additionalProperties":false}')
    service = create_portable_setup(setup.database, setup.store, clock=lambda: setup.now)
    catalog = DatabaseManagedConnectorCatalogStore(setup.database)
    request = replace(setup.command, configuration={"team": "suggested"})
    review = await service.prepare(request)
    assert isinstance(review, WaitingForUser)

    async def concurrent(connector_id: UUID, revision_id: UUID, values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        assert values.values == {"team": "corrected"}
        await save_settings(setup.database, connector_id, {"team": "existing"})
        return ConnectorConfigurationCheckResult(valid=True)

    result = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {"team": "corrected"}, concurrent)
    assert isinstance(result, NeedsAttention) and result.reason == "configuration_changed"
    assert not (await setup.store.read(review.connector_id)).configured
    assert await service.status_by_id(review.setup_id) == result
    assert (await catalog.read_configuration(review.connector_id)).configuration == SavedConfiguration({"team": "existing"})


async def test_rejected_default_check_leaves_both_configuration_and_target_unsaved(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def rejected(connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        assert (connector_id, revision_id) == (review.connector_id, review.active_revision_id)
        return ConnectorConfigurationCheckResult(valid=False)

    result = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, rejected)
    assert result == SetupFailure("configuration_failed")
    assert await service.status_by_id(review.setup_id) == review
    assert not (await setup.store.read(review.connector_id)).configured
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "not_configured"


async def test_unavailable_check_preserves_review_for_retry_and_replay_skips_validation(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    calls: list[UUID] = []

    async def retry(_connector_id: UUID, revision: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        calls.append(revision)
        if len(calls) == 1:
            raise PortableRuntimeUnavailable("private runtime failure")
        return ConnectorConfigurationCheckResult(valid=True)

    bindings = http_approvals({"listings": _PRIVATE})
    assert await service.approve(review.setup_id, bindings, {}, retry) == SetupFailure("unavailable")
    assert await service.status_by_id(review.setup_id) == review
    assert not (await setup.store.read(review.connector_id)).configured
    saved = await service.approve(review.setup_id, bindings, {}, retry)
    assert isinstance(saved, Ready)
    assert await service.approve(review.setup_id, bindings, {}, retry) == saved
    assert calls == [review.active_revision_id, review.active_revision_id]


async def test_concurrent_admin_save_is_not_replaced_by_the_default_check(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def concurrent_save(connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        await save_settings(setup.database, connector_id, {})
        return ConnectorConfigurationCheckResult(valid=True)

    result = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, concurrent_save)
    assert isinstance(result, NeedsAttention) and result.reason == "configuration_changed"
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "ready"


async def test_expiry_during_default_check_prevents_both_writes(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    async def slow_check(_connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        setup.now = review.expires_at
        return ConnectorConfigurationCheckResult(valid=True)

    result = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, slow_check)
    assert isinstance(result, NeedsAttention) and result.reason == "expired"
    assert not (await setup.store.read(review.connector_id)).configured
    assert await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id) == "not_configured"


async def test_normalized_replay_recovers_original_pending_review_without_granting_access(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    setup.now += timedelta(minutes=5)
    target, = setup.command.targets
    assert review.targets[0].origin == "https://listings.example"
    assert await service.prepare(replace(setup.command, targets=(replace(target, origin=review.targets[0].origin),))) == review
    assert await service.status_by_key(setup.command.idempotency_key) == review
    assert await service.prepare(replace(setup.command, targets=(replace(target, authentication_type="none"),))) == SetupFailure("idempotency_conflict")
    assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("change", [{"targets": (HttpTargetProposal("other", _PUBLIC.origin, "none", "configure"),)}, {"expected_active_revision_id": uuid4()}, {"connector_id": uuid4()}])
async def test_invalid_target_cannot_be_prepared(
    service: PortableSetupService, setup: Setup, change: dict[str, object],
) -> None:
    assert await service.prepare(replace(setup.command, **change)) == SetupFailure("ineligible")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")


async def test_cancel_does_not_consume_a_new_request_or_allow_late_approval(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    cancelled = await service.cancel(review.setup_id)
    assert isinstance(cancelled, NeedsAttention) and cancelled.reason == "cancelled"
    assert await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults) == cancelled
    assert await service.prepare(setup.command) == cancelled
    assert isinstance(await service.prepare(replace(setup.command, idempotency_key=uuid4())), WaitingForUser)


async def test_deadline_is_enforced_and_receipt_and_key_are_purged_together(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    setup.now = review.expires_at
    expired = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, valid_defaults)
    assert isinstance(expired, NeedsAttention) and expired.reason == "expired"
    assert not (await setup.store.read(setup.command.connector_id)).configured
    setup.now += timedelta(hours=24)
    assert await service.status_by_id(review.setup_id) == SetupFailure("not_found")
    assert await service.status_by_key(setup.command.idempotency_key) == SetupFailure("not_found")


async def test_administration_add_then_remove_invalidates_pending_link(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    await setup.store.put(setup.key, _PRIVATE)
    assert await service.prepare(replace(setup.command, idempotency_key=uuid4())) == SetupFailure("ineligible")
    version = (await setup.store.read(setup.key.connector_id)).configured[setup.key.target_id].version
    await setup.store.delete_version(setup.key, version)
    result = await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, valid_defaults)
    assert isinstance(result, NeedsAttention) and result.reason == "binding_changed"
    assert not (await setup.store.read(setup.command.connector_id)).configured


async def test_user_correction_is_final_and_readiness_tracks_exact_binding_not_visible_values(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    ready = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults)
    assert isinstance(ready, Ready) and ready.connector_id == review.connector_id
    setup.now = review.expires_at
    assert await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, valid_defaults) == ready
    assert await service.cancel(review.setup_id) == ready
    binding = (await setup.store.read(setup.command.connector_id)).configured["listings"]
    assert binding.authentication.origin == _PRIVATE.origin
    assert await setup.store.bearer_token_for(setup.key, binding.version) == _PRIVATE.bearer_token
    await setup.store.put(setup.key, _PRIVATE)
    result = await service.status_by_id(review.setup_id)
    assert isinstance(result, NeedsAttention) and result.reason == "binding_changed"


async def test_temporary_loss_of_decryption_does_not_invalidate_the_saved_receipt(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    ready = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults)
    assert isinstance(ready, Ready)
    offline = DatabasePortableHttpAuthenticationStore(setup.database, PrefixedTestCipher(), bearer_encryption_available=False)
    unavailable = create_portable_setup(setup.database, offline, clock=lambda: setup.now)
    assert await unavailable.status_by_id(review.setup_id) == SetupFailure("unavailable")
    assert await service.status_by_id(review.setup_id) == ready


async def test_disabling_authoring_blocks_review_and_approval_inside_the_transaction(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    settings = create_system_settings_service(setup.database)
    await settings.set_portable_connectors_enabled(
        "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=False),
    )
    assert await service.status_by_id(review.setup_id) == SetupFailure("not_found")
    assert await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults) == SetupFailure("not_found")
    assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("saved", [True, False])
async def test_publication_invalidates_pending_but_not_completed_reviews(
    service: PortableSetupService, setup: Setup, review: WaitingForUser, saved: bool,
) -> None:
    if saved:
        await service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, valid_defaults)
    publisher = ConnectorPublishingStoreService(setup.database, PUBLICATION_STATE_TABLE)
    await publisher.publish_connector(portable_permission_id(setup.command.connector_id))
    result = await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults)
    if saved:
        assert isinstance(result, Ready) and result.connector_id == review.connector_id
        assert (await setup.store.read(review.connector_id)).configured["listings"].authentication.origin == _PUBLIC.origin
    else:
        assert isinstance(result, NeedsAttention) and result.reason == "connector_unavailable"
        assert not (await setup.store.read(setup.command.connector_id)).configured


@pytest.mark.parametrize("committed", [True, False])
async def test_uncertain_commit_recovers_both_receipt_and_binding_or_neither(
    service: PortableSetupService, setup: Setup, review: WaitingForUser, monkeypatch: pytest.MonkeyPatch, committed: bool,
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
        async def checked(_connector_id: UUID, revision_id: UUID, _values: SavedConfiguration) -> ConnectorConfigurationCheckResult:
            patch.setattr(setup.database, "session", interrupted)
            return ConnectorConfigurationCheckResult(valid=True)

        assert await service.approve(review.setup_id, http_approvals({"listings": _PRIVATE}), {}, checked) == SetupFailure("write_unconfirmed")
    result = await service.status_by_id(review.setup_id)
    assert result == (Ready(review.setup_id, review.expires_at, review.connector_id, review.active_revision_id) if committed else review)
    bindings = await setup.store.read(setup.command.connector_id)
    assert ("listings" in bindings.configured) is committed
    status = await DatabaseManagedPortableReadinessStore(setup.database).read_status(review.connector_id)
    assert status == ("ready" if committed else "not_configured")


async def test_independent_links_racing_for_one_target_cannot_overwrite_each_other(
    service: PortableSetupService, setup: Setup, review: WaitingForUser,
) -> None:
    other = await service.prepare(replace(setup.command, idempotency_key=uuid4()))
    assert isinstance(other, WaitingForUser)
    outcomes = await asyncio.gather(service.approve(review.setup_id, http_approvals({"listings": _PUBLIC}), {}, valid_defaults), service.approve(other.setup_id, http_approvals({"listings": _PRIVATE}), {}, valid_defaults))
    winner, = [result for result in outcomes if isinstance(result, Ready)]
    loser, = [result for result in outcomes if isinstance(result, NeedsAttention)]
    assert loser.reason == "binding_changed"
    expected = _PUBLIC if winner.setup_id == review.setup_id else _PRIVATE
    assert (await setup.store.read(winner.connector_id)).configured["listings"].authentication.origin == expected.origin
