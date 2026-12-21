from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.auth import AccessToken
from fastmcp.tools import InputRequiredToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ElicitResult, InputRequiredResult
from pydantic import ConfigDict
from pydantic.json_schema import SkipJsonSchema

from tests.support.approval_nonces import InMemoryApprovalNonceStore
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.mcp.elicitation import ConfirmationDecision, ConfirmationOperation, ConfirmationUnavailable, McpConfirmation
from umbod.mcp.elicitation import protocol
from umbod.proxies import Model


_OPERATION = ConfirmationOperation("admin_apply", "admin_apply:v1", "admin_apply_approval", "admin-apply")
_GROUP_ID = UUID(int=1)
_PROMPT = "Apply approved group revision 3?"


class GroupRevisionBinding(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    group_id: UUID
    revision: int


@dataclass
class ConfirmationFixture:
    server: FastMCP
    confirmation: McpConfirmation
    client_id: str
    caller: CallerSnapshot
    now: float
    operation: ConfirmationOperation
    binding: GroupRevisionBinding


def _caller(subject: str) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="issuer"), subject=subject),
        ),
        groups=GroupMembership(group_ids=()),
    )


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> ConfirmationFixture:
    def access_token() -> AccessToken:
        return AccessToken(token="test-token", client_id=fixture.client_id, scopes=[])

    def clock() -> float:
        return fixture.now

    fixture = ConfirmationFixture(
        server=FastMCP("confirmation-test"),
        confirmation=McpConfirmation(InMemoryApprovalNonceStore(), clock, lambda: "nonce-1"),
        client_id="client-1",
        caller=_caller("caller-1"),
        now=1000,
        operation=_OPERATION,
        binding=GroupRevisionBinding(group_id=_GROUP_ID, revision=3),
    )
    monkeypatch.setattr(protocol, "get_access_token", access_token)

    async def confirm() -> bool | SkipJsonSchema[InputRequiredResult]:
        result = await fixture.confirmation.confirm(
            fixture.caller, fixture.binding, operation=fixture.operation, prompt=_PROMPT,
        )
        if isinstance(result, InputRequiredToolResult):
            return result.input_required
        return result is ConfirmationDecision.APPROVED

    fixture.server.tool(confirm, name=_OPERATION.tool_name)
    fixture.server.tool(confirm, name="execute_code")
    return fixture


async def _start(client: Client) -> InputRequiredResult:
    result = await client.session.call_tool(
        _OPERATION.tool_name, {}, allow_input_required=True,
    )
    assert isinstance(result, InputRequiredResult)
    assert result.request_state is not None
    assert result.request_state.startswith("v1.")
    assert result.input_requests[_OPERATION.request_key].params.message == _PROMPT
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["accept", "decline", "cancel"])
async def test_sealed_confirmation_can_be_used_only_once(
    harness: ConfirmationFixture, decision: Literal["accept", "decline", "cancel"],
) -> None:
    async with Client(harness.server) as client:
        pending = await _start(client)
        approve = ElicitResult(action="accept", content={"value": True})
        first = approve if decision == "accept" else ElicitResult(action=decision)
        for response, expected in [(first, decision == "accept"), (approve, False)]:
            result = await client.session.call_tool(
                _OPERATION.tool_name, {},
                request_state=pending.request_state,
                input_responses={_OPERATION.request_key: response},
            )
            assert isinstance(result, CallToolResult)
            assert result.structured_content == {"result": expected}


