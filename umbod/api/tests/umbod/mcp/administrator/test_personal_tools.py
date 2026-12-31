from datetime import UTC, datetime, timedelta

import pytest
from fastmcp import Client

from tests.support.personal_runtime_cases import create_runtime_case_with_cipher, install_authorization
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import ExpiringPersonalToken, authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools import SavePersonalToolObservation
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.persistence import Database

from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)


@pytest.mark.asyncio
async def test_admin_can_inspect_and_switch_personal_tool_activation_without_granting_access(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings().model_copy(update={
        "personal_connections": PersonalConnectionsConfig(enabled=True, identity_namespace="trusted"),
    })

    async def provision(database: Database) -> None:
        await register_group_instance(database, "team")
        cipher = ConnectorCiphers.from_settings(settings.connector_security).downstream_mcp
        case = await create_runtime_case_with_cipher(database, cipher)
        now = datetime.now(UTC)
        grant = case.grant.model_copy(update={"issued_at": now, "lifetime": ExpiringPersonalToken(expires_at=now + timedelta(hours=1))})
        await install_authorization(case, authorize_personal_grant(grant))
        query = case.query.model_copy(update={"now": now})
        admission = await case.bundle.personal_tool_access.admit_discovery(query)
        tool = DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="personal", downstream_name="lookup"),
            title="Private label", description="Private description", input_schema={"type": "object"},
        )
        await case.bundle.personal_tool_access.save_observation(SavePersonalToolObservation(
            query=query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision,
            tools=(tool,), expires_at=admission.binding.inventory_expires_at,
        ), lambda: now)
        await case.bundle.personal_connections.disconnect(query.key)

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        inspect = {"request": {"operation": "read_personal_tools", "connector_id": "personal"}}
        review = await client.call_tool("admin_inspect", inspect)
        assert "owner-token" not in repr(review) and "Private" not in repr(review)
        policy = review.structured_content["result"]["result"]
        candidate, = policy["candidates"]
        assert candidate["available"] and candidate["activation_status"] == "disabled"
        change = {"capability_key": "lookup", "fingerprint": candidate["fingerprint"], "activation_status": "enabled"}
        patch = {"request": {"operation": "update_personal_tools", "connector_id": "personal",
                             "expected_revision": policy["revision"], "operations": [change]}}
        enabled = await client.call_tool("admin_apply", patch)
        assert enabled.structured_content["result"]["result"]["candidates"][0]["activation_status"] == "enabled"
        connector = {"connector_kind": "downstream_mcp", "connector_id": "personal"}
        exposure = {"mode": "direct", "groups": {"team": {"mode": "deferred"}}}
        read = {"request": {"operation": "read_group_grants", "group_id": "team", "resource_kind": "connector_capability"}}
        group = await client.call_tool("admin_inspect", read)
        operation = {
            "operation": "patch_group_grant", "group_id": "team",
            "instance_id": group.structured_content["result"]["result"]["instance_id"],
        }
        exposed = await client.call_tool("admin_apply", {"request": {
            "operation": "update_connector_configuration", "connector": connector,
            "desired_state": {"operations": [{
                **operation, "patch": {"operation": "patch_connectors", "exposures": [
                    {"connector_id": "personal", "expected_revision": 0, "mode": "deferred"},
                ]},
            }]},
        }})
        configuration = await client.call_tool("admin_inspect", {"request": {
            "operation": "read_connector_configuration", "connector": connector,
        }})
        setup = configuration.structured_content["result"]["result"]["setup"]
        assert setup["authorization_mode"] == "personal" and setup["credential_actions"] == []
        assert configuration.structured_content["result"]["result"] == {
            **exposed.structured_content["result"]["result"], "setup": setup,
            "publication_state": "published", "can_publish": False, "diagnostic": "oauth_setup_required",
        }
        assert configuration.structured_content["result"]["result"]["exposure"] == {
            "revision": 1, "policy": exposure,
        }
        personal = await client.call_tool("admin_inspect", inspect)
        assert personal.structured_content["result"]["result"] == enabled.structured_content["result"]["result"]
        generic = await client.call_tool("admin_apply", {"request": {
            "operation": "update_connector_configuration",
            "connector": {"connector_kind": "downstream_mcp", "connector_id": "personal"},
            "desired_state": {"operations": [{
                "operation": "set_capability_activation", "capability_kind": "tool",
                "capability_key": "lookup", "activation_status": "disabled",
            }]},
        }}, raise_on_error=False)
        assert generic.is_error and "update_personal_tools" in repr(generic.content)
        stale = await client.call_tool("admin_apply", patch, raise_on_error=False)
        assert stale.is_error and "read_personal_tools" in repr(stale.content)
        grants = await client.call_tool("admin_inspect", read)
        assert grants.structured_content["result"]["result"]["grants"] == []
        patch["request"]["expected_revision"] = enabled.structured_content["result"]["result"]["revision"]
        targets = await client.call_tool("admin_discover", {"request": {"operation": "list_permission_targets"}})
        assert any(
            target["connector_id"] == "personal" and target["capability_key"] == "lookup"
            for target in targets.structured_content["result"]["result"]["capabilities"]
        )
        capability = {"connector_id": "personal", "capability_kind": "tool", "capability_key": "lookup"}
        await client.call_tool("admin_apply", {"request": {
            **operation, "patch": {"operation": "patch_connectors", "capabilities": [
                {**capability, "permission_status": "enabled"},
            ]},
        }})
        change["activation_status"] = "disabled"
        await client.call_tool("admin_apply", patch)
        updated = await client.call_tool("admin_inspect", inspect)
        assert updated.structured_content["result"]["result"]["candidates"][0]["activation_status"] == "disabled"
        retained = await client.call_tool("admin_inspect", read)
        assert retained.structured_content["result"]["result"]["grants"] == [
            {"resource": {"kind": "connector_capability", **capability}, "action": "use"},
        ]
