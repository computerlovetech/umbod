from datetime import UTC, datetime
from functools import partial
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client
from pydantic import SecretStr

from tests.support.connector_plugins import TestConnectorAdminConfiguration as NativeConfiguration, TestConnectorPlugin
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.personal_oauth_setup import install_setup_validation
from umbod.config import AppConfig
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.configuration import ConnectorConfigurationRegistry, ConnectorConfigurationService
from umbod.core.configuration.persistence.factories import create_encrypted_connector_configuration_store
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt, NoAuthConnectorDefinition, OAuthConnectorDefinition, ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_DEFINITION_TABLE,
    TOOL_CATALOG_TABLE,
    ConnectorDefinitionStoreService,
    ReplaceToolCatalog,
    SaveConnectorDefinition,
    ToolCatalogStoreService,
)
from umbod.core.persistence import Database
from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)
from tests.umbod.mcp.administrator.review_support import DOWNSTREAM


NATIVE = {"connector_kind": "native", "connector_id": "test"}
OPERATION = "set_connector_publication"


def publication(connector: dict[str, str], state: str) -> dict[str, Any]:
    return {"request": {"operation": OPERATION, "connector": connector, "publication_state": state}}


async def inspect(client: Client[Any], connector: dict[str, str]) -> dict[str, Any]:
    result = await client.call_tool("admin_inspect", {"request": {
        "operation": "read_connector_configuration", "connector": connector,
    }})
    return result.structured_content["result"]["result"]


async def configure_native(settings: AppConfig, database: Database, *, key: str = "test-key") -> None:
    service = ConnectorConfigurationService(
        registry=ConnectorConfigurationRegistry(schemas={"test": NativeConfiguration}),
        store=await create_encrypted_connector_configuration_store(database),
        cipher=ConnectorCiphers.from_settings(settings.connector_security).configuration,
    )
    await service.save_current_configuration("test", NativeConfiguration(
        instance_name="private-instance", api_key=SecretStr(key), default_response="private-response",
    ))


async def register_downstream(database: Database) -> None:
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(
        SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id="reports", display_name="Reports", endpoint_url="https://private.example.test/mcp",
        ))
    )


async def configure_downstream(database: Database) -> None:
    await register_downstream(database)
    await ToolCatalogStoreService(database, TOOL_CATALOG_TABLE).replace(
        ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
            connector_id="reports", discovered_at=datetime.now(UTC), tools=(),
            prompts=(DiscoveredPrompt(name="summary", title="Summary", description="Summarize", arguments=()),),
        ))
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("connector", [NATIVE, DOWNSTREAM])
async def test_publication_without_elicitation_changes_only_publication(
    telemetry: McpTelemetryDependencies, connector: dict[str, str],
) -> None:
    settings = application_settings()
    provision = partial(configure_native, settings) if connector == NATIVE else configure_downstream
    async with (
        application(settings, telemetry, provision=provision, registrations=[TestConnectorPlugin.registration()]) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        before = await inspect(client, connector)
        assert before["connector"] == connector and before["publication_state"] == "unpublished"
        assert before["can_publish"] is True and before["diagnostic"] == "ready"
        assert "private" not in repr(before)
        for desired in ("published", "published", "unpublished", "unpublished"):
            result = await client.call_tool("admin_apply", publication(connector, desired))
            expected = {**before, "publication_state": desired}
            assert result.structured_content["result"] == {
                "operation": OPERATION, "result": {key: value for key, value in expected.items() if key != "setup"},
            }
            assert await inspect(client, connector) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("connector, diagnostic", [
    (NATIVE, "not_configured"), (NATIVE, "invalid_configuration"), (DOWNSTREAM, "discovery_required"),
])
async def test_inspection_reports_safe_publication_blockers(
    telemetry: McpTelemetryDependencies, connector: dict[str, str], diagnostic: str,
) -> None:
    settings = application_settings()
    provision = register_downstream
    if diagnostic == "invalid_configuration":
        provision = partial(configure_native, settings, key="invalid-secret")
    accept = AsyncMock(return_value={"value": True})
    async with (
        application(settings, telemetry, provision=provision, registrations=[TestConnectorPlugin.registration()]) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=accept) as client,
    ):
        before = await inspect(client, connector)
        assert before["can_publish"] is False and before["diagnostic"] == diagnostic
        assert before["publication_state"] == "unpublished"
        result = await client.call_tool("admin_apply", publication(connector, "published"), raise_on_error=False)
        assert result.is_error
        assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "connector_publication_blocked"
        accept.assert_not_awaited()
        for secret in ("invalid-secret", "test-key", "private-instance", "private.example.test"):
            assert secret not in repr((before, result))
        assert await inspect(client, connector) == before


