import json
from time import time
from typing import Any

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ElicitRequest, ElicitResult, InputRequiredResult

from tests.support.tool_exposure import seed_provider_exposure
from umbod.config import AppConfig
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.persistence import Database
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_deletion_reviews import browser_settings as browser_settings
from .test_provider_group_mappings import (
    CONFLICT, OTHER, PAIR, READ, UPDATE, apply, client_with_groups, register, snapshot, update,
)
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)


KEY = "admin_reset_provider_group_mappings_approval"
APPROVE = ElicitResult(action="accept", content={"value": True})


async def _start(client: Client[Any], request: dict[str, Any]) -> InputRequiredResult:
    pending = await client.session.call_tool("admin_apply", {"request": request}, allow_input_required=True)
    assert isinstance(pending, InputRequiredResult)
    assert pending.request_state and pending.request_state.startswith("v1.")
    return pending


async def _resume(
    client: Client[Any], request: dict[str, Any], state: str, decision: ElicitResult,
) -> CallToolResult:
    result = await client.session.call_tool(
        "admin_apply", {"request": request}, request_state=state, input_responses={KEY: decision},
    )
    assert isinstance(result, CallToolResult)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("pairs", [[], [PAIR, OTHER]])
async def test_reset_requires_approval_of_exact_stored_pairs_even_when_empty(
    telemetry: McpTelemetryDependencies, pairs: list[dict[str, str]],
) -> None:
    async with client_with_groups(telemetry) as client:
        default = await snapshot(client)
        assert default == await apply(client, update(default["revision"], "reset"))
        saved = await apply(client, update(default["revision"], "set", mappings=pairs))
        request = update(saved["revision"], "reset")
        pending = await _start(client, request)
        assert await snapshot(client) == saved
        prompt = pending.input_requests[KEY]
        assert isinstance(prompt, ElicitRequest)
        message = prompt.params.message
        assert saved["revision"] in message and saved["source"] in message
        assert f"({len(pairs)})" in message
        assert json.dumps(pairs) in message
        for consequence in ("permanent", "empty", "access", "groups", "grants", "administrator membership"):
            assert consequence in message.lower()
        approved = await _resume(client, request, pending.request_state, APPROVE)
        assert approved.structured_content == {"result": {"operation": UPDATE, "result": default}}
        assert await snapshot(client) == default
        restored = await apply(client, update(default["revision"], "set", mappings=pairs))
        assert restored == saved
        replay = await _resume(client, request, pending.request_state, APPROVE)
        assert replay.structured_content == approved.structured_content
        assert await snapshot(client) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", [
    ElicitResult(action="decline"), ElicitResult(action="cancel"),
    ElicitResult(action="accept", content={"value": False}),
])
async def test_declined_reset_cannot_be_approved_by_replaying_the_continuation(
    telemetry: McpTelemetryDependencies, decision: ElicitResult,
) -> None:
    async with client_with_groups(telemetry) as client:
        default = await snapshot(client)
        saved = await apply(client, update(default["revision"], "set", mappings=[PAIR]))
        request = update(saved["revision"], "reset")
        pending = await _start(client, request)
        for response in (decision, APPROVE):
            denied = await _resume(client, request, pending.request_state, response)
            assert denied.is_error
            assert denied.meta["computerlove.tech/umbod"]["guidance"]["operation_state"] == "not_started"
            assert await snapshot(client) == saved


