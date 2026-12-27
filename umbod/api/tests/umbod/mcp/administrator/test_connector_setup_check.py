from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from tests.support.personal_oauth_setup import SETUP_CALLBACK
from tests.umbod.core.connectors.downstream_mcp.personal_oauth_setup.test_administration import (
    CONFIDENTIAL, IssuerMismatch, administration, creator,
)
from tests.umbod.core.connectors.downstream_mcp.personal_oauth_setup.test_service import MismatchedSetupProvider
from tests.umbod.core.connectors.downstream_mcp.test_personal_catalogue_management import command
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.setup import DiscoveredPersonalOAuthSetupProvider
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationQuery, PersonalOAuthSettings
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthSetupQuery, PersonalOAuthSnapshot
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup import PersonalOAuthSetupStoreService
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.setup_schema import (
    PERSONAL_OAUTH_SETUP_TABLE, PersonalOAuthSetupKey, PersonalOAuthSetupRecord,
)
from umbod.core.persistence import Database, PersistenceRuntime, TransactionMode, UpsertCommand
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)

pytestmark = pytest.mark.asyncio
CONNECTOR = {"connector_kind": "downstream_mcp", "connector_id": "personal"}
INSPECT = {"request": {"operation": "read_connector_configuration", "connector": CONNECTOR}}
CHECK = {"operation": "check_connector_setup", "connector": CONNECTOR}


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> IssuerMismatch:
    mismatch = IssuerMismatch("discovery")
    monkeypatch.setattr(DiscoveredPersonalOAuthSetupProvider, "validate", mismatch.validate)
    monkeypatch.setattr(DiscoveredPersonalOAuthSetupProvider, "discover", mismatch.discover)
    return mismatch