@pytest.mark.asyncio
async def test_changed_configuration_blocks_publication_but_not_withdrawal(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    database: Database

    async def provision(db: Database) -> None:
        nonlocal database
        database = db
        await configure_native(settings, db)

    async with (
        application(settings, telemetry, provision=provision, registrations=[TestConnectorPlugin.registration()]) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        publish = publication(NATIVE, "published")
        assert (await inspect(client, NATIVE))["can_publish"]
        await configure_native(settings, database, key="revoked")
        failed = await client.call_tool("admin_apply", publish, raise_on_error=False)
        assert failed.is_error
        assert failed.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "inspect_before_retry"
        assert (await inspect(client, NATIVE))["publication_state"] == "unpublished"
        await configure_native(settings, database)
        await client.call_tool("admin_apply", publish)
        await configure_native(settings, database, key="revoked")
        before = await inspect(client, NATIVE)
        assert before["publication_state"] == "published" and not before["can_publish"]
        await client.call_tool("admin_apply", publication(NATIVE, "unpublished"))
        assert await inspect(client, NATIVE) == {**before, "publication_state": "unpublished"}


@pytest.mark.asyncio
@pytest.mark.parametrize("validated", [True, False])
async def test_personal_publication_depends_on_oauth_validation_not_shared_discovery(
    telemetry: McpTelemetryDependencies, validated: bool,
) -> None:
    settings = application_settings()
    connector = {"connector_kind": "downstream_mcp", "connector_id": "personal"}

    async def provision(database: Database) -> None:
        stores = await create_downstream_mcp_stores_for_test("test-administrator-configuration-secret", database)
        await stores.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id="personal", display_name="Personal", endpoint_url="https://personal.test/mcp",
            authorization_mode="personal",
        )))
        if validated:
            callback = settings.endpoints.api_base_url.rstrip("/") + "/api/oauth/downstream-mcp/callback"
            await install_setup_validation(stores, "personal", callback)

    accept = AsyncMock(return_value={"value": True})
    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=accept) as client,
    ):
        before = await inspect(client, connector)
        assert before["can_publish"] is validated
        assert before["diagnostic"] == ("ready" if validated else "oauth_setup_required")
        result = await client.call_tool("admin_apply", publication(connector, "published"), raise_on_error=False)
        assert result.is_error is not validated
        accept.assert_not_awaited()
        assert (await inspect(client, connector))["publication_state"] == ("published" if validated else "unpublished")


@pytest.mark.asyncio
@pytest.mark.parametrize("administrator", [True, False])
async def test_wrong_kind_or_unauthorized_caller_cannot_inspect_or_publish(
    telemetry: McpTelemetryDependencies, administrator: bool,
) -> None:
    settings = application_settings(administrator=administrator)
    connector = {**DOWNSTREAM, "connector_kind": "native"} if administrator else DOWNSTREAM
    accept = AsyncMock(return_value={"value": True})
    async with (
        application(settings, telemetry, provision=configure_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=accept) as client,
    ):
        for tool, arguments in (
            ("admin_inspect", {"request": {"operation": "read_connector_configuration", "connector": connector}}),
            ("admin_apply", publication(connector, "published")),
        ):
            result = await client.call_tool(tool, arguments, raise_on_error=False)
            assert result.is_error and "private.example.test" not in repr(result)
        accept.assert_not_awaited()
        if administrator:
            assert (await inspect(client, DOWNSTREAM))["publication_state"] == "unpublished"
