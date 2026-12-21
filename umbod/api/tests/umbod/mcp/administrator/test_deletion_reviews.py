import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp import Client, Context
from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, InputRequiredResult

from tests.support.tool_exposure import seed_provider_exposure
from umbod.config import AppConfig
from umbod.core.administrator.deletion_reviews import ReviewActor, ReviewDecision, create_deletion_reviews
from umbod.core.invocation import ApprovalNonceConsumption, DatabaseApprovalNonceStore
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, PersistenceRuntime
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import application, application_settings, telemetry as telemetry, transport
from .test_connector_deletion import APPROVE, DELETE, KEY, _present, _unexpected_prompt
from .test_group_operations import CREATE, DELETE as DELETE_GROUP, GROUP_ID, groups
from .test_publication import DOWNSTREAM, configure_downstream, publication, register_downstream


pytestmark = pytest.mark.asyncio
ORIGIN = "https://workspace.example.test"
RECEIPT = {"connector": DOWNSTREAM, "deleted": True}


@pytest.fixture
def browser_settings(monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: descriptor.marker)
    settings = application_settings()
    return settings.model_copy(update={
        "endpoints": settings.endpoints.model_copy(update={"site_base_url": ORIGIN}),
    })


async def _challenge(client: Client[Any]) -> str:
    pending = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
    assert isinstance(pending, InputRequiredResult) and pending.request_state
    return pending.request_state


async def _resume(client: Client[Any], state: str) -> CallToolResult:
    result = await client.session.call_tool(
        "admin_apply", {"request": DELETE}, request_state=state,
        input_responses={KEY: APPROVE}, allow_input_required=True,
    )
    assert isinstance(result, CallToolResult)
    return result


