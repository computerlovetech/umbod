from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastmcp import Client, Context
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.types import CallToolResult, ElicitRequest, ElicitResult as WireElicitResult, InputRequiredResult

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition,
)
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.hosting.servers.administrator import build_administrator_mcp
from umbod.mcp.runtime_options import ConnectorRuntimeOptions, resolve_connector_runtime
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import application, application_settings, telemetry as telemetry, transport
from .test_group_operations import CREATE, GROUP_ID, provision_operations_tools
from .test_publication import DOWNSTREAM, register_downstream


pytestmark = pytest.mark.asyncio
DELETE = {"operation": "delete_connector", "connector": DOWNSTREAM}
KEY = "admin_delete_connector_approval"
APPROVE = WireElicitResult(action="accept", content={"value": True})


async def _unexpected_prompt(*args: object) -> dict[str, bool]:
    pytest.fail("No approval request expected")


async def _present(client: Client[Any], connector: dict[str, str]) -> bool:
    result = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
    return any(item["connector"] == connector for item in result.structured_content["result"]["result"])


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_client_without_elicitation_cannot_start_connector_deletion(
    telemetry: McpTelemetryDependencies, mode: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = application_settings()
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: None)
    elicit = AsyncMock(side_effect=AssertionError("Unexpected backchannel request"))
    monkeypatch.setattr(Context, "elicit", elicit)
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), mode=mode) as client,
    ):
        result = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        elicit.assert_not_awaited()
        assert isinstance(result, CallToolResult) and result.is_error
        guidance = result.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["error"]["code"] == "connector_deletion_approval_unavailable"
        assert guidance["operation_state"] == "not_started"
        assert await _present(client, DOWNSTREAM)


@pytest.mark.parametrize("decision", ["approve", "invalid", "changed_caller", "machine"])
async def test_legacy_backchannel_never_offers_a_browser_after_dispatch(
    telemetry: McpTelemetryDependencies, decision: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: descriptor.marker)
    settings = application_settings()
    persistence = await prepared_inmemory_runtime()
    prompts: list[str] = []

    async def respond(message: str, *args: object) -> dict[str, bool | str]:
        prompts.append(message)
        if decision == "machine":
            token.claims["grant_type"] = "client_credentials"
        if decision == "changed_caller":
            other = CallerContext(
                authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
                subject=SubjectIdentity(issuer=DeclaredIssuer(value="issuer"), subject="another-administrator"),
            )
            monkeypatch.setattr("umbod.mcp.administrator.confirmation.get_caller_context", lambda server: other)
        return {"value": "not a boolean" if decision == "invalid" else True}

    try:
        runtime = await resolve_connector_runtime(settings, ConnectorRuntimeOptions(connector_registrations=[]), persistence)
        server = await build_administrator_mcp(settings, runtime, persistence, telemetry=telemetry)
        await register_downstream(persistence.database)
        token = await server.auth.verify_token(settings.mcp.test_bearer_token)
        with auth_context_var.set(AuthenticatedUser(token)):
            async with Client(server, mode="legacy", elicitation_handler=respond) as client:
                result = await client.call_tool("admin_apply", {"request": DELETE}, raise_on_error=False)
                assert len(prompts) == 1 and '"Reports"' in prompts[0]
                assert "review_url" not in repr(result)
                if decision == "approve":
                    assert result.structured_content["result"]["result"] == {"connector": DOWNSTREAM, "deleted": True}
                    assert not await _present(client, DOWNSTREAM)
                else:
                    assert result.is_error and await _present(client, DOWNSTREAM)
    finally:
        await persistence.shutdown()


@pytest.mark.parametrize("first_response", [
    pytest.param({KEY: WireElicitResult(action="decline")}, id="decline"),
    pytest.param({KEY: WireElicitResult(action="cancel")}, id="cancel"),
    pytest.param({KEY: WireElicitResult(action="accept", content={"value": False})}, id="false"),
    pytest.param({KEY: WireElicitResult(action="accept", content={"value": "true"})}, id="non-boolean"),
    pytest.param({"other": APPROVE}, id="wrong-key"),
    pytest.param({}, id="empty"),
    pytest.param(None, id="state-only"),
])
async def test_modern_deletion_denial_consumes_the_request_without_reselecting(
    telemetry: McpTelemetryDependencies, first_response: dict[str, WireElicitResult] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: descriptor.marker)
    settings = application_settings()

    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
        Client(transport(app, settings.mcp.test_bearer_token)) as without_handler,
    ):
        pending = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult) and pending.request_state
        assert isinstance(pending.input_requests[KEY], ElicitRequest)
        assert await _present(client, DOWNSTREAM)
        for sender, answers in ((without_handler, first_response), (client, {KEY: APPROVE})):
            result = await sender.session.call_tool(
                "admin_apply", {"request": DELETE}, allow_input_required=True,
                request_state=pending.request_state, input_responses=answers,
            )
            assert isinstance(result, CallToolResult) and result.is_error
            guidance = result.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["error"]["code"] == "connector_deletion_approval_denied"
            assert guidance["operation_state"] == "not_started"
            assert await _present(client, DOWNSTREAM)


async def test_deletion_response_without_state_cannot_start_a_fresh_prompt(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()

    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
    ):
        result = await client.session.call_tool(
            "admin_apply", {"request": DELETE}, allow_input_required=True, input_responses={KEY: APPROVE},
        )
        assert isinstance(result, CallToolResult) and result.is_error
        assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "connector_deletion_approval_denied"
        assert await _present(client, DOWNSTREAM)


@pytest.mark.parametrize("decision", ["accept", "replace"])
async def test_connector_deletion_binds_human_approval_to_saved_target(
    telemetry: McpTelemetryDependencies, decision: str,
    shared_persistence: PersistenceRuntime,
) -> None:
    settings = application_settings()
    prompts: list[str] = []
    async with (
        application(settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as observer,
    ):
        async def elicit(message: str, *args: object) -> dict[str, bool]:
            prompts.append(message)
            assert await _present(observer, DOWNSTREAM)
            if decision == "replace":
                await register_downstream(shared_persistence.database)
            return {"value": True}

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
            code = result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"]
            if when == "before":
                assert code == "connector_has_grants"
            else:
                assert code == "connector_deletion_approval_denied"
                assert "stale" in repr(result.content)
            assert len(prompts) == int(when == "during")
            assert await _present(observer, connector)


@pytest.mark.parametrize("administrator", [True, False])
async def test_deletion_rejects_unauthorized_or_forged_requests_without_prompting(
    telemetry: McpTelemetryDependencies, administrator: bool,
) -> None:
    settings = application_settings(administrator=administrator)

    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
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
            {**binding, "proposal": {}},
            {**DELETE, "approved": True},
            {**DELETE, "connector": {**DOWNSTREAM, "connector_kind": "native"}},
            {**DELETE, "connector": {**DOWNSTREAM, "endpoint_url": "https://invalid.example"}},
        ] if administrator else [
            DELETE, binding,
            {"operation": "delete_namespace", "namespace_id": str(uuid4()), "expected_revision": 1, "expected_root_revision": 1},
        ]
        for request in requests:
            assert (await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)).is_error
        if administrator:
            assert await _present(client, DOWNSTREAM)
