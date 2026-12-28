from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import command, database_harness
from tests.umbod.core.connectors.downstream_mcp.management.test_setup_update import updater
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition, OAuthCredentialState
from umbod.core.connectors.downstream_mcp.setup.authentication import NoAuthentication, OAuthAuthentication, StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_setup_schema import Proposal
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup,
    PendingDownstreamUpdate, PrepareDownstreamSetup, RegisteredDownstreamSetup, ReprepareDownstreamSetup, register_setup_in_session,
)
from umbod.core.connectors.sdk.setup import SetupFailure
from umbod.core.persistence import TransactionMode

pytestmark = pytest.mark.asyncio


def _request(endpoint: str) -> PrepareDownstreamSetup:
    return PrepareDownstreamSetup(
        endpoint_url=endpoint, display_name=" Listings ", idempotency_key=uuid4(),
        capability_description=" Search for listings ", tool_name_prefix="search", public_path="/mcp/proxies/find",
    )


@pytest.mark.parametrize("endpoint", [
    "https://mcp.example/mcp/sk_live_example", "https://mcp.example/eyJabc.def.ghi",
    "https://mcp.example/mcp/token/value", "https://mcp.example/ghp_example",
    "https://alice:secret@mcp.example/api", "https://mcp.example/api?key=secret", "https://mcp.example/api#token",
    "https://127.0.0.1/mcp", "https://localhost/mcp", "https://mcp.local/mcp", "https://mcp.example:8443/path",
    "http://example.org/mcp", "https://mcp.example/../secret", "https://mcp.example/%2e%2e",
    "https://mcp.example//ambiguous", "https://mcp.example/\\evil", "https://mcp.example/path\n",
])
async def test_invalid_proposal_does_not_reserve_key_or_expose_endpoint(endpoint: str) -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    service = DownstreamSetupService(runtime.database, clock=utc_now)
    request = _request(endpoint)
    assert await service.prepare(request) == SetupFailure("ineligible")
    assert await service.status_by_key(request.idempotency_key) == SetupFailure("not_found")


async def test_partial_review_leaves_missing_metadata_for_browser_entry() -> None:
    proposal = Proposal.model_validate({"kind": "pending", "display_name": "Listings", "endpoint_url": "https://mcp.example"})
    assert (proposal.capability_description, proposal.tool_name_prefix, proposal.public_path) == ("", "", "")
    assert proposal.review_version == 0 and proposal.effective() == proposal
    assert "correction" not in proposal.model_dump(exclude_defaults=True)


async def test_invalid_metadata_is_rejected_before_review() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    service = DownstreamSetupService(runtime.database, clock=utc_now)
    request = _request("https://mcp.example/mcp")
    for invalid in (
        replace(request, capability_description=" "), replace(request, capability_description="Search\nlistings"),
        replace(request, tool_name_prefix="two words"), replace(request, public_path="/mcp/proxies/oauth"),
    ):
        assert await service.prepare(invalid) == SetupFailure("ineligible")
    assert await service.status_by_key(request.idempotency_key) == SetupFailure("not_found")


async def test_normalized_replay_cancellation_and_retention() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    now = datetime.now(UTC)
    service = DownstreamSetupService(runtime.database, clock=lambda: now)
    request = _request("https://MCP.example/v1/Mcp")
    pending = await service.prepare(request)
    assert isinstance(pending, PendingDownstreamSetup)
    assert pending.endpoint_url == "https://mcp.example/v1/Mcp"
    assert pending.display_name == "Listings"
    assert pending.capability_description == "Search for listings"
    assert pending.tool_name_prefix == "search"
    assert pending.public_path == "/mcp/proxies/find"
    for changed in (
        replace(request, capability_description="Find houses"), replace(request, tool_name_prefix="home"),
        replace(request, public_path="/mcp/proxies/listings"),
    ):
        assert await service.prepare(changed) == SetupFailure("idempotency_conflict")
    assert await service.prepare(replace(request, endpoint_url=pending.endpoint_url, display_name="Listings")) == pending
    assert await service.prepare(replace(request, display_name="Updated")) == SetupFailure("idempotency_conflict")
    cancelled = ClosedDownstreamSetup(pending.setup_id, pending.expires_at, "cancelled")
    assert await service.cancel(pending.setup_id) == cancelled
    assert await service.prepare(request) == cancelled
    assert await service.status_by_key(request.idempotency_key) == cancelled
    now += timedelta(days=1)
    assert await service.status_by_id(pending.setup_id) == SetupFailure("not_found")
    assert await service.status_by_key(request.idempotency_key) == SetupFailure("not_found")