async def test_browser_handoff_is_deduplicated_and_polling_only_reads_the_authoritative_outcome(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
    shared_persistence: PersistenceRuntime,
) -> None:
    token = browser_settings.mcp.test_bearer_token
    async with (
        application(browser_settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as app,
        Client(transport(app, token), mode="2026-07-28") as client,
        Client(transport(app, token), elicitation_handler=_unexpected_prompt) as other,
    ):
        result = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(result, CallToolResult) and not result.is_error
        schemas = {tool.name: tool.output_schema for tool in await client.list_tools()}
        Draft202012Validator(schemas["admin_apply"]).validate(result.structured_content)
        handoff = result.structured_content["result"]["result"]
        identifier = UUID(handoff["interaction_id"])
        assert identifier.version == 4
        assert handoff == {
            "status": "waiting_for_user", "interaction_id": str(identifier), "expires_at": handoff["expires_at"],
            "mechanism": "browser_review",
            "review_url": f"{ORIGIN}/api/admin/connector-deletion-reviews/{identifier}/review",
        }
        assert "read_interaction" in repr(result.content)
        assert handoff["review_url"] in repr(result.content)
        duplicate = await other.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(duplicate, CallToolResult) and duplicate.structured_content == result.structured_content
        query = {"operation": "read_interaction", "interaction_id": str(identifier)}
        forged = await client.call_tool("admin_inspect", {"request": {**query, "decision": "approve"}}, raise_on_error=False)
        assert forged.is_error
        for observer in (client, other):
            pending = await observer.call_tool("admin_inspect", {"request": query})
            Draft202012Validator(schemas["admin_inspect"]).validate(pending.structured_content)
            review = pending.structured_content["result"]["result"]
            assert review["status"] == "pending" and review["mutation"] == "not_started"
            assert review["next_action"] == "await_decision" and not review.get("receipt")
            assert review["interaction_id"] == str(identifier) and review["expires_at"] == handoff["expires_at"]
            assert review["target"] == {**DOWNSTREAM, "display_name": "Reports", "personal": False, "published": False}
            assert "credentials" in repr(review["consequences"])
            assert "revision" not in repr(review)
            for private in ("private.example.test", "nonce", "caller@example.test"):
                assert private not in repr((pending.content, pending.structured_content, result.model_dump_json()))
        assert await _present(client, DOWNSTREAM)
        reviews = create_deletion_reviews(shared_persistence.database)
        await reviews.decide_gui(
            identifier, ReviewActor(subject="second-admin", issuer="example"), ReviewDecision.APPROVE, operation="delete_connector",
        )
        completed = await client.call_tool("admin_inspect", {"request": query})
        Draft202012Validator(schemas["admin_inspect"]).validate(completed.structured_content)
        outcome = completed.structured_content["result"]["result"]
        assert outcome["status"] == outcome["mutation"] == "completed"
        assert outcome["receipt"] == RECEIPT
        assert not await _present(client, DOWNSTREAM)


async def test_group_continuation_rejects_another_purpose_or_revision_even_after_completion(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
) -> None:
    key = "admin_delete_group_approval"
    async with (
        application(browser_settings, telemetry) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
    ):
        await client.call_tool("admin_apply", {"request": CREATE})
        pending = await client.session.call_tool("admin_apply", {"request": DELETE_GROUP}, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult) and pending.request_state
        assert set(pending.input_requests) == {key}

        async def resume(request: dict[str, Any]) -> CallToolResult:
            response = await client.session.call_tool(
                "admin_apply", {"request": request}, request_state=pending.request_state,
                input_responses={key: APPROVE}, allow_input_required=True,
            )
            assert isinstance(response, CallToolResult)
            return response

        changed = {**DELETE_GROUP, "expected_revision": 2}
        for mismatch in (DELETE, changed):
            with pytest.raises(MCPError, match="Invalid or expired requestState"):
                await resume(mismatch)
        assert await groups(client)
        approved = await resume(DELETE_GROUP)
        assert approved.structured_content["result"]["result"] == {"group_id": GROUP_ID, "deleted": True}
        assert not await groups(client)
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await resume(changed)
        assert (await resume(DELETE_GROUP)).structured_content == approved.structured_content


async def test_native_pending_attempt_blocks_second_prompt_or_browser_and_replay_recovers_only_receipt(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
    shared_persistence: PersistenceRuntime,
) -> None:

    token = browser_settings.mcp.test_bearer_token
    async with (
        application(browser_settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as app,
        Client(transport(app, token), elicitation_handler=_unexpected_prompt) as client,
        Client(transport(app, token)) as browser,
    ):
        pending = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult) and pending.request_state.startswith("v1.")
        assert "review_url" not in repr(pending)
        for sender in (client, browser):
            duplicate = await sender.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
            assert isinstance(duplicate, CallToolResult) and duplicate.is_error
            assert "review_url" not in repr(duplicate)
        assert await _present(client, DOWNSTREAM)
        approved = await _resume(client, pending.request_state)
        assert approved.structured_content == {"result": {"operation": "delete_connector", "result": RECEIPT}}
        assert not await _present(client, DOWNSTREAM)
        await register_downstream(shared_persistence.database)
        replay = await _resume(client, pending.request_state)
        assert replay.structured_content == approved.structured_content
        assert await _present(client, DOWNSTREAM)


@pytest.mark.parametrize("field", ["nonce", "expires_at"])
async def test_validly_shaped_but_unissued_challenge_cannot_consume_the_original(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig, monkeypatch: pytest.MonkeyPatch, field: str,
) -> None:
    original = Context.request_state

    def unissued(context: Context) -> str | None:
        raw = original.__get__(context)
        if raw is None:
            return None
        state = json.loads(raw)
        state[field] += 300 if field == "expires_at" else str(uuid4())
        return json.dumps(state, separators=(",", ":"))

    async with (
        application(browser_settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
    ):
        challenge = await _challenge(client)
        with monkeypatch.context() as altered:
            altered.setattr(Context, "request_state", property(unissued))
            denied = await _resume(client, challenge)
        assert denied.is_error and "review_url" not in repr(denied)
        assert await _present(client, DOWNSTREAM)
        approved = await _resume(client, challenge)
        assert approved.structured_content["result"]["result"] == RECEIPT
        assert not await _present(client, DOWNSTREAM)


async def test_interruption_after_nonce_consumption_never_authorizes_a_retry(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig, monkeypatch: pytest.MonkeyPatch,
    shared_persistence: PersistenceRuntime,
) -> None:
    inserted: list[ApprovalNonceConsumption] = []
    consume = DatabaseApprovalNonceStore.consume_in_session

    async def interrupt(session: DatabaseSession, consumption: ApprovalNonceConsumption) -> bool:
        assert await consume(session, consumption)
        inserted.append(consumption)
        raise PersistenceOperationError("private failure")

    token = browser_settings.mcp.test_bearer_token
    async with (
        application(browser_settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as app,
        Client(transport(app, token), elicitation_handler=_unexpected_prompt) as client,
        Client(transport(app, token)) as browser,
    ):
        pending = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult) and pending.request_state
        prompt = pending.input_requests[KEY].params.message
        identifier = str(UUID(prompt.split("Review ID: ")[1].removesuffix(".")))
        with monkeypatch.context() as interrupted:
            interrupted.setattr(DatabaseApprovalNonceStore, "consume_in_session", staticmethod(interrupt))
            failed = await _resume(client, pending.request_state)
        replay = await _resume(client, pending.request_state)
        duplicate = await browser.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(duplicate, CallToolResult)
        inspected = await browser.call_tool("admin_inspect", {"request": {
            "operation": "read_interaction", "interaction_id": identifier,
        }})
        review = inspected.structured_content["result"]["result"]
        assert review["status"] == "indeterminate" and review["mutation"] == "unknown"
        assert review["next_action"] == "inspect_before_retry" and not review.get("receipt")
        assert identifier in repr(failed.content)
        assert len(inserted) == 1
        assert await DatabaseApprovalNonceStore(shared_persistence.database).consume(inserted[0])
        for response in (failed, replay, duplicate):
            assert response.is_error and "private failure" not in repr(response)
            guidance = response.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["operation_state"] == "unknown"
            assert guidance["recovery"]["retry"] == "inspect_before_retry"
            assert "review_url" not in repr(response)
        assert await _present(client, DOWNSTREAM)


async def test_publication_change_makes_the_native_decision_terminal_even_after_withdrawal(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
) -> None:
    async with (
        application(browser_settings, telemetry, provision=configure_downstream) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token), elicitation_handler=_unexpected_prompt) as client,
    ):
        challenge = await _challenge(client)
        for state in ("published", "unpublished"):
            await client.call_tool("admin_apply", publication(DOWNSTREAM, state))
            stale = await _resume(client, challenge)
            assert stale.is_error and "review_url" not in repr(stale)
            assert stale.meta["computerlove.tech/umbod"]["guidance"]["operation_state"] == "not_started"
            assert await _present(client, DOWNSTREAM)


