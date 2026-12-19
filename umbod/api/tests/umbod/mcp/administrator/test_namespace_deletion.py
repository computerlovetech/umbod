from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ElicitRequest, ElicitResult, InputRequiredResult
from pydantic import ValidationError

from umbod.core.administrator import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.filesystem.errors import PolicyRevisionConflict
from umbod.core.filesystem.namespaces import (
    DeleteSharedNamespace,
    NamespaceDeletionResult,
    NamespaceManagement,
    SharedNamespaceView,
)
from umbod.mcp.administrator.confirmation import AdministratorConfirmation
from umbod.mcp.administrator.namespace_deletion import AdministratorNamespaceDeletion, DeleteNamespace
from umbod.mcp.telemetry import McpTelemetryDependencies
from umbod.mcp.tools.errors import BuiltinToolRejected

from .test_application import application, application_settings, transport
from .test_application import telemetry as telemetry


_ADMIN = AdministratorPrincipal(memberships=("administrators",))
_TARGET = SharedNamespaceView(
    id=UUID(int=1), root_node_id=UUID(int=2), name="Shared", groups=[],
    revision=3, root_revision=7, description="",
)


def _request(target: SharedNamespaceView) -> DeleteNamespace:
    return DeleteNamespace(
        operation="delete_namespace", namespace_id=target.id,
        expected_revision=target.revision, expected_root_revision=target.root_revision,
    )


@pytest.mark.parametrize("invalid", [
    {"expected_revision": True}, {"expected_revision": 0}, {"expected_root_revision": "7"},
    {"expected_root_revision": -1}, {"approved": True},
])
def test_delete_rejects_invalid_revisions_and_agent_approval(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DeleteNamespace.model_validate({**_request(_TARGET).model_dump(), **invalid})


@pytest.fixture
def namespaces() -> AsyncMock:
    namespaces = AsyncMock(spec=NamespaceManagement)
    namespaces.list.return_value = [_TARGET]
    return namespaces


@pytest.fixture
def confirmation() -> AsyncMock:
    confirmation = AsyncMock(spec=AdministratorConfirmation)
    confirmation.require.return_value = _ADMIN
    return confirmation


@pytest.fixture
def deletion(namespaces: AsyncMock, confirmation: AsyncMock) -> AdministratorNamespaceDeletion:
    return AdministratorNamespaceDeletion(AdministratorAccess("administrators"), namespaces, confirmation)


@pytest.mark.asyncio
async def test_nonadministrator_cannot_inspect_prompt_or_delete(
    deletion: AdministratorNamespaceDeletion, namespaces: AsyncMock, confirmation: AsyncMock,
) -> None:
    with pytest.raises(AdministratorAccessDenied):
        await deletion.delete(AdministratorPrincipal(memberships=()), _request(_TARGET))
    namespaces.list.assert_not_awaited()
    confirmation.require.assert_not_awaited()
    namespaces.delete.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "code"), [
    (NamespaceDeletionResult.NOT_FOUND, "namespace_not_found"),
    (NamespaceDeletionResult.NOT_EMPTY, "namespace_not_empty"),
    (NamespaceDeletionResult.ACTIVE_UPLOADS, "namespace_active_uploads"),
])
async def test_confirmed_deletion_rejects_blocked_commit(
    deletion: AdministratorNamespaceDeletion, namespaces: AsyncMock, confirmation: AsyncMock,
    outcome: NamespaceDeletionResult, code: str,
) -> None:
    namespaces.delete.return_value = outcome
    request = _request(_TARGET)
    with pytest.raises(BuiltinToolRejected) as rejected:
        await deletion.delete(_ADMIN, request)
    assert rejected.value.details.code == code
    assert confirmation.require.await_args.args == (_ADMIN, request)
    namespaces.delete.assert_awaited_once_with(
        _TARGET.id, DeleteSharedNamespace(expected_revision=3, expected_root_revision=7),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "code"), [
    ("revision", "namespace_revision_conflict"),
    ("root_revision", "namespace_root_revision_conflict"),
])
async def test_change_during_confirmation_requires_new_review(
    deletion: AdministratorNamespaceDeletion, namespaces: AsyncMock, field: str, code: str,
) -> None:
    namespaces.list.side_effect = [[_TARGET], [_TARGET.model_copy(update={field: 8})]]
    namespaces.delete.side_effect = PolicyRevisionConflict
    with pytest.raises(BuiltinToolRejected) as rejected:
        await deletion.delete(_ADMIN, _request(_TARGET))
    assert rejected.value.details.code == code
    namespaces.delete.assert_awaited_once()


async def _create(client: Client[Any], name: str) -> SharedNamespaceView:
    created = await client.call_tool("admin_apply", {"request": {
        "operation": "create_namespace", "namespace": {"name": name, "groups": []},
    }})
    assert created.structured_content is not None
    return SharedNamespaceView.model_validate(created.structured_content["result"]["result"])


@asynccontextmanager
async def _client(telemetry: McpTelemetryDependencies) -> AsyncGenerator[Client[Any]]:
    settings = application_settings()
    settings = settings.model_copy(update={
        "oidc": settings.oidc.model_copy(update={"issuer_url": "https://issuer.example.test"}),
    })
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        yield client


async def _list(client: Client[Any]) -> list[SharedNamespaceView]:
    listed = await client.call_tool("admin_discover", {"request": {"operation": "list_namespaces"}})
    assert listed.structured_content is not None
    return [SharedNamespaceView.model_validate(item) for item in listed.structured_content["result"]["result"]]


_KEY = "admin_delete_namespace_approval"


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_only_explicit_approval_deletes_the_reviewed_namespace(
    telemetry: McpTelemetryDependencies, approved: bool,
) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        request = {"request": _request(target).model_dump(mode="json")}
        pending = await client.session.call_tool("admin_apply", request, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult)
        assert pending.input_requests is not None
        prompt = pending.input_requests[_KEY]
        assert isinstance(prompt, ElicitRequest)
        message = prompt.params.message
        assert str(target.id) in message and target.name in message
        assert f"policy revision {target.revision}" in message
        assert f"root revision {target.root_revision}" in message
        assert "group grants" in message
        result = await client.session.call_tool(
            "admin_apply", request, request_state=pending.request_state,
            input_responses={_KEY: ElicitResult(action="accept", content={"value": approved})},
        )
        assert isinstance(result, CallToolResult)
        if approved:
            assert result.structured_content == {"result": {
                "operation": "delete_namespace", "result": {"namespace_id": str(target.id), "deleted": True},
            }}
            assert await _list(client) == []
        else:
            assert result.is_error
            assert await _list(client) == [target]


@pytest.mark.asyncio
async def test_approval_cannot_be_redirected_to_another_namespace(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        other = await _create(client, "Team")
        pending = await client.session.call_tool(
            "admin_apply", {"request": _request(target).model_dump(mode="json")}, allow_input_required=True,
        )
        assert isinstance(pending, InputRequiredResult)
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await client.session.call_tool(
                "admin_apply", {"request": _request(other).model_dump(mode="json")},
                request_state=pending.request_state,
                input_responses={_KEY: ElicitResult(action="accept", content={"value": True})},
            )
        assert await _list(client) == [target, other]


@pytest.mark.asyncio
async def test_client_without_elicitation_cannot_delete(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        with pytest.raises(MCPError, match="Elicitation not supported"):
            await client.call_tool("admin_apply", {"request": _request(target).model_dump(mode="json")})
        assert await _list(client) == [target]