async def test_shared_oauth_only_allows_preserving_the_original_destination_until_expiry() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    now = datetime.now(UTC)
    service = DownstreamSetupService(runtime.database, clock=lambda: now)
    harness = await database_harness(runtime.database, lambda _phase: None)
    initial = command()
    definition = OAuthConnectorDefinition(
        connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test:8443/mcp",
    )
    credential = OAuthCredentialState(connector_id="alpha", authorization="private-authorization")
    await harness.unit_of_work.create(initial.model_copy(update={
        "definition": definition, "credential": initial.credential.model_copy(update={"credential": credential}),
    }))
    snapshot = await inspect_downstream_setup(runtime.database, "alpha")
    assert isinstance(snapshot, DownstreamSnapshot)
    request = replace(_request(""), connector_id="alpha", expected_revision=snapshot.revision)
    pending = await service.prepare(request)
    assert isinstance(pending, PendingDownstreamSetup)
    preserve = ReprepareDownstreamSetup(
        review_version=0, endpoint_url=definition.endpoint_url,
        authentication=OAuthAuthentication(auth_type="oauth", authorization_mode="shared"), credential_action="preserve",
    )
    for invalid in (
        {"endpoint_url": "https://other.example/mcp"},
        {"authentication": OAuthAuthentication(auth_type="oauth", authorization_mode="personal")},
        {"authentication": NoAuthentication(auth_type="none"), "credential_action": "remove"},
        {"authentication": StaticAuthentication(auth_type="static_bearer"), "credential_action": "replace"},
    ):
        assert await service.reprepare(pending.setup_id, preserve.model_copy(update=invalid)) == SetupFailure("ineligible")
    now = pending.expires_at - timedelta(seconds=1)
    review = await service.reprepare(pending.setup_id, preserve)
    assert isinstance(review, PendingDownstreamUpdate)
    assert review.review_version == 1 and review.expires_at == pending.expires_at
    assert review.current_authentication == preserve.authentication
    assert "private-authorization" not in repr(review)
    now = pending.expires_at
    assert await service.reprepare(pending.setup_id, preserve.model_copy(update={"review_version": 1})) == SetupFailure("ineligible")
    assert await service.browser_review(pending.setup_id) == ClosedDownstreamSetup(pending.setup_id, pending.expires_at, "expired")
    assert await inspect_downstream_setup(runtime.database, "alpha") == snapshot


async def test_deadline_is_enforced_at_registration_even_without_an_intervening_read() -> None:
    runtime = create_inmemory_runtime()
    await runtime.readiness.ensure_ready()
    now = datetime.now(UTC) - timedelta(minutes=16)
    service = DownstreamSetupService(runtime.database, clock=lambda: now)
    pending = await service.prepare(_request("https://mcp.example"))
    assert isinstance(pending, PendingDownstreamSetup)
    with pytest.raises(DownstreamSetupConflict):
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(session, pending.setup_id, "listings", "shared")
    now = pending.expires_at
    assert await service.cancel(pending.setup_id) == ClosedDownstreamSetup(pending.setup_id, pending.expires_at, "expired")


@pytest_asyncio.fixture
async def static_update() -> AsyncIterator[tuple[DownstreamSetupService, PrepareDownstreamSetup]]:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await database_harness(runtime.database, lambda _phase: None)
        await harness.unit_of_work.create(command())
        snapshot = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(snapshot, DownstreamSnapshot)
        yield DownstreamSetupService(runtime.database, clock=utc_now), PrepareDownstreamSetup(
            "", "Proposed", uuid4(), "", "", "", connector_id="alpha", expected_revision=snapshot.revision,
        )
    finally:
        await runtime.shutdown()