@pytest.mark.asyncio
async def test_reset_does_not_hold_a_lock_or_delete_a_concurrent_edit(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with client_with_groups(telemetry) as client:
        default = await snapshot(client)
        saved = await apply(client, update(default["revision"], "set", mappings=[PAIR]))
        request = update(saved["revision"], "reset")
        pending = await _start(client, request)
        edited = await apply(client, update(saved["revision"], "edit", add=[OTHER]))
        stale = await _resume(client, request, pending.request_state, APPROVE)
        assert stale.is_error
        assert stale.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == CONFLICT
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await _resume(client, update(edited["revision"], "reset"), pending.request_state, APPROVE)
        assert await snapshot(client) == edited


@pytest.mark.asyncio
async def test_browser_reset_reuses_the_review_and_inspection_returns_the_exact_override(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
) -> None:
    async with (
        application(browser_settings, telemetry, provision=register) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token)) as client,
    ):
        default = await snapshot(client)
        saved = await apply(client, update(default["revision"], "set", mappings=[PAIR]))
        request = update(saved["revision"], "reset")
        handoff = await apply(client, request)
        assert handoff["mechanism"] == "browser_review"
        identifier = handoff["interaction_id"]
        assert handoff["review_url"].endswith(f"/api/admin/action-reviews/{identifier}/review")
        assert await apply(client, request) == handoff
        result = await client.call_tool("admin_inspect", {"request": {
            "operation": "read_interaction", "interaction_id": identifier,
        }})
        review = result.structured_content["result"]["result"]
        assert review["operation"] == "reset_provider_group_mappings"
        assert review["status"] == "pending" and review["target"] == saved
        assert await snapshot(client) == saved


@pytest.mark.asyncio
async def test_response_without_state_cannot_return_default_or_apply_a_change(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with client_with_groups(telemetry) as client:
        default = await snapshot(client)
        for request in (update(default["revision"], "reset"), update(default["revision"], "set", mappings=[PAIR])):
            result = await client.session.call_tool("admin_apply", {"request": request}, input_responses={KEY: APPROVE})
            assert isinstance(result, CallToolResult) and result.is_error
        assert await snapshot(client) == default


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["expired", "caller", "membership"])
async def test_reset_continuation_rechecks_freshness_identity_and_authorization(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    now = time()
    monkeypatch.setattr("umbod.mcp.administrator.composition.time", lambda: now)
    async with client_with_groups(telemetry) as client:
        default = await snapshot(client)
        saved = await apply(client, update(default["revision"], "set", mappings=[PAIR]))
        request = update(saved["revision"], "reset")
        pending = await _start(client, request)
        if change == "expired":
            now += 300
        elif change == "caller":
            other = CallerContext(
                authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
                subject=SubjectIdentity(issuer=DeclaredIssuer(value="issuer"), subject="another-administrator"),
            )
            monkeypatch.setattr("umbod.mcp.administrator.confirmation.get_caller_context", lambda server: other)
        else:
            monkeypatch.setattr("umbod.mcp.administrator.confirmation.current_administrator_principal",
                                lambda claim: AdministratorPrincipal(memberships=()))
        denied = await _resume(client, request, pending.request_state, APPROVE)
        assert denied.is_error
        assert await snapshot(client) == saved


async def _defer(database: Database) -> None:
    await register(database)
    await seed_provider_exposure(database, {
        "internal:administrator": ProviderExposure(groups={"administrators": Exposure(mode="deferred")}),
    })


@pytest.mark.asyncio
async def test_deferred_gateway_exposes_and_executes_only_reversible_mapping_changes(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry, provision=_defer) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        search = await client.call_tool("search_tools", {"query": "admin_apply", "limit": 50})
        descriptor = next(match for match in search.structured_content["matches"] if match["tool_name"] == "admin_apply")
        assert "admin_reset_provider_group_mappings" not in repr(descriptor)
        assert "supply reset" not in descriptor["description"]
        validator = Draft202012Validator(descriptor["input_schema"])
        inspect = {"tool_name": "admin_inspect", "arguments": {"request": {"operation": READ}}}
        current = (await client.call_tool("execute_tool", inspect)).structured_content["result"]["result"]
        for operation, fields in (("set", {"mappings": []}), ("edit", {"add": [PAIR]})):
            reset = {"request": update(current["revision"], "reset")}
            assert not validator.is_valid(reset)
            denied = await client.call_tool(
                "execute_tool", {"tool_name": "admin_apply", "arguments": reset}, raise_on_error=False,
            )
            assert denied.is_error
            change = {"request": update(current["revision"], operation, **fields)}
            validator.validate(change)
            result = await client.call_tool("execute_tool", {"tool_name": "admin_apply", "arguments": change})
            current = result.structured_content["result"]["result"]
        assert current["mappings"] == [PAIR]
