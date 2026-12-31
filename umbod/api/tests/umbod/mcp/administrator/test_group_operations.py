from datetime import UTC, datetime
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from mcp.types import Tool, ToolAnnotations

from umbod.core.activation import (
    ActivationStatus,
    CapabilityRef,
    create_capability_activation_store,
)
from umbod.core.connectors.downstream_mcp.adapters.tool_mapping import (
    bind_tool,
    map_sdk_tool,
)
from umbod.core.connectors.downstream_mcp.models import (
    NoAuthConnectorDefinition,
    ToolCatalogSnapshot,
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
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_grants import verified_identity as verified_identity
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)


GROUP_ID = " ops "
CREATE = {
    "operation": "create_group",
    "group_id": GROUP_ID,
    "label": "Operations",
    "description": "Read-only tools",
}
UPDATE = {
    "operation": "update_group",
    "group_id": GROUP_ID,
    "expected_revision": 1,
    "label": "Updated",
    "description": "",
}
DELETE = {"operation": "delete_group", "group_id": GROUP_ID, "expected_revision": 1}


async def _assign_namespace(client: Client[Any]) -> None:
    result = await client.call_tool("admin_inspect", {"request": {"operation": "read_group_grants", "group_id": GROUP_ID}})
    instance_id = result.structured_content["result"]["result"]["instance_id"]
    await client.call_tool("admin_apply", {"request": {
        "operation": "create_namespace",
        "namespace": {"name": "Ops", "access_changes": [
            {"group_id": GROUP_ID, "instance_id": instance_id, "access": "read"},
        ]},
    }})


async def provision_operations_tools(database: Database) -> None:
    connector_id = "operations"
    catalog = (
        Tool(
            name="read_logs",
            description="Query application logs.",
            inputSchema={"type": "object"},
            annotations=ToolAnnotations(readOnlyHint=True),
        ),
        Tool(
            name="restart",
            description="Restart the application.",
            inputSchema={"type": "object"},
            annotations=ToolAnnotations(readOnlyHint=False),
        ),
        Tool(
            name="inspect",
            inputSchema={"type": "object"},
        ),
    )
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(
        SaveConnectorDefinition(
            definition=NoAuthConnectorDefinition(
                connector_id=connector_id,
                display_name="Operations",
                endpoint_url="https://ops.example.test/mcp",
            ),
        )
    )
    await ToolCatalogStoreService(database, TOOL_CATALOG_TABLE).replace(
        ReplaceToolCatalog(
            snapshot=ToolCatalogSnapshot(
                connector_id=connector_id,
                discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
                tools=tuple(
                    bind_tool(connector_id, map_sdk_tool(tool)) for tool in catalog
                ),
            )
        )
    )
    await (await create_connector_publishing_store(database)).publish_connector(
        connector_id
    )
    activations = await create_capability_activation_store(database)
    for tool in catalog:
        await activations.set_status(
            CapabilityRef(
                connector_kind="downstream_mcp",
                connector_id=connector_id,
                capability_kind="tool",
                capability_key=tool.name,
            ),
            ActivationStatus.ENABLED,
        )


async def groups(client: Client[Any]) -> list[dict[str, Any]]:
    response = await client.call_tool(
        "admin_discover", {"request": {"operation": "list_groups"}}
    )
    assert response.structured_content is not None
    return response.structured_content["result"]["result"]


