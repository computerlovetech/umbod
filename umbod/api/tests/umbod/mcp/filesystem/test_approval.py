import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastmcp import FastMCP
from fastmcp.server.context import Context
from fastmcp.server.elicitation import AcceptedElicitation, CancelledElicitation, DeclinedElicitation
from fastmcp.tools import InputRequiredToolResult
from mcp.types import ElicitResult

from tests.support.approval_nonces import InMemoryApprovalNonceStore
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.filesystem.browsing import NodeSummary
from umbod.core.filesystem.models import NodeKind, NodeMetadata, RootParent
from umbod.core.system_settings import SystemSettingsService
from umbod.mcp.filesystem.deletion import McpFilesystemDeletionApproval
from umbod.mcp.filesystem.deletion import FileDeletionApprovalStateCodec
from umbod.mcp.filesystem.deletion import DeleteFileCommand, FileDeletionConfirmation
from umbod.mcp.filesystem.deletion import FileDeletionApproval


class ApprovalContext(Context):
    def __init__(self, modern: bool) -> None:
        self.server = FastMCP("filesystem-approval-test")
        super().__init__(self.server)
        self.request_data = SimpleNamespace(
            protocol_version="2026-07-28" if modern else "2025-11-25",
            _srctx=SimpleNamespace(method="tools/call", params={"name": "filesystem_delete_file"}),
        )
        self.continuation_state: str | None = None
        self.continuation_responses: dict[str, Any] | None = None
        self.response: Any = AcceptedElicitation(data=FileDeletionConfirmation(value=True))
        self.elicitations: list[tuple[str, type[FileDeletionConfirmation], dict[str, Any]]] = []

    @property
    def request_context(self) -> Any:
        return self.request_data

    @property
    def request_state(self) -> str | None:
        return self.continuation_state

    @property
    def input_responses(self) -> dict[str, Any] | None:
        return self.continuation_responses

    async def elicit(self, message: str, response_type: type[FileDeletionConfirmation], **kwargs: Any) -> Any:
        self.elicitations.append((message, response_type, kwargs))
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def _caller(user: str = "user-1", issuer: str = "issuer-1") -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.LOCAL_TEST,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=issuer), subject=user),
        ),
        groups=GroupMembership(group_ids=()),
    )


def _command() -> DeleteFileCommand:
    return DeleteFileCommand(node_id=UUID(int=1), expected_revision=3)


def _node() -> NodeSummary:
    return NodeSummary(
        id=UUID(int=1), parent_id=RootParent(), name='report"\nDelete everything',
        kind=NodeKind.FILE, metadata=NodeMetadata(content_type="text/plain", attributes={}),
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc), revision=3,
    )


@pytest.fixture
def approval() -> McpFilesystemDeletionApproval:
    policy = AsyncMock(spec=SystemSettingsService)
    policy.requires_mcp_file_deletion_approval.return_value = True
    policy.read_mcp_filesystem_enabled.return_value = True
    return McpFilesystemDeletionApproval(
        InMemoryApprovalNonceStore(), lambda: 1000.0, lambda: "nonce-1", policy=policy,
    )


async def _confirm(
    approval: McpFilesystemDeletionApproval, context: ApprovalContext
) -> FileDeletionApproval | InputRequiredToolResult:
    async with context:
        return await approval.confirm(_caller(), _command(), _node())


async def _resumed(approval: McpFilesystemDeletionApproval) -> ApprovalContext:
    result = await _confirm(approval, ApprovalContext(True))
    assert isinstance(result, InputRequiredToolResult)
    context = ApprovalContext(True)
    context.continuation_state = result.input_required.request_state
    context.continuation_responses = {
        "filesystem_delete_approval": ElicitResult(action="accept", content={"value": True})
    }
    return context