async def test_registered_key_replays_while_new_key_rejects_stale_snapshot() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await database_harness(runtime.database, lambda _phase: None)
        initial = command()
        await harness.unit_of_work.create(initial)
        snapshot = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(snapshot, DownstreamSnapshot)
        setup = DownstreamSetupService(runtime.database, clock=utc_now)
        request = PrepareDownstreamSetup(
            "", "Proposed", uuid4(), "", "", "", connector_id="alpha", expected_revision=snapshot.revision,
        )
        pending = await setup.prepare(request)
        assert isinstance(pending, PendingDownstreamSetup)
        corrected = initial.definition.model_copy(update={"display_name": "Corrected"})
        await updater(harness.unit_of_work, AsyncMock()).update(
            initial.definition, corrected, "", setup_id=pending.setup_id, review_version=0,
        )
        assert await setup.prepare(replace(request, idempotency_key=uuid4())) == SetupFailure("ineligible")
        receipt = await setup.prepare(request)
        assert isinstance(receipt, RegisteredDownstreamSetup)
        assert receipt.connector_id == "alpha" and receipt.setup_id == pending.setup_id
    finally:
        await runtime.shutdown()


async def test_static_destination_and_header_changes_require_explicit_replacement(
    static_update: tuple[DownstreamSetupService, PrepareDownstreamSetup],
) -> None:
    setup, request = static_update
    header = StaticAuthentication(auth_type="static_bearer", header_type="custom", custom_header_name="X-Key")
    for invalid in (replace(request, authentication=header), replace(request, endpoint_url="https://different.example/mcp")):
        assert await setup.prepare(invalid) == SetupFailure("ineligible")
    assert await setup.status_by_key(request.idempotency_key) == SetupFailure("not_found")


def _correction() -> ReprepareDownstreamSetup:
    return ReprepareDownstreamSetup(
        review_version=0, endpoint_url="https://new.example/mcp", credential_action="replace",
        authentication=StaticAuthentication(auth_type="static_bearer", header_type="basic"),
    )


async def test_correction_keeps_original_prepare_identity_and_private_endpoint(
    static_update: tuple[DownstreamSetupService, PrepareDownstreamSetup],
) -> None:
    setup, request = static_update
    header = StaticAuthentication(auth_type="static_bearer", header_type="custom", custom_header_name="X-Key")
    request = replace(request, authentication=header, credential_action="replace")
    pending = await setup.prepare(request)
    assert isinstance(pending, PendingDownstreamSetup)
    corrected = await setup.reprepare(pending.setup_id, _correction())
    assert isinstance(corrected, PendingDownstreamUpdate)
    replay = await setup.prepare(request)
    assert replay == pending
    assert replay.authentication == header and replay.endpoint_url == ""
    assert await setup.status_by_key(request.idempotency_key) == replay
    assert await setup.prepare(replace(request, display_name="Other")) == SetupFailure("idempotency_conflict")
    assert await setup.browser_review(pending.setup_id) == corrected


async def test_reverting_settings_fences_both_stale_review_versions(
    static_update: tuple[DownstreamSetupService, PrepareDownstreamSetup],
) -> None:
    setup, request = static_update
    pending = await setup.prepare(request)
    assert isinstance(pending, PendingDownstreamSetup)
    original = await setup.browser_review(pending.setup_id)
    assert isinstance(original, PendingDownstreamUpdate)
    changed = await setup.reprepare(pending.setup_id, _correction())
    assert isinstance(changed, PendingDownstreamUpdate) and changed.review_version == 1
    reverted = await setup.reprepare(pending.setup_id, ReprepareDownstreamSetup(
        review_version=1, endpoint_url=original.endpoint_url,
        authentication=original.current_authentication, credential_action="preserve",
    ))
    assert reverted == replace(original, review_version=2)
    for version in (0, 1):
        stale = _correction().model_copy(update={"review_version": version})
        assert await setup.reprepare(pending.setup_id, stale) == SetupFailure("ineligible")
    assert await setup.browser_review(pending.setup_id) == reverted


async def test_static_review_rejects_redirected_preservation_and_oauth_transitions(
    static_update: tuple[DownstreamSetupService, PrepareDownstreamSetup],
) -> None:
    setup, request = static_update
    pending = await setup.prepare(request)
    assert isinstance(pending, PendingDownstreamSetup)
    original = await setup.browser_review(pending.setup_id)
    assert isinstance(original, PendingDownstreamUpdate)
    for invalid in (
        {"credential_action": "preserve", "authentication": original.current_authentication},
        {"credential_action": "preserve", "endpoint_url": original.endpoint_url},
        {"authentication": OAuthAuthentication(auth_type="oauth", authorization_mode="shared")},
        {"authentication": OAuthAuthentication(auth_type="oauth", authorization_mode="personal")},
    ):
        correction = _correction().model_copy(update=invalid)
        assert await setup.reprepare(pending.setup_id, correction) == SetupFailure("ineligible")
    assert await setup.browser_review(pending.setup_id) == original