@pytest.mark.asyncio
async def test_create_group_registers_exact_id_without_grants(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        exact = " ops / B+C "
        read = {"request": {"operation": "read_group_grants", "group_id": exact}}
        missing = await client.call_tool("admin_inspect", read, raise_on_error=False)
        assert missing.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_not_found"
        created = await client.call_tool("admin_apply", {"request": {**CREATE, "group_id": exact}})
        grants = await client.call_tool("admin_inspect", read)
        identity = grants.structured_content["result"]["result"]["instance_id"]
        metadata = {"group_id": exact, "label": "Operations", "description": "Read-only tools", "revision": 1}
        assert await groups(client) == [metadata]
    assert created.structured_content == {"result": {"operation": "create_group", "result": metadata}}
    assert grants.structured_content == {
        "result": {
            "operation": "read_group_grants",
            "result": {"group_id": exact, "instance_id": identity, "resource_kind": "all", "grants": []},
        }
    }


@pytest.mark.asyncio
async def test_operations_group_receives_only_selected_read_tool_grants(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry, provision=provision_operations_tools) as app,
        Client(
            transport(app, settings.mcp.test_bearer_token),
        ) as client,
    ):
        targets = await client.call_tool(
            "admin_discover", {"request": {"operation": "list_permission_targets"}}
        )
        assert targets.structured_content is not None
        capabilities = targets.structured_content["result"]["result"]["capabilities"]
        assert {
            target["capability_key"]: target["read_only_hint"]
            for target in capabilities
        } == {
            "read_logs": True,
            "restart": False,
            "inspect": "unknown",
        }
        assert {target["capability_key"]: target["description"] for target in capabilities} == {
            "read_logs": "Query application logs.",
            "restart": "Restart the application.",
            "inspect": "",
        }
        await client.call_tool("admin_apply", {"request": CREATE})
        read = {"request": {"operation": "read_group_grants", "group_id": GROUP_ID}}
        registration = await client.call_tool("admin_inspect", read)
        identity = registration.structured_content["result"]["result"]["instance_id"]
        await client.call_tool("admin_apply", {"request": UPDATE})
        await client.call_tool("admin_apply", {"request": {
            "operation": "patch_group_grant", "group_id": GROUP_ID, "instance_id": identity,
            "patch": {"operation": "patch_connectors", "capabilities": [
                {
                    "connector_id": target["connector_id"], "capability_kind": "tool",
                    "capability_key": target["capability_key"], "permission_status": "enabled",
                }
                for target in capabilities if target["read_only_hint"] is True
            ]},
        }})
        grants = await client.call_tool("admin_inspect", read)
    assert grants.structured_content["result"]["result"] == {
        "group_id": GROUP_ID, "instance_id": identity, "resource_kind": "all",
        "grants": [{"action": "use", "resource": {
            "kind": "connector_capability", "connector_id": "operations",
            "capability_kind": "tool", "capability_key": "read_logs",
        }}],
    }


