from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx2
import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.support.shared_oauth import shared_oauth_document
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth import ConnectorOAuth
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage_adapters import PersistedConnectorOAuthStorage

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import AggregateHarness, command as aggregate_command, database_harness
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.tools.names import PublicToolIdentity, PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.catalog.lifecycle import DownstreamConnectorCatalogLifecycle
from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError, PersonalDiscoveryUnavailableError
from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    DeleteCredential,
    DiscoveryActivationConflict,
    ReplaceCredential,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorHealthy,
    ConnectorUnhealthy,
    DiscoveredToolWithoutOutputSchema,
    DiscoveryFailed,
    DiscoveryResult,
    DiscoverySucceeded,
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
    OAuthConnectorDefinition,
    OAuthCredentialState,
    ToolCatalogSnapshot,
    ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery


pytestmark = pytest.mark.asyncio
QUERY = ConnectorIdQuery(connector_id="alpha")
CHECKED = datetime(2026, 3, 1, tzinfo=UTC)
SEARCH = CapabilityRef("downstream_mcp", "alpha", "tool", "search")


class Discovery:
    def __init__(self, result: DiscoveryResult) -> None:
        self.result = result
        self.calls: list[DiscoverDownstreamTools] = []
        self.native: tuple[PublicToolIdentity, ...] = ()

    async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
        self.calls.append(command)
        return self.result

    async def identities(self) -> tuple[PublicToolIdentity, ...]:
        return self.native


def _success(*names: str) -> DiscoverySucceeded:
    return DiscoverySucceeded(snapshot=ToolCatalogSnapshot(
        connector_id="alpha", discovered_at=CHECKED,
        tools=tuple(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="alpha", downstream_name=name),
            title=name, description=name, input_schema={"type": "object"},
        ) for name in names),
    ))


@pytest_asyncio.fixture
async def harness() -> AsyncIterator[AggregateHarness]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield await database_harness(runtime.database, lambda phase: None)
    finally:
        await runtime.shutdown()


def _lifecycle(harness: AggregateHarness, discovery: Discovery) -> DownstreamConnectorCatalogLifecycle:
    queries = DownstreamConnectorQueries(
        harness.definitions, harness.credentials, harness.catalogs, harness.health, harness.publishing,
    )
    return DownstreamConnectorCatalogLifecycle(discovery, harness.unit_of_work, queries, discovery)


@pytest.mark.parametrize("competing_sign_in", ["none", "replace", "restore"])
async def test_discovery_accepts_only_its_own_persisted_oauth_rotation(
    harness: AggregateHarness, competing_sign_in: str,
) -> None:
    expired = shared_oauth_document(expired=True)
    credential = OAuthCredentialState(connector_id="alpha", authorization=SecretStr(expired.model_dump_json()))
    await harness.unit_of_work.create(aggregate_command().model_copy(update={
        "definition": OAuthConnectorDefinition(connector_id="alpha", display_name="Alpha", endpoint_url=expired.endpoint_url),
        "credential": ReplaceCredential(credential=credential),
    }))

    def handle(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://auth.example/token":
            assert b"refresh_token=old-refresh" in request.content
            return httpx2.Response(200, json={
                "access_token": "new-access", "refresh_token": "rotated-refresh", "token_type": "Bearer", "expires_in": 3600,
            })
        assert request.headers["authorization"] == "Bearer new-access"
        return httpx2.Response(200, json={})

    class RotatingDiscovery(Discovery):
        async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
            storage = PersistedConnectorOAuthStorage(expired, command.definition.connector_id, harness.credentials)
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle), auth=ConnectorOAuth(storage)) as client:
                assert (await client.post(expired.endpoint_url)).status_code == 200
            assert "rotated-refresh" in storage.export().get_secret_value()
            if competing_sign_in != "none":
                external = SecretStr(shared_oauth_document().model_dump_json())
                assert await harness.credentials.replace_oauth_authorization("alpha", storage.export(), external)
                if competing_sign_in == "restore":
                    assert await harness.credentials.replace_oauth_authorization("alpha", external, storage.export())
            return await super().discover(command)

    success = _success("search")
    lifecycle = _lifecycle(harness, RotatingDiscovery(success))
    if competing_sign_in != "none":
        with pytest.raises(ObsoleteDownstreamCatalogError):
            await lifecycle.refresh_preserving_activation("alpha")
    else:
        assert await lifecycle.refresh_preserving_activation("alpha") == success
        assert (await harness.catalogs.get(QUERY)).snapshot == success.snapshot


