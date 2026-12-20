from typing import Any
from uuid import uuid4

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition,
)
from umbod.core.persistence import Database
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import application, application_settings, telemetry as telemetry, transport
from .test_group_operations import CREATE, GROUP_ID, provision_operations_tools
from .test_publication import DOWNSTREAM, register_downstream


pytestmark = pytest.mark.asyncio
DELETE = {"operation": "delete_connector", "connector": DOWNSTREAM}


async def _present(client: Client[Any], connector: dict[str, str]) -> bool:
    result = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
    return any(item["connector"] == connector for item in result.structured_content["result"]["result"])


@pytest.mark.parametrize("decision", ["accept", "decline", "cancel", "false", "replace"])
async def test_connector_deletion_binds_human_approval_to_saved_target(
    telemetry: McpTelemetryDependencies, decision: str,
) -> None:
    settings = application_settings()
    prompts: list[str] = []
    databases: list[Database] = []

    async def provision(database: Database) -> None:
        databases.append(database)
        await register_downstream(database)

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as observer,
    ):
        async def elicit(message: str, *args: object) -> dict[str, bool] | ElicitResult[dict[str, bool]]:
            prompts.append(message)
            assert await _present(observer, DOWNSTREAM)
            if decision == "replace":
                await register_downstream(databases[0])
            if decision in {"cancel", "decline"}:
                return ElicitResult(action=decision)
            return {"value": decision != "false"}

        async with Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=elicit) as client:
            response = await client.call_tool("admin_apply", {"request": DELETE}, raise_on_error=False)
            assert len(prompts) == 1
            assert '"Reports"' in prompts[0] and '"reports"' in prompts[0]
            assert "credentials" in prompts[0] and "private.example.test" not in prompts[0]
            assert await _present(observer, DOWNSTREAM) == (decision != "accept")
            if decision == "accept":
                assert response.structured_content == {"result": {
                    "operation": "delete_connector", "result": {"connector": DOWNSTREAM, "deleted": True},
                }}
                missing = await client.call_tool("admin_apply", {"request": DELETE}, raise_on_error=False)
                assert missing.is_error and len(prompts) == 1
            else:
                assert response.is_error
                guidance = response.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["operation_state"] == "not_started"
                assert guidance["error"]["code"] == "connector_deletion_approval_denied"


async def test_personal_connector_prompt_explains_all_users_impact_without_user_data(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()

    async def provision(database: Database) -> None:
        await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(
            SaveConnectorDefinition(definition=OAuthConnectorDefinition(
                connector_id="reports", display_name="Reports", authorization_mode="personal",
                endpoint_url="https://private.example.test/mcp",
            )),
        )

    prompts: list[str] = []

    async def elicit(message: str, *args: object) -> dict[str, bool]:
        prompts.append(message)
        return {"value": False}

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=elicit) as client,
    ):
        rejected = await client.call_tool("admin_apply", {"request": DELETE}, raise_on_error=False)
        assert rejected.is_error and await _present(client, DOWNSTREAM)
        assert len(prompts) == 1 and "all users" in prompts[0] and "private.example.test" not in prompts[0]


@pytest.mark.parametrize("when", ["before", "during"])
@pytest.mark.parametrize("grant_kind", ["connector", "tool"])
async def test_grants_block_deletion_even_if_added_during_approval(
    telemetry: McpTelemetryDependencies, when: str, grant_kind: str,
) -> None:
    settings = application_settings()
    connector = {"connector_kind": "downstream_mcp", "connector_id": "operations"}
    prompts: list[str] = []
    async with (
        application(settings, telemetry, provision=provision_operations_tools) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as observer,
    ):
        await observer.call_tool("admin_apply", {"request": CREATE})

        async def grant() -> None:
            patch = {"connectors": [{"connector_id": "operations", "permission_status": "enabled"}]} if grant_kind == "connector" else {
                "capabilities": [{
                    "capability": {"connector_id": "operations", "capability_kind": "tool", "capability_key": "read_logs"},
                    "permission_status": "enabled",
                }],
            }
            await observer.call_tool("admin_apply", {"request": {
                "operation": "update_group_permissions", "group_id": GROUP_ID, **patch,
            }})

        async def elicit(message: str, *args: object) -> dict[str, bool]:
            prompts.append(message)
            await grant()
            return {"value": True}

        if when == "before":
            await grant()
        async with Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=elicit) as client:
            result = await client.call_tool("admin_apply", {"request": {**DELETE, "connector": connector}}, raise_on_error=False)
            assert result.is_error
            assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "connector_has_grants"
            assert len(prompts) == int(when == "during")
            assert await _present(observer, connector)


@pytest.mark.parametrize("administrator", [True, False])
async def test_deletion_rejects_unauthorized_or_forged_requests_without_prompting(
    telemetry: McpTelemetryDependencies, administrator: bool,
) -> None:
    settings = application_settings(administrator=administrator)

    async def unexpected(*args: object) -> dict[str, bool]:
        pytest.fail("No approval request expected")

    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=unexpected) as client,
    ):
        binding = {
            "operation": "update_connector_configuration",
            "connector": {"connector_kind": "portable", "connector_id": f"portable:{uuid4()}"},
            "delete_portable_target_binding": {
                "expected_active_revision_id": str(uuid4()), "expected_binding_version": str(uuid4()),
                "target": {"kind": "http", "target_id": "api"},
            },
        }
        requests = [
            {**binding, "approved": True},
            {**binding, "delete_portable_target_binding": {
                **binding["delete_portable_target_binding"], "target": {"kind": "http", "target_id": "api", "bearer_token": "invalid"},
            }},
            {**binding, "desired_state": {}},
            {**DELETE, "approved": True},
            {**DELETE, "connector": {**DOWNSTREAM, "connector_kind": "native"}},
            {**DELETE, "connector": {**DOWNSTREAM, "endpoint_url": "https://invalid.example"}},
        ] if administrator else [DELETE, binding]
        for request in requests:
            assert (await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)).is_error
        if administrator:
            assert await _present(client, DOWNSTREAM)