@pytest.mark.asyncio
async def test_duplicate_group_creation_does_not_change_metadata(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        await client.call_tool("admin_apply", {"request": CREATE})
        duplicate = await client.call_tool(
            "admin_apply",
            {"request": {**CREATE, "label": "Other"}},
            raise_on_error=False,
        )
        assert await groups(client) == [
            {
                "group_id": GROUP_ID,
                "label": "Operations",
                "description": "Read-only tools",
                "revision": 1,
            }
        ]
    assert duplicate.is_error
    assert (
        duplicate.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"]
        == "group_already_exists"
    )


@pytest.mark.asyncio
async def test_update_group_uses_revision_and_preserves_exact_id(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        await client.call_tool("admin_apply", {"request": CREATE})
        updated = await client.call_tool("admin_apply", {"request": UPDATE})
        stale = await client.call_tool(
            "admin_apply", {"request": UPDATE}, raise_on_error=False
        )
        assert await groups(client) == [
            {"group_id": GROUP_ID, "label": "Updated", "description": "", "revision": 2}
        ]
    assert updated.structured_content == {
        "result": {
            "operation": "update_group",
            "result": {
                "group_id": GROUP_ID,
                "label": "Updated",
                "description": "",
                "revision": 2,
            },
        }
    }
    assert stale.is_error
    assert (
        stale.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"]
        == "group_revision_conflict"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision", ["accept", "decline", "cancel", "false", "no-handler"]
)
async def test_delete_group_requires_explicit_human_confirmation(
    telemetry: McpTelemetryDependencies,
    decision: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: None)
    settings = application_settings()
    prompts: list[str] = []
    async with application(settings, telemetry) as app:
        async with Client(transport(app, settings.mcp.test_bearer_token)) as observer:
            await observer.call_tool("admin_apply", {"request": CREATE})
            await observer.call_tool("admin_apply", {"request": UPDATE})

            async def elicit(
                message: str, *args: object
            ) -> dict[str, bool] | ElicitResult[dict[str, bool]]:
                prompts.append(message)
                assert [group["group_id"] for group in await groups(observer)] == [
                    GROUP_ID
                ]
                if decision in {"accept", "false"}:
                    return {"value": decision == "accept"}
                return ElicitResult(action=decision)

            async with Client(
                transport(app, settings.mcp.test_bearer_token),
                elicitation_handler=None if decision == "no-handler" else elicit,
            ) as client:
                result = await client.call_tool(
                    "admin_apply", {"request": {**DELETE, "expected_revision": 2}}, raise_on_error=False
                )
                assert result.is_error == (decision != "accept")
                if decision == "accept":
                    assert result.structured_content == {
                        "result": {
                            "operation": "delete_group",
                            "result": {"group_id": GROUP_ID, "deleted": True},
                        }
                    }
                else:
                    guidance = result.meta["computerlove.tech/umbod"]["guidance"]
                    assert guidance["operation_state"] == "not_started"
                    if decision == "no-handler":
                        assert guidance["error"]["code"] == "group_deletion_approval_unavailable"
            assert [group["group_id"] for group in await groups(observer)] == (
                [] if decision == "accept" else [GROUP_ID]
            )
    assert len(prompts) == (0 if decision == "no-handler" else 1)
    if prompts:
        assert '"Updated"' in prompts[0]
        assert "revision 2" in prompts[0] and "Review ID:" in prompts[0]
        assert "exposure overrides" in prompts[0] and "identity provider" in prompts[0]
        assert '" ops "' in prompts[0]


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_group_in_use_is_rejected_without_prompting(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    settings = settings.model_copy(
        update={
            "oidc": settings.oidc.model_copy(
                update={"issuer_url": "https://issuer.example.test"}
            ),
        }
    )

    async def unexpected_prompt(*args: object) -> dict[str, bool]:
        pytest.fail("A group in use should not prompt for approval")

    async with (
        application(settings, telemetry) as app,
        Client(
            transport(app, settings.mcp.test_bearer_token),
            elicitation_handler=unexpected_prompt,
        ) as client,
    ):
        await client.call_tool("admin_apply", {"request": CREATE})
        await _assign_namespace(client)
        rejected = await client.call_tool(
            "admin_apply", {"request": DELETE}, raise_on_error=False
        )
        assert [group["group_id"] for group in await groups(client)] == [GROUP_ID]
    assert rejected.is_error
    assert (
        rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"]
        == "group_in_use"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "code", "revision"), [
    ("rename", "group_revision_conflict", 2),
    ("assign", "group_in_use", 1),
])
@pytest.mark.usefixtures("verified_identity")
async def test_group_changed_during_elicitation_cannot_be_deleted(
    telemetry: McpTelemetryDependencies, change: str, code: str, revision: int,
) -> None:
    settings = application_settings()
    settings.oidc.issuer_url = "https://issuer.example.test"
    async with application(settings, telemetry) as app:
        async with Client(transport(app, settings.mcp.test_bearer_token)) as observer:
            await observer.call_tool("admin_apply", {"request": CREATE})

            async def change_group(*args: object) -> dict[str, bool]:
                if change == "assign":
                    await _assign_namespace(observer)
                else:
                    await observer.call_tool("admin_apply", {"request": UPDATE})
                return {"value": True}

            async with Client(
                transport(app, settings.mcp.test_bearer_token),
                elicitation_handler=change_group,
            ) as client:
                result = await client.call_tool(
                    "admin_apply", {"request": DELETE}, raise_on_error=False
                )
            current, = await groups(observer)
            assert current["group_id"] == GROUP_ID and current["revision"] == revision
    assert result.is_error
    guidance = result.meta["computerlove.tech/umbod"]["guidance"]
    assert guidance["error"]["code"] == code
    assert guidance["operation_state"] == "not_started"
    assert guidance["recovery"]["retry"] == "never"