@asynccontextmanager
async def administrator(
    telemetry: McpTelemetryDependencies, *, enabled: bool = True, oauth: bool = True,
    persistence: PersistenceRuntime | None = None,
) -> AsyncIterator[Client]:
    defaults = application_settings()
    settings = defaults.model_copy(update={
        "personal_connections": PersonalConnectionsConfig(enabled=enabled, oauth_enabled=oauth, identity_namespace="test:trusted"),
        "endpoints": defaults.endpoints.model_copy(update={"api_base_url": "https://umbod.example"}),
    })

    async def provision(database: Database) -> None:
        cipher = ConnectorCiphers.from_settings(settings.connector_security).downstream_mcp
        stores = await create_downstream_mcp_stores(cipher, database, oauth_application_encryption_available=True)
        policy = PersonalOAuthSettings(client=CONFIDENTIAL, requested_scopes=("read",))
        await administration(stores, MismatchedSetupProvider()).create(
            creator(stores), command().model_copy(update={"oauth_configuration": policy}),
        )

    async with (
        application(settings, telemetry, provision=provision, shared_persistence=persistence) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        yield client


async def test_local_inspection_then_one_check_recovers_issuer_without_changing_policy(
    telemetry: McpTelemetryDependencies, provider: IssuerMismatch,
) -> None:
    async with administrator(telemetry) as client:
        inspected = await client.call_tool("admin_inspect", INSPECT)
        configuration = inspected.structured_content["result"]["result"]
        setup = configuration["setup"]
        overview = setup["personal_oauth"]
        evidence = overview["setup"]
        assert len({setup["revision"], overview["policy"]["revision"], evidence["revision"]}) == 3
        assert evidence["policy_revision"] == overview["policy"]["revision"]
        assert evidence["redirect_uri"] == SETUP_CALLBACK
        assert evidence["state"]["status"] == "scope_mismatch"
        assert evidence["state"]["returned_scopes"] == ["candidate.read"]
        assert overview["outcome"] == "changes_required" and not configuration["can_publish"]
        assert not provider.calls

        request = {"request": {**CHECK, "expected_revision": evidence["revision"]}}
        checked = await client.call_tool("admin_apply", request)
        envelope = checked.structured_content["result"]
        assert envelope["operation"] == "check_connector_setup" and envelope["result"]["connector"] == CONNECTOR
        result = envelope["result"]["personal_oauth"]
        assert result["policy"] == overview["policy"]
        assert result["setup"]["state"]["discovery"]["issuer_url"] == "https://issuer.example"
        assert result["outcome"] == "changes_required" and result["next_action"] == "review_configuration"
        assert result["setup"]["revision"] != evidence["revision"]
        stale = await client.call_tool("admin_apply", request, raise_on_error=False)
        assert stale.is_error and "read_connector_configuration" in repr(stale.content)
        assert stale.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "inspect_before_retry"
        assert provider.calls == ["validate", "discover"]
        exposed = repr((inspected, checked, stale, telemetry.invocation_log_sink.invocation_records()))
        for forbidden in ("client_id", "private-value", "downstream_response", "attempt_id"):
            assert forbidden not in exposed


@pytest.mark.parametrize("enabled", [False, True])
async def test_check_without_personal_connections_or_callback_never_contacts_provider(
    telemetry: McpTelemetryDependencies, provider: IssuerMismatch, enabled: bool,
) -> None:
    async with administrator(telemetry, enabled=enabled, oauth=False) as client:
        inspected = await client.call_tool("admin_inspect", INSPECT)
        setup = inspected.structured_content["result"]["result"]["setup"]
        if enabled:
            overview = setup["personal_oauth"]
            assert overview["outcome"] == "unavailable" and overview["next_action"] == "resolve_deployment"
            assert "policy" in overview and "setup" not in overview
        else:
            assert setup["personal_oauth"] == {"outcome": "unavailable", "next_action": "inspect_again"}
        denied = await client.call_tool("admin_apply", {"request": {**CHECK, "expected_revision": "opaque"}}, raise_on_error=False)
        assert denied.is_error and not provider.calls


async def test_malformed_setup_receipt_preserves_generic_inspection(
    telemetry: McpTelemetryDependencies, provider: IssuerMismatch, shared_persistence: PersistenceRuntime,
) -> None:
    async with administrator(telemetry, persistence=shared_persistence) as client:
        async with shared_persistence.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.upsert(PERSONAL_OAUTH_SETUP_TABLE, UpsertCommand(
                key=PersonalOAuthSetupKey(connector_id="personal"),
                row=PersonalOAuthSetupRecord(connector_id="personal", document="read-sentinel"),
            ))
        inspected = await client.call_tool("admin_inspect", INSPECT)
        configuration = inspected.structured_content["result"]["result"]
        assert not configuration["can_publish"] and configuration["diagnostic"] == "oauth_setup_required"
        setup = configuration["setup"]
        assert setup["revision"] and setup["credential_actions"] == []
        assert setup["personal_oauth"] == {"outcome": "unavailable", "next_action": "inspect_again"}
        assert "read-sentinel" not in repr(inspected) and not provider.calls


async def test_publication_change_during_oauth_read_returns_fresh_state_without_setup(
    telemetry: McpTelemetryDependencies, shared_persistence: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with administrator(telemetry, persistence=shared_persistence) as client:
        publishing = await create_connector_publishing_store(shared_persistence.database)
        snapshot = PersonalOAuthSetupStoreService.snapshot

        async def publish_during_read(
            store: PersonalOAuthSetupStoreService, query: PersonalOAuthSetupQuery | PersonalOAuthConfigurationQuery,
        ) -> PersonalOAuthSnapshot:
            result = await snapshot(store, query)
            await publishing.publish_connector(query.connector_id)
            return result

        monkeypatch.setattr(PersonalOAuthSetupStoreService, "snapshot", publish_during_read)
        inspected = await client.call_tool("admin_inspect", INSPECT)
        configuration = inspected.structured_content["result"]["result"]
        assert configuration["publication_state"] == "published" and configuration["setup"] == "unavailable"


async def test_check_distinguishes_invalid_input_from_uncertain_completion(
    telemetry: McpTelemetryDependencies, provider: IssuerMismatch, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with administrator(telemetry) as client:
        inspected = await client.call_tool("admin_inspect", INSPECT)
        revision = inspected.structured_content["result"]["result"]["setup"]["personal_oauth"]["setup"]["revision"]
        request = {**CHECK, "expected_revision": revision}
        invalid = await client.call_tool("admin_apply", {"request": {**request, "client_secret": "input-sentinel"}}, raise_on_error=False)
        assert invalid.is_error and not provider.calls
        monkeypatch.setattr(PersonalOAuthSetupStoreService, "complete", AsyncMock(side_effect=RuntimeError("failure-sentinel")))
        failed = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        assert failed.is_error and provider.calls == ["validate"]
        guidance = failed.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["operation_state"] == "unknown" and guidance["recovery"]["retry"] == "inspect_before_retry"
        assert "read_connector_configuration" in repr(failed.content)
        assert "sentinel" not in repr((invalid, failed, telemetry.invocation_log_sink.invocation_records()))