@pytest.mark.parametrize("auth", ("none", "static_bearer", "oauth"))
async def test_repeated_refresh_uses_saved_connection_and_keeps_activation_and_publication(
    harness: AggregateHarness, auth: str,
) -> None:
    command = aggregate_command()
    if auth == "none":
        command = command.model_copy(update={
            "definition": NoAuthConnectorDefinition(connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp"),
            "credential": ReplaceCredential(credential=NoAuthCredentialState(connector_id="alpha")),
        })
    if auth == "oauth":
        command = command.model_copy(update={
            "definition": OAuthConnectorDefinition(connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp"),
            "credential": ReplaceCredential(credential=OAuthCredentialState(connector_id="alpha", authorization="saved")),
        })
    await harness.unit_of_work.create(command)
    await harness.activations.set_status(SEARCH, ActivationStatus.ENABLED)
    await harness.publishing.publish_connector("alpha")
    success = _success("search", "new")
    discovery = Discovery(success)
    lifecycle = _lifecycle(harness, discovery)
    before = len(await harness.events.list_after(0, 100))

    for _ in range(2):
        assert await lifecycle.refresh_preserving_activation("alpha") == success

    assert discovery.calls == [DiscoverDownstreamTools(definition=command.definition, credential=command.credential.credential)] * 2
    assert (await harness.catalogs.get(QUERY)).snapshot == success.snapshot
    assert (await harness.health.get(QUERY)).health == ConnectorHealthy(connector_id="alpha", checked_at=CHECKED)
    assert await harness.activations.get_connector_statuses("downstream_mcp", "alpha", "tool") == {"search": ActivationStatus.ENABLED}
    assert await harness.publishing.is_published("alpha")
    events = await harness.events.list_after(0, 100)
    assert [entry.event.event_type for entry in events[before:]] == ["connector.discovery.changed"] * 2


async def test_personal_oauth_rejected_before_discovery(harness: AggregateHarness) -> None:
    await harness.unit_of_work.create(aggregate_command().model_copy(update={
        "definition": OAuthConnectorDefinition(
            connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp", authorization_mode="personal",
        ),
        "credential": DeleteCredential(),
    }))
    discovery = Discovery(_success())
    with pytest.raises(PersonalDiscoveryUnavailableError):
        await _lifecycle(harness, discovery).refresh_preserving_activation("alpha")
    assert not discovery.calls


async def test_failure_invalidates_only_derived_catalog_and_sanitizes_health(harness: AggregateHarness) -> None:
    await harness.unit_of_work.create(aggregate_command())
    await harness.activations.set_status(SEARCH, ActivationStatus.ENABLED)
    discovery = Discovery(DiscoveryFailed(connector_id="alpha", attempted_at=CHECKED, reason="Bearer secret-sentinel"))
    lifecycle = _lifecycle(harness, discovery)

    result = await lifecycle.refresh_preserving_activation("alpha")

    assert result == DiscoveryFailed(connector_id="alpha", attempted_at=CHECKED, reason="Downstream discovery failed")
    assert (await harness.health.get(QUERY)).health == ConnectorUnhealthy(
        connector_id="alpha", checked_at=CHECKED, reason="Downstream discovery failed",
    )
    assert not (await harness.catalogs.get(QUERY)).found
    assert await harness.activations.get_status(SEARCH) == ActivationStatus.ENABLED


async def test_empty_snapshot_requires_no_lost_choices_but_default_refresh_still_reconciles(harness: AggregateHarness) -> None:
    await harness.unit_of_work.create(aggregate_command())
    await harness.activations.set_status(SEARCH, ActivationStatus.DISABLED)
    discovery = Discovery(_success())
    lifecycle = _lifecycle(harness, discovery)

    with pytest.raises(DiscoveryActivationConflict):
        await lifecycle.refresh_preserving_activation("alpha")
    assert await harness.activations.get_connector_statuses("downstream_mcp", "alpha", "tool") == {"search": ActivationStatus.DISABLED}
    assert await lifecycle.refresh("alpha") == discovery.result
    assert not await harness.activations.get_connector_statuses("downstream_mcp", "alpha", "tool")
    assert await lifecycle.refresh_preserving_activation("alpha") == discovery.result


async def test_competing_refresh_invalidates_pending_discovery_without_another_event(harness: AggregateHarness) -> None:
    await harness.unit_of_work.create(aggregate_command())
    winner = _success("winner")

    class CompetingDiscovery(Discovery):
        async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
            await _lifecycle(harness, Discovery(winner)).refresh_preserving_activation(command.definition.connector_id)
            return self.result

    lifecycle = _lifecycle(harness, CompetingDiscovery(_success("obsolete")))
    with pytest.raises(ObsoleteDownstreamCatalogError):
        await lifecycle.refresh_preserving_activation("alpha")
    assert (await harness.catalogs.get(QUERY)).snapshot == winner.snapshot
    assert len(await harness.events.list_after(0, 100)) == 2


async def test_published_name_collision_rejects_candidate_without_event(harness: AggregateHarness) -> None:
    command = aggregate_command()
    await harness.unit_of_work.create(command)
    await harness.publishing.publish_connector("alpha")
    discovery = Discovery(_success("search"))
    discovery.native = (PublicToolIdentity(
        connector_id="other", tool_name_prefix=command.definition.tool_name_prefix, operation_name="search",
    ),)
    events = await harness.events.list_after(0, 100)
    with pytest.raises(PublicToolNameConflictError):
        await _lifecycle(harness, discovery).refresh_preserving_activation("alpha")
    assert (await harness.catalogs.get(QUERY)).snapshot == command.catalog.snapshot
    assert await harness.events.list_after(0, 100) == events
