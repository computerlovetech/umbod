from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.downstream_mcp_aggregates import _command, _database_harness
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition, OAuthCredentialState
from umbod.core.connectors.downstream_mcp.setup.authentication import NoAuthentication, OAuthAuthentication, StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_setup_schema import Proposal
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup,
    PendingDownstreamUpdate, PrepareDownstreamSetup, ReprepareDownstreamSetup, register_setup_in_session,
)
from umbod.core.connectors.portable.setup import SetupFailure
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
    harness = await _database_harness(runtime.database, lambda _phase: None)
    initial = _command()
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