@pytest.mark.asyncio
@pytest.mark.parametrize(("subject", "can_approve"), [("caller-1", False), ("caller-2", True)])
async def test_state_only_continuation_consumes_only_the_bound_callers_approval(
    harness: ConfirmationFixture, subject: str, can_approve: bool,
) -> None:
    async with Client(harness.server) as client:
        pending = await _start(client)
        original = harness.caller
        harness.caller = _caller(subject)
        denied = await client.session.call_tool(
            _OPERATION.tool_name, {}, request_state=pending.request_state, allow_input_required=True,
        )
        assert isinstance(denied, CallToolResult)
        assert denied.structured_content == {"result": False}

        harness.caller = original
        replay = await client.session.call_tool(
            _OPERATION.tool_name, {}, request_state=pending.request_state, allow_input_required=True,
            input_responses={_OPERATION.request_key: ElicitResult(action="accept", content={"value": True})},
        )
        assert isinstance(replay, CallToolResult)
        assert replay.structured_content == {"result": can_approve}


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["group", "revision", "caller", "client", "operation", "key", "expiration", "decline"])
async def test_continuation_does_not_authorize_changed_binding_or_decline(
    harness: ConfirmationFixture, changed: str,
) -> None:
    async with Client(harness.server) as client:
        pending = await _start(client)
        if changed == "group":
            harness.binding = GroupRevisionBinding(group_id=UUID(int=2), revision=3)
        if changed == "revision":
            harness.binding = GroupRevisionBinding(group_id=_GROUP_ID, revision=4)
        if changed == "caller":
            harness.caller = _caller("caller-2")
        if changed == "client":
            harness.client_id = "client-2"
        if changed == "operation":
            harness.operation = replace(harness.operation, purpose="another_operation:v1")
        if changed == "expiration":
            harness.now += 300
        response = ElicitResult(action="decline") if changed == "decline" else ElicitResult(
            action="accept", content={"value": True},
        )
        result = await client.session.call_tool(
            _OPERATION.tool_name, {},
            request_state=pending.request_state,
            input_responses={"filesystem_delete_approval" if changed == "key" else _OPERATION.request_key: response},
        )
    assert isinstance(result, CallToolResult)
    assert result.structured_content == {"result": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(("value", "approved"), [(True, True), (False, False)])
async def test_legacy_requires_explicit_true(harness: ConfirmationFixture, value: bool, approved: bool) -> None:
    async def answer(message: str, *args: object) -> dict[str, bool]:
        assert message == _PROMPT
        return {"value": value}

    async with Client(harness.server, mode="legacy", elicitation_handler=answer) as client:
        result = await client.call_tool(_OPERATION.tool_name, {})
    assert result.structured_content == {"result": approved}


@pytest.mark.asyncio
async def test_invalid_legacy_response_is_treated_as_unavailable(harness: ConfirmationFixture) -> None:
    async def invalid_answer(message: str, *args: object) -> dict[str, str]:
        return {"value": "not a boolean"}

    async def confirm() -> str:
        try:
            await harness.confirmation.confirm(harness.caller, harness.binding, operation=_OPERATION, prompt=_PROMPT)
        except ConfirmationUnavailable:
            return "unavailable"
        return "unexpected decision"

    server = FastMCP("legacy-response")
    server.tool(confirm, name=_OPERATION.tool_name)
    async with Client(server, mode="legacy", elicitation_handler=invalid_answer) as client:
        result = await client.call_tool(_OPERATION.tool_name, {})
    assert result.data == "unavailable"


@pytest.mark.asyncio
async def test_execute_code_cannot_request_or_receive_approval(harness: ConfirmationFixture) -> None:
    async with Client(harness.server) as client:
        result = await client.call_tool("execute_code", {})
    assert result.structured_content == {"result": False}


@pytest.mark.asyncio
async def test_absent_active_context_cannot_authorize(harness: ConfirmationFixture) -> None:
    with pytest.raises(ConfirmationUnavailable):
        await harness.confirmation.confirm(
            harness.caller, GroupRevisionBinding(group_id=_GROUP_ID, revision=3), operation=_OPERATION, prompt=_PROMPT,
        )


@pytest.mark.asyncio
async def test_missing_client_identity_cannot_authorize(harness: ConfirmationFixture) -> None:
    harness.client_id = ""
    async with Client(harness.server) as client:
        result = await client.call_tool(
            _OPERATION.tool_name, {}, raise_on_error=False,
        )
    assert result.is_error


@pytest.mark.asyncio
async def test_tampered_wire_state_is_rejected_by_framework(harness: ConfirmationFixture) -> None:
    async with Client(harness.server) as client:
        pending = await _start(client)
        assert pending.request_state is not None
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await client.session.call_tool(
                _OPERATION.tool_name, {},
                request_state=pending.request_state + "tampered",
                input_responses={_OPERATION.request_key: ElicitResult(action="accept", content={"value": True})},
            )