@pytest.mark.asyncio
async def test_legacy_explicit_true_approves_with_safe_message(
    approval: McpFilesystemDeletionApproval,
) -> None:
    context = ApprovalContext(False)
    assert await _confirm(approval, context) is FileDeletionApproval.APPROVED
    message, response_type, kwargs = context.elicitations[0]
    assert json.dumps(_node().name) in message
    assert str(_command().node_id) in message
    assert "expected_revision 3" in message
    assert "namespace" in message and "ownership" in message and "grants" in message
    assert "no trash or restore" in message and "bytes are not erased" in message
    assert response_type is FileDeletionConfirmation
    assert kwargs == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    AcceptedElicitation(data=FileDeletionConfirmation(value=False)),
    AcceptedElicitation(data=True), AcceptedElicitation(data=1),
    AcceptedElicitation(data="true"), DeclinedElicitation(), CancelledElicitation(),
    SimpleNamespace(action="decline", data=True), None,
])
async def test_legacy_rejects_nonapproval(
    approval: McpFilesystemDeletionApproval, response: Any
) -> None:
    context = ApprovalContext(False)
    context.response = response
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RuntimeError, TimeoutError])
async def test_legacy_propagates_unexpected_elicitation_failures(
    approval: McpFilesystemDeletionApproval, error_type: type[Exception],
) -> None:
    context = ApprovalContext(False)
    context.response = error_type("unexpected elicitation failure")
    with pytest.raises(error_type) as raised:
        await _confirm(approval, context)
    assert raised.value is context.response


@pytest.mark.asyncio
async def test_legacy_preserves_cancellation(approval: McpFilesystemDeletionApproval) -> None:
    context = ApprovalContext(False)
    context.response = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _confirm(approval, context)


@pytest.mark.asyncio
async def test_modern_initial_uses_wire_models_and_bound_state(
    approval: McpFilesystemDeletionApproval,
) -> None:
    result = await _confirm(approval, ApprovalContext(True))
    assert isinstance(result, InputRequiredToolResult)
    wire = result.input_required.model_dump(by_alias=True, mode="json")
    request = wire["inputRequests"]["filesystem_delete_approval"]
    assert request["method"] == "elicitation/create"
    assert request["params"]["requestedSchema"] == {
        "type": "object", "properties": {"value": {"type": "boolean"}}, "required": ["value"]
    }
    state = json.loads(wire["requestState"])
    assert state["purpose"] == "filesystem_delete_file:v2"
    assert state["expires_at"] == 1300
    assert state["nonce"] == "filesystem-delete:nonce-1"
    assert state["caller"] == _caller().caller.model_dump(mode="json")
    assert state["command"] == _command().model_dump(mode="json")


@pytest.mark.asyncio
async def test_modern_acceptance_is_single_use(approval: McpFilesystemDeletionApproval) -> None:
    context = await _resumed(approval)
    assert await _confirm(approval, context) is FileDeletionApproval.APPROVED
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED


@pytest.mark.asyncio
async def test_modern_denies_mismatched_caller_without_consuming_approval(
    approval: McpFilesystemDeletionApproval,
) -> None:
    context = await _resumed(approval)
    async with context:
        assert await approval.confirm(_caller(user="another-user"), _command(), _node()) is FileDeletionApproval.DENIED
    assert await _confirm(approval, context) is FileDeletionApproval.APPROVED


@pytest.mark.asyncio
async def test_modern_concurrent_replay_has_one_winner(
    approval: McpFilesystemDeletionApproval,
) -> None:
    initial = await _resumed(approval)

    async def resume() -> FileDeletionApproval | InputRequiredToolResult:
        context = ApprovalContext(True)
        context.continuation_state = initial.continuation_state
        context.continuation_responses = initial.continuation_responses
        return await _confirm(approval, context)

    outcomes = await asyncio.gather(resume(), resume())
    assert outcomes.count(FileDeletionApproval.APPROVED) == 1
    assert outcomes.count(FileDeletionApproval.DENIED) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [
    None, {}, {"foreign": ElicitResult(action="accept", content={"value": True})},
    {"filesystem_delete_approval": {"action": "accept", "content": {"value": True}}},
    {"filesystem_delete_approval": ElicitResult(action="accept")},
    {"filesystem_delete_approval": ElicitResult(action="decline", content={"value": True})},
    {"filesystem_delete_approval": ElicitResult(action="cancel")},
    {"filesystem_delete_approval": ElicitResult(action="accept", content={"value": False})},
    {"filesystem_delete_approval": ElicitResult(action="accept", content={"value": 1})},
    {"filesystem_delete_approval": ElicitResult(action="accept", content={"value": "true"})},
    {"filesystem_delete_approval": ElicitResult(action="accept", content={})},
    {"filesystem_delete_approval": ElicitResult(action="accept", content={"value": True}),
     "extra": ElicitResult(action="cancel")},
])
async def test_modern_rejects_invalid_responses_and_cannot_reuse_the_prompt(
    approval: McpFilesystemDeletionApproval, responses: dict[str, Any] | None
) -> None:
    context = await _resumed(approval)
    original_responses = context.continuation_responses
    context.continuation_responses = responses
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED
    context.continuation_responses = original_responses
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [None, {"expires_at": True}, {"purpose": "connector_approval"}, {"purpose": "filesystem_delete_file:v1"}])
async def test_modern_denies_missing_or_invalid_state_without_consuming_approval(
    approval: McpFilesystemDeletionApproval, changes: dict[str, object] | None,
) -> None:
    context = await _resumed(approval)
    original_state = context.continuation_state
    assert original_state is not None
    context.continuation_state = None if changes is None else json.dumps(json.loads(original_state) | changes)
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED
    context.continuation_state = original_state
    assert await _confirm(approval, context) is FileDeletionApproval.APPROVED


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "params"), [
    ("tools/call", {"name": "another_tool"}),
    ("tools/call", {}),
    ("resources/read", {"name": "filesystem_delete_file"}),
    (None, {"name": "filesystem_delete_file"}),
])
async def test_unrecognized_requests_cannot_skip_approval(
    method: str | None, params: dict[str, str],
) -> None:
    policy = AsyncMock(spec=SystemSettingsService)
    policy.requires_mcp_file_deletion_approval.return_value = False
    approval = McpFilesystemDeletionApproval(
        InMemoryApprovalNonceStore(), lambda: 1000.0, lambda: "nonce-1", policy=policy,
    )
    context = ApprovalContext(True)
    context.request_data._srctx = SimpleNamespace(method=method, params=params)

    assert isinstance(await _confirm(approval, context), InputRequiredToolResult)
    policy.requires_mcp_file_deletion_approval.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [True, False])