@pytest.mark.parametrize("reason", ["background", "missing-client"])
async def test_inadmissible_deletion_cannot_offer_a_browser_review(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig, monkeypatch: pytest.MonkeyPatch, reason: str,
) -> None:
    async with (
        application(browser_settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token)) as client,
    ):
        with monkeypatch.context() as guard:
            if reason == "background":
                guard.setattr(Context, "is_background_task", property(lambda self: True))
            else:
                guard.setattr("umbod.mcp.administrator.human_interaction.get_access_token", lambda: None)
            denied = await client.session.call_tool("admin_apply", {"request": DELETE}, allow_input_required=True)
        assert isinstance(denied, CallToolResult) and denied.is_error
        assert "review_url" not in repr(denied)
        assert await _present(client, DOWNSTREAM)


async def test_gateway_neither_advertises_nor_dispatches_browser_deletion(
    telemetry: McpTelemetryDependencies, browser_settings: AppConfig,
) -> None:
    async def provision(database: Database) -> None:
        await register_downstream(database)
        await seed_provider_exposure(database, {
            "internal:administrator": ProviderExposure(groups={"administrators": Exposure(mode="code_mode")}),
        })

    async with (
        application(browser_settings, telemetry, provision=provision) as app,
        Client(transport(app, browser_settings.mcp.test_bearer_token)) as client,
    ):
        search = await client.call_tool("search_tools", {"query": "admin_apply", "limit": 50})
        descriptor = next(match for match in search.structured_content["matches"] if match["tool_name"] == "admin_apply")
        assert "delete_connector" not in repr(descriptor)
        rejected = await client.call_tool("execute_code", {
            "code": f"admin_apply(request={DELETE!r})",
        }, raise_on_error=False)
        assert rejected.structured_content["outcome"] == "failure"
        assert rejected.structured_content["nested_calls"][0]["tool_name"] == "admin_apply"
        assert "review_url" not in repr(rejected)
        inventory = await client.call_tool("execute_code", {
            "code": "admin_discover(request={'operation': 'list_connectors'})",
        })
        assert inventory.structured_content["outcome"] == "success"
        assert "reports" in repr(inventory.structured_content)
