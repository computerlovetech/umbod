from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ElicitRequest, ElicitResult, InputRequiredResult
from pydantic import ValidationError

from umbod.core.administrator.action_reviews import create_action_reviews
from umbod.core.filesystem.namespaces import PreparedNamespaceDeletion, SharedNamespaceView
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, NamespaceAssignment
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.administrator.deletion_targets import DeleteNamespace, binding
from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.support.filesystem.managed_grants import ACCESS, ADMIN, ISSUER, issue_target, shared_namespace
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)
from tests.umbod.mcp.administrator.review_support import APPROVE, unexpected_prompt


_KEY = "admin_delete_namespace_approval"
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


@pytest.mark.asyncio
async def test_confirmation_binds_recipient_changes_without_exposing_identity(shared_persistence: PersistenceRuntime) -> None:
    database = shared_persistence.database
    namespace = await shared_namespace(database, "Team")
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    reviews = create_action_reviews(database, namespace_issuer=ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    direct = (NamespaceAssignment(namespace_id=namespace.id, access="read"),)
    approvals = []
    for _ in range(2):
        target = await issue_target(database)
        current = await service.read(ADMIN, target)
        saved = await service.replace(
            ADMIN, target, expected_etag=current.etag,
            enabled=False, node_shares_enabled=False, direct=direct,
        )
        prepared = await reviews.prepare_namespace(namespace.id, namespace.revision, namespace.root_revision)
        assert isinstance(prepared, PreparedNamespaceDeletion)
        approval = binding(prepared)
        assert target.target_id not in approval.model_dump_json()
        approvals.append(approval)
        await service.replace(
            ADMIN, target, expected_etag=saved.etag,
            enabled=False, node_shares_enabled=False, direct=(),
        )
    assert approvals[0] != approvals[1]


async def _create(client: Client[Any], name: str) -> SharedNamespaceView:
    created = await client.call_tool("admin_apply", {"request": {
        "operation": "create_namespace", "namespace": {"name": name, "access_changes": []},
    }})
    assert created.structured_content is not None
    return SharedNamespaceView.model_validate(created.structured_content["result"]["result"])


@asynccontextmanager
async def _client(telemetry: McpTelemetryDependencies) -> AsyncGenerator[Client[Any]]:
    settings = application_settings()
    settings.oidc.issuer_url = "https://issuer.example.test"
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=unexpected_prompt) as client,
    ):
        yield client


async def _list(client: Client[Any]) -> list[SharedNamespaceView]:
    listed = await client.call_tool("admin_discover", {"request": {"operation": "list_namespaces"}})
    assert listed.structured_content is not None
    return [SharedNamespaceView.model_validate(item) for item in listed.structured_content["result"]["result"]]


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
        assert "group grants" in message and "description" in message and "root" in message
        assert "Review ID:" in message and str(target.root_node_id) not in message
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
async def test_root_revision_conflict_is_reported_before_prompting(telemetry: McpTelemetryDependencies) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        request = _request(target).model_dump(mode="json")
        request["expected_root_revision"] += 1
        refused = await client.session.call_tool("admin_apply", {"request": request}, allow_input_required=True)
        assert isinstance(refused, CallToolResult) and refused.is_error
        guidance = refused.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "namespace_root_revision_conflict"


@pytest.mark.asyncio
async def test_approval_cannot_be_redirected_to_another_namespace_or_revision(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        other = await _create(client, "Team")
        original = _request(target).model_dump(mode="json")
        pending = await client.session.call_tool("admin_apply", {"request": original}, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult)
        for changed in (
            _request(other).model_dump(mode="json"),
            {**original, "expected_revision": target.revision + 1},
            {**original, "expected_root_revision": target.root_revision + 1},
        ):
            with pytest.raises(MCPError, match="Invalid or expired requestState"):
                await client.session.call_tool(
                    "admin_apply", {"request": changed}, request_state=pending.request_state,
                    input_responses={_KEY: APPROVE},
                )
        assert await _list(client) == [target, other]


@pytest.mark.asyncio
async def test_policy_change_during_confirmation_returns_the_terminal_refusal(telemetry: McpTelemetryDependencies) -> None:
    async with _client(telemetry) as client:
        target = await _create(client, "Shared")
        request = {"request": _request(target).model_dump(mode="json")}
        pending = await client.session.call_tool("admin_apply", request, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult)
        await client.call_tool("admin_apply", {"request": {
            "operation": "update_namespace", "namespace_id": str(target.id),
            "namespace": {"name": "Changed", "access_changes": [], "expected_revision": target.revision},
        }})
        refused = await client.session.call_tool(
            "admin_apply", request, request_state=pending.request_state, input_responses={_KEY: APPROVE},
        )
        assert isinstance(refused, CallToolResult) and refused.is_error
        guidance = refused.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "namespace_revision_conflict"
        assert guidance["recovery"]["retry"] == "never"
        assert (await _list(client))[0].name == "Changed"


@pytest.mark.asyncio
async def test_browser_handoff_projects_only_the_reviewed_namespace(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = application_settings()
    settings.oidc.issuer_url = "https://issuer.example.test"
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: descriptor.marker)
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        target = await _create(client, "Shared")
        request = {"request": _request(target).model_dump(mode="json")}
        result = await client.call_tool("admin_apply", request)
        repeated = await client.call_tool("admin_apply", request)
        assert repeated.structured_content == result.structured_content
        handoff = result.structured_content["result"]["result"]
        identifier = handoff["interaction_id"]
        assert handoff["review_url"].endswith(f"/api/admin/action-reviews/{identifier}/review")
        inspected = await client.call_tool("admin_inspect", {"request": {
            "operation": "read_interaction", "interaction_id": identifier,
        }})
        review = inspected.structured_content["result"]["result"]
        assert review["operation"] == "delete_namespace" and review["status"] == "pending"
        assert review["target"] == {
            "namespace_id": str(target.id), "name": target.name,
            "revision": target.revision, "root_revision": target.root_revision,
        }
        assert await _list(client) == [target]