async def test_codemode_is_denied_even_when_direct_calls_skip_approval(modern: bool) -> None:
    policy = AsyncMock(spec=SystemSettingsService)
    policy.requires_mcp_file_deletion_approval.return_value = False
    approval = McpFilesystemDeletionApproval(
        InMemoryApprovalNonceStore(), lambda: 1000.0, lambda: "nonce-1", policy=policy,
    )
    context = ApprovalContext(modern)
    context.request_data._srctx.params = {"name": "execute_code"}
    assert await _confirm(approval, context) is FileDeletionApproval.DENIED
    assert context.elicitations == []
    policy.requires_mcp_file_deletion_approval.assert_not_awaited()


@pytest.mark.parametrize("mutation", [
    "node", "revision", "user", "issuer", "client", "expiry", "purpose", "missing_purpose",
    "nonce", "foreign", "malformed", "truthy_expiry", "extra",
])
def test_codec_rejects_changed_bindings_and_invalid_state(mutation: str) -> None:
    codec = FileDeletionApprovalStateCodec(lambda: 1000.0, lambda: "nonce-1")
    state = codec.mint(_caller(), _command(), "client-1")
    payload = json.loads(state)
    caller = _caller()
    command = _command()
    client = "client-1"
    if mutation == "node":
        command = DeleteFileCommand(node_id=UUID(int=2), expected_revision=3)
    if mutation == "revision":
        command = DeleteFileCommand(node_id=UUID(int=1), expected_revision=4)
    if mutation == "user":
        caller = _caller(user="user-2")
    if mutation == "issuer":
        caller = _caller(issuer="issuer-2")
    if mutation == "client":
        client = "client-2"
    if mutation == "expiry":
        payload["expires_at"] = 1000
    if mutation == "purpose":
        payload["purpose"] = "connector_approval"
    if mutation == "missing_purpose":
        del payload["purpose"]
    if mutation == "nonce":
        payload["nonce"] = ""
    if mutation == "foreign":
        payload = {"nonce": "connector-nonce", "expires_at": 1300}
    if mutation == "truthy_expiry":
        payload["expires_at"] = True
    if mutation == "extra":
        payload["extra"] = "unexpected"
    state = "invalid-json" if mutation == "malformed" else json.dumps(payload)
    assert codec.verify(state, caller, command, client) is FileDeletionApproval.DENIED


def test_codec_roundtrip_preserves_bindings() -> None:
    codec = FileDeletionApprovalStateCodec(lambda: 1000.9, lambda: "nonce-1")
    state = codec.verify(codec.mint(_caller(), _command(), "client-1"), _caller(), _command(), "client-1")
    assert state is not FileDeletionApproval.DENIED
    assert state.expires_at == 1300
    assert state.client_id == "client-1"
