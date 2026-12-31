import asyncio
import os
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.messages import MessageHandler
from fastmcp.client.transports import StreamableHttpTransport
from mcp.types import TextContent, ToolListChangedNotification

from live_runtime_tests.support.group_target import GroupTarget, group_target
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.mcp.connectors.sdk.code_names import sdk_code_function
from umbod.core.identity.sdk import managed_id_from_permission_id
from live_runtime_tests.support.deletion import approve_deletion, prepare_deletion
from live_runtime_tests.support.echo import installed_echo
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.exposure import Exposure, change_exposure, visible_search_matches
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.sdk import (
    CATALOG, CREATE, FIXTURE_DIRECTORY, READ, SAVE, SUBMIT, VALIDATE,
    business_schema, configuration_changes, failure_code, prepare_configuration, set_sdk_authoring,
)

pytestmark = pytest.mark.parametrize("exposure", [
    pytest.param("direct", marks=pytest.mark.live_signed_identity),
    pytest.param("deferred", marks=pytest.mark.live_deferred),
    pytest.param("code_mode", marks=pytest.mark.live_codemode),
])


_OPERATION = "hallo_world"
_ADDED = "hallo_world_extra"
_BASE_CAPABILITY_DESCRIPTION = "Greets the caller."
_OVERRIDE_CAPABILITY_DESCRIPTION = "Curated paprika capability."


@dataclass(frozen=True, slots=True)
class SdkToolAccess:
    client: Client[Any]
    exposure: Exposure
    connector_id: str
    direct_tools: frozenset[str]

    def code_binding(self, operation: str) -> str:
        return sdk_code_function(UUID(self.connector_id), _OPERATION, operation)

    async def discovered_names(self) -> set[str]:
        listed = {tool.name for tool in await self.client.list_tools()}
        if self.exposure == "direct":
            return listed
        assert {name for name in listed if name.startswith(("sdk.", "umbod_sdk_"))} == self.direct_tools
        matches = await self.search_matches()
        return {item["tool_name"] for item in matches}

    async def search_matches(self) -> list[dict[str, Any]]:
        matches = await visible_search_matches(self.client, query=_OPERATION, connector_ids=[f"sdk:{self.connector_id}"])
        if self.exposure == "code_mode":
            for item in matches:
                assert item["code_function_name"] == self.code_binding(item["operation_name"])
        return matches

    async def capability_description_visibility(self, description: str, query: str) -> tuple[bool, bool]:
        listed = {tool.name: tool for tool in await self.client.list_tools()}
        matching_tools = await visible_search_matches(self.client, query=query, connector_ids=[f"sdk:{self.connector_id}"])
        manifest = (listed["search_tools"].description or "") if "search_tools" in listed else ""
        expected_name = sdk_public_tool_name(UUID(self.connector_id), _OPERATION, _OPERATION)
        assert all(item["tool_name"] == expected_name for item in matching_tools)
        assert all(item["description"] == "Return a greeting." for item in matching_tools)
        assert all(
            item["code_function_name"] == self.code_binding(_OPERATION)
            for item in matching_tools if self.exposure == "code_mode"
        )
        return description in manifest, bool(matching_tools)

    async def wait_for_capability_description(self, description: str, query: str) -> None:
        async with asyncio.timeout(15):
            while await self.capability_description_visibility(description, query) != (True, True):
                await asyncio.sleep(0.25)

    async def call(self, name: str) -> CallToolResult:
        return await self.call_with_arguments(name, {})

    async def call_with_arguments(self, name: str, arguments: dict[str, str]) -> CallToolResult:
        if self.exposure == "code_mode":
            bindings = {
                sdk_public_tool_name(UUID(self.connector_id), _OPERATION, key): self.code_binding(key)
                for key in (_OPERATION, _ADDED)
            }
            binding = bindings[name]
            return await self.client.call_tool("execute_code", {"code": f"{binding}(**{arguments!r})"}, raise_on_error=False)
        if self.exposure == "deferred":
            return await self.client.call_tool("execute_tool", {"tool_name": name, "arguments": arguments}, raise_on_error=False)
        return await self.client.call_tool(name, arguments, raise_on_error=False)

    async def wait_for_tool(self, name: str, *, visible: bool) -> None:
        matches: set[str] = set()
        try:
            async with asyncio.timeout(15):
                while True:
                    matches = await self.discovered_names()
                    if (name in matches) == visible:
                        return
                    await asyncio.sleep(0.25)
        except TimeoutError:
            raise AssertionError(f"SDK tool visibility did not reach {visible}; last matches: {sorted(matches)}") from None

    async def assert_denied(self, name: str) -> None:
        result = await self.call(name)
        if self.exposure == "code_mode" and result.is_error:
            assert result.content[0].text == "Authorization failed for tool 'execute_code': not found or not authorized"
            assert not result.structured_content
        elif self.exposure == "code_mode":
            assert result.structured_content is not None
            assert result.structured_content["outcome"] == "failure"
            assert all(call["outcome"] == "failure" for call in result.structured_content["nested_calls"])
        else:
            assert result.is_error
            assert not result.structured_content

    async def assert_pinned_result(self, name: str) -> None:
        result = await self.call(name)
        assert not result.is_error
        if self.exposure == "code_mode":
            assert result.structured_content is not None
            assert result.structured_content["outcome"] == "success"
            assert result.structured_content["final_value"] == {"result": "Hallo, world!"}
            assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == [name]
        else:
            assert result.structured_content == {"result": "Hallo, world!"}
            assert any(isinstance(content, TextContent) and content.text == "Hallo, world!" for content in result.content)


def _issue_proxy_token(tls: ssl.SSLContext, url: str, bearer: str) -> str:
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity:
        return proxy_token(url, bearer, identity)


async def _proxy_tokens(tls: ssl.SSLContext, *requests: tuple[str, str]) -> tuple[str, ...]:
    async with asyncio.TaskGroup() as group:
        tokens = [
            group.create_task(asyncio.to_thread(_issue_proxy_token, tls, url, bearer))
            for url, bearer in requests
        ]
    return tuple(token.result() for token in tokens)


def set_grant(client: httpx2.Client, target: GroupTarget, connector_id: str, status: Literal["enabled", "disabled"]) -> None:
    target.patch_connectors(client, {"capabilities": [{
        "connector_id": f"sdk:{connector_id}", "capability_kind": "tool",
        "capability_key": _OPERATION, "permission_status": status,
    }]})


async def _check_added_tool_grant(api: httpx2.Client, target: GroupTarget, access: SdkToolAccess) -> None:
    endpoint = f"{CATALOG}/{access.connector_id}/capabilities?include=tools"
    name = sdk_public_tool_name(UUID(access.connector_id), _OPERATION, _ADDED)
    capability = {"connector_id": f"sdk:{access.connector_id}", "capability_kind": "tool", "capability_key": _ADDED}
    checked(api.patch(endpoint, json={"operations": [{
        "operation": "set_capability_activation", "capability_kind": "tool",
        "capability_key": _ADDED, "activation_status": "enabled",
    }]}))
    await access.wait_for_tool(name, visible=False)
    await access.assert_denied(name)
    try:
        target.patch_connectors(api, {"capabilities": [{**capability, "permission_status": "enabled"}]})
        await access.wait_for_tool(name, visible=True)
        await access.assert_pinned_result(name)
    finally:
        target.patch_connectors(api, {"capabilities": [{**capability, "permission_status": "disabled"}]})
    await access.assert_denied(name)
    await access.wait_for_tool(name, visible=False)


class SdkToolChangeNotification(MessageHandler):
    def __init__(self) -> None:
        self.received = asyncio.Event()

    async def on_tool_list_changed(self, message: ToolListChangedNotification) -> None:
        self.received.set()


def _discovery_events(api: httpx2.Client, after: int) -> list[dict[str, Any]]:
    response = api.get("/system/events", params={
        "after_sequence": after, "limit": 100, "event_type": "connector.discovery.changed",
    })
    assert response.status_code == 200
    return response.json()


def _discovery_checkpoint(api: httpx2.Client) -> int:
    checkpoint = 0
    while events := _discovery_events(api, checkpoint):
        checkpoint = events[-1]["sequence"]
    return checkpoint


async def _save_exact_apply_candidate(
    editor: Client[Any], original: dict[str, str], source: str,
) -> tuple[str, str]:
    revised = (
        source.replace('import ConfigurationCheckResult, Connector', 'import ConfigurationCheckResult, Connector, ToolFailure')
        .replace('name="Hallo World"', 'name="Hallo World revised"')
        .replace('description="Return a greeting."', 'description="Return a personal greeting."')
        .replace('input_schema={"type": "object", "additionalProperties": False}',
                 'input_schema={"type": "object", "properties": {"recipient": {"type": "string"}}, '
                 '"required": ["recipient"], "additionalProperties": False}')
        .replace('output_schema={"type": "string"}', 'output_schema={"type": "string", "minLength": 8}')
        .replace('async def hallo_world(*, configuration:', 'async def hallo_world(*, recipient: str, configuration:')
        .replace('-> str:', '-> str | ToolFailure:')
        .replace('return "Hallo, world!"', 'from local_greeting import greet\n    return ToolFailure(code="conflict") if recipient == "conflict" else greet(recipient)')
        .replace('"enum": ["ready", "offline"]}},', '"enum": ["ready", "offline"]}, "language": {"type": "string"}},')
    )
    added_tool = source[source.index("@connector.tool("):].replace(_OPERATION, _ADDED)
    revised += "\n\n" + added_tool
    files = {
        "local_greeting.py": (
            "from pathlib import Path\n"
            "def greet(recipient: str) -> str:\n"
            '    return Path("/bundle/message.txt").read_text() + ", " + recipient + "!"\n'
        ),
        "message.txt": "Hej",
    }
    selected = await editor.call_tool(SAVE, {
        "draft_id": original["draft_id"], "expected_revision_id": original["revision_id"], "source": revised,
        "files": files,
    })
    assert selected.structured_content is not None
    candidate_id = selected.structured_content["revision_id"]
    advanced = await editor.call_tool(SAVE, {
        "draft_id": original["draft_id"], "expected_revision_id": candidate_id, "source": revised,
        "files": {**files, "message.txt": "Bonjour"},
    })
    assert advanced.structured_content is not None
    head_id = advanced.structured_content["revision_id"]
    assert head_id != candidate_id
    for revision_id in (head_id, candidate_id):
        report = await editor.call_tool(VALIDATE, {"draft_id": original["draft_id"], "revision_id": revision_id})
        assert report.structured_content is not None
        assert report.structured_content["revision_id"] == revision_id
        assert report.structured_content["status"] == "valid"
    return candidate_id, head_id


def _review_exact_candidate(
    api: httpx2.Client, editor_api: httpx2.Client, endpoint: str, original_id: str, candidate_id: str, head_id: str,
) -> dict[str, str]:
    status = editor_api.get(f"{endpoint}/revision/status")
    assert status.headers["Cache-Control"] == "no-store"
    assert checked(status) == {
        "active_revision_id": original_id, "candidate_revision_id": head_id,
        "published": True, "authoring_enabled": True,
    }
    pair = {"candidate_revision_id": candidate_id, "expected_active_revision_id": original_id}
    review = checked(editor_api.post(f"{endpoint}/revision/inspect", json=pair))
    assert (review["active_revision_id"], review["candidate_revision_id"]) == (original_id, candidate_id)
    assert review["blockers"] == []
    assert review["configuration"] == {"schema_changed": True, "saved_configuration": "retained"}
    assert review["tools"]["added"] == [_ADDED]
    changed, = review["tools"]["changed"]
    assert changed["operation_name"] == _OPERATION
    assert [field["field"] for field in changed["fields"]] == ["description", "input_schema", "output_schema"]
    assert checked(api.get(f"{endpoint}/revision")) == {"active_revision_id": original_id}
    return pair


async def _submit_connector(
    api: httpx2.Client, tls: ssl.SSLContext, admin_url: str, admin_token: str, source: str,
) -> tuple[dict[str, str], dict[str, Any]]:
    token = _issue_proxy_token(tls, admin_url, admin_token)
    async with mcp_client(admin_url, token) as author:
        set_sdk_authoring(api, True)
        try:
            created = await author.call_tool(CREATE, {"source": source})
            assert created.structured_content is not None
            revision = {key: created.structured_content[key] for key in ("draft_id", "revision_id")}
            submitted = await author.call_tool(SUBMIT, revision)
            assert submitted.structured_content is not None
            return revision, submitted.structured_content
        finally:
            set_sdk_authoring(api, False)


@pytest.mark.asyncio
async def test_apply_refreshes_an_existing_consumer(runtime_endpoints: RuntimeEndpoints, exposure: Exposure) -> None:
    member_token = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_token:
        pytest.skip("Requires the runner's signed identity phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    admin_url, public_url = runtime_endpoints.admin_mcp_url, os.environ["UMBOD_TEST_MCP_B_URL"]
    admin_token, editor_token = runtime_endpoints.bearer_token, os.environ["UMBOD_TEST_BEARER_TOKEN_B"]
    source = (FIXTURE_DIRECTORY / "hallo_world.py").read_text(encoding="utf-8")
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url, headers={"Authorization": f"Bearer {admin_token}"}, timeout=30) as api,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers={"Authorization": f"Bearer {editor_token}"}, timeout=30) as editor_api,
    ):
        original, submitted = await _submit_connector(api, tls, admin_url, admin_token, source)
        connector_id = str(managed_id_from_permission_id(submitted["connector_id"]))
        author_token, draft_token, consumer_token, ungranted_token = await _proxy_tokens(
            tls, (admin_url, admin_token), (admin_url, editor_token),
            (public_url, admin_token), (public_url, member_token),
        )
        async with (
            mcp_client(admin_url, author_token) as author,
            mcp_client(admin_url, draft_token) as editor,
            mcp_client(public_url, consumer_token) as setup_consumer,
            mcp_client(public_url, ungranted_token) as ungranted,
        ):
            set_sdk_authoring(api, True)
            try:
                endpoint = f"{CATALOG}/{connector_id}"
                target = group_target(api, "admin")
                try:
                    await _exercise_live_apply(api, target, editor_api, setup_consumer, ungranted, public_url,
                                               consumer_token, connector_id, original, editor, source, exposure)
                    repeated = await author.call_tool(SUBMIT, original)
                    assert repeated.structured_content == submitted
                    assert checked(api.get(f"{endpoint}/configuration"))["display_name"] == "Hallo World revised"
                finally:
                    set_grant(api, target, connector_id, "disabled")
                    checked(api.post(f"{endpoint}/unpublish"))
            finally:
                set_sdk_authoring(api, False)


async def _exercise_live_apply(
    api: httpx2.Client, target: GroupTarget, editor_api: httpx2.Client, setup_consumer: Client[Any], ungranted: Client[Any],
    public_url: str, consumer_token: str, connector_id: str,
    original: dict[str, str], editor: Client[Any], source: str, exposure: Exposure,
) -> None:
    endpoint = f"{CATALOG}/{connector_id}"
    tool_name = sdk_public_tool_name(UUID(connector_id), _OPERATION, _OPERATION)
    configuration = {"mode": "ready"}
    configuration_url = f"{endpoint}/configuration"
    form = checked(api.get(configuration_url))
    prepare_configuration(api, form, {**configuration_changes(form), "configuration": configuration}).save(api)
    checked(api.post(f"{endpoint}/publish"))
    activation = checked(api.patch(f"{endpoint}/capabilities?include=tools", json={"operations": [{
        "operation": "set_capability_activation", "capability_kind": "tool", "capability_key": _OPERATION, "activation_status": "enabled",
    }]}))
    set_grant(api, target, connector_id, "enabled")
    await change_exposure(api, "sdk", connector_id, (target,), "direct", exposure, (setup_consumer, tool_name))
    access = SdkToolAccess(setup_consumer, exposure, connector_id, frozenset({installed_echo(api).tool}))
    await access.wait_for_tool(tool_name, visible=True)
    await access.assert_pinned_result(tool_name)

    candidate_id, head_id = await _save_exact_apply_candidate(editor, original, source)
    await access.assert_pinned_result(tool_name)
    checkpoint = _discovery_checkpoint(api)
    pair = _review_exact_candidate(api, editor_api, endpoint, original["revision_id"], candidate_id, head_id)

    def apply_candidate() -> None:
        switched = checked(editor_api.post(f"{endpoint}/revision/apply", json=pair))
        assert switched == {
            "connector_id": connector_id, "previous_active_revision_id": original["revision_id"],
            "active_revision_id": candidate_id,
        }

    if exposure == "direct":
        await _assert_direct_refresh(public_url, consumer_token, tool_name, ungranted, apply_candidate)
    else:
        apply_candidate()
        await _assert_search_refresh(access, tool_name)
    assert checked(api.get(f"{endpoint}/revision/status")) == {
        "active_revision_id": candidate_id, "candidate_revision_id": head_id,
        "published": True, "authoring_enabled": True,
    }
    stale = api.post(f"{endpoint}/revision/inspect", json=pair)
    assert stale.status_code == 409
    assert stale.json() == {"detail": {"code": "sdk_active_revision_changed"}}
    runtime = checked(api.get(f"{endpoint}/runtime"))
    assert runtime["published"] and runtime["ready"]
    assert checked(api.get(f"{endpoint}/configuration"))["values"] == configuration
    updated_tools = checked(api.get(f"{endpoint}/capabilities?include=tools"))["tools"]
    state_fields = ("name", "activation_status", "invocation_mode", "policy_revision")
    assert [tuple(tool[key] for key in state_fields) for tool in updated_tools if tool["name"] == _OPERATION] == [
        tuple(tool[key] for key in state_fields) for tool in activation["tools"]
    ]
    added, = [tool for tool in updated_tools if tool["name"] == _ADDED]
    assert added["activation_status"] == "disabled"
    scoped_id = f"sdk:{connector_id}"
    events = _discovery_events(api, checkpoint)
    matching = [item["event"] for item in events if item["event"]["subject"] == f"connector:{scoped_id}"]
    assert len(matching) == 1
    assert matching[0]["metadata"] == {"connector_kind": "sdk", "connector_id": scoped_id}
    await _check_added_tool_grant(api, target, access)
    if exposure == "direct":
        asset_change = {"candidate_revision_id": head_id, "expected_active_revision_id": candidate_id}
        review = checked(editor_api.post(f"{endpoint}/revision/inspect", json=asset_change))
        assert review["blockers"] == [] and review["tools"]["changed"] == []
        switched = checked(editor_api.post(f"{endpoint}/revision/apply", json=asset_change))
        assert switched["active_revision_id"] == head_id
        result = await access.call_with_arguments(tool_name, {"recipient": "Umbod"})
        assert result.structured_content == {"result": "Bonjour, Umbod!"}
    else:
        await change_exposure(api, "sdk", connector_id, (target,), exposure, "direct", (setup_consumer, tool_name))


async def _assert_direct_refresh(
    public_url: str, token: str, tool_name: str, ungranted: Client[Any], apply_candidate: Callable[[], None],
) -> None:
    handler = SdkToolChangeNotification()
    transport = StreamableHttpTransport(public_url, headers={"Authorization": f"Bearer {token}"})
    async with Client(transport, message_handler=handler, mode="legacy") as consumer:
        assert transport.get_session_id() is not None
        old = {tool.name: tool for tool in await consumer.list_tools()}[tool_name]
        assert "recipient" not in old.input_schema.get("properties", {})
        handler.received.clear()
        apply_candidate()
        await asyncio.wait_for(handler.received.wait(), timeout=15)
        new = {tool.name: tool for tool in await consumer.list_tools()}[tool_name]
        assert new.input_schema["required"] == ["recipient"]
        assert new.output_schema == business_schema({"type": "string", "minLength": 8})
        result = await consumer.call_tool(tool_name, {"recipient": "Umbod"})
        assert result.structured_content == {"result": "Hej, Umbod!"}
        conflict = await consumer.call_tool(tool_name, {"recipient": "conflict"}, raise_on_error=False)
        assert failure_code(conflict) == "sdk_conflict"
        assert conflict.structured_content is None
        assert any(isinstance(block, TextContent) and "Do not retry automatically" in block.text for block in conflict.content)
        invalid_output = await consumer.call_tool(tool_name, {"recipient": "x"}, raise_on_error=False)
        assert failure_code(invalid_output) == "tool_response_contract_invalid"
        assert invalid_output.meta is not None
        guidance = invalid_output.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["operation_state"] == "completed"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert tool_name not in {tool.name for tool in await ungranted.list_tools()}
        denied = await ungranted.call_tool(tool_name, {"recipient": "Umbod"}, raise_on_error=False)
        assert denied.is_error and not denied.structured_content


async def _assert_search_refresh(access: SdkToolAccess, tool_name: str) -> None:
    async with asyncio.timeout(15):
        while not any(
            match["tool_name"] == tool_name and match["input_schema"].get("required") == ["recipient"]
            for match in await access.search_matches()
        ):
            await asyncio.sleep(0.25)
    result = await access.call_with_arguments(tool_name, {"recipient": "Umbod"})
    assert not result.is_error
    if access.exposure == "code_mode":
        assert result.structured_content is not None
        assert result.structured_content["outcome"] == "success"
        assert result.structured_content["final_value"] == {"result": "Hej, Umbod!"}
        assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == [tool_name]
    else:
        assert result.structured_content == {"result": "Hej, Umbod!"}
        assert any(isinstance(content, TextContent) and content.text == "Hej, Umbod!" for content in result.content)


@pytest.mark.asyncio
async def test_sdk_public_tool_uses_pinned_revision_and_fresh_admission(
    runtime_endpoints: RuntimeEndpoints, exposure: Exposure,
) -> None:
    member_token = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_token:
        pytest.skip("Requires the runner's signed identity phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    admin_token = runtime_endpoints.bearer_token
    other_admin_token = os.environ["UMBOD_TEST_BEARER_TOKEN_B"]
    mcp_url = runtime_endpoints.mcp_url
    admin_mcp_url = runtime_endpoints.admin_mcp_url
    source = (FIXTURE_DIRECTORY / "hallo_world.py").read_text(encoding="utf-8")
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url, headers={"Authorization": f"Bearer {admin_token}"}, timeout=30) as api,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers={"Authorization": f"Bearer {admin_token}"}, timeout=30) as second_api,
    ):
        revision, submitted = await _submit_connector(api, tls, admin_mcp_url, admin_token, source)
        connector_id = str(managed_id_from_permission_id(submitted["connector_id"]))
        second_url = os.environ["UMBOD_TEST_MCP_B_URL"]
        author_token, editor_token, public_token, member_proxy_token, second_token = await _proxy_tokens(
            tls, (admin_mcp_url, admin_token), (admin_mcp_url, other_admin_token),
            (mcp_url, admin_token), (mcp_url, member_token), (second_url, admin_token),
        )
        async with (
            mcp_client(admin_mcp_url, author_token) as author,
            mcp_client(admin_mcp_url, editor_token) as draft_editor,
            mcp_client(mcp_url, public_token) as public_admin,
            mcp_client(mcp_url, member_proxy_token) as member,
            mcp_client(second_url, second_token) as second_worker,
        ):
            target = group_target(api, "admin")
            direct_tools = frozenset({installed_echo(api).tool})
            admin_tools = SdkToolAccess(public_admin, exposure, connector_id, direct_tools)
            member_tools = SdkToolAccess(member, exposure, connector_id, frozenset())
            second_worker_tools = SdkToolAccess(second_worker, exposure, connector_id, direct_tools)
            endpoint = f"{CATALOG}/{connector_id}"
            tool_name = sdk_public_tool_name(UUID(connector_id), _OPERATION, _OPERATION)

            async def wait_on_both_workers(*, visible: bool) -> None:
                async with asyncio.TaskGroup() as group:
                    primary = group.create_task(admin_tools.wait_for_tool(tool_name, visible=visible))
                    secondary = group.create_task(second_worker_tools.wait_for_tool(tool_name, visible=visible))
                primary.result()
                secondary.result()

            async def wait_for_description(description: str, query: str) -> None:
                async with asyncio.TaskGroup() as group:
                    primary = group.create_task(admin_tools.wait_for_capability_description(description, query))
                    secondary = group.create_task(second_worker_tools.wait_for_capability_description(description, query))
                primary.result()
                secondary.result()

            description_url = f"{endpoint}/capabilities?include=description"
            description = checked(second_api.get(description_url))["description"]
            assert description["base_description"] == _BASE_CAPABILITY_DESCRIPTION
            assert description["override"] == {"state": "system", "revision": 0}
            initial = checked(api.get(f"{endpoint}/runtime"))
            assert initial["supported"] is True
            assert initial["published"] is False
            assert initial["tools"][0]["enabled"] is False
            assert initial["diagnostic"] == "not_configured"
            assert checked(api.post(f"{endpoint}/configuration/validations", json={"configuration": {}}))["valid"] is True
            configuration_url = f"{endpoint}/configuration"
            form = checked(second_api.get(configuration_url))
            assert form["configured"] is False
            assert checked(second_api.get(f"{endpoint}/runtime")) == initial
            try:
                prepare_configuration(api, form, {**configuration_changes(form), "configuration": {}}).save(api)
                set_grant(api, target, connector_id, "enabled")
                direct = SdkToolAccess(public_admin, "direct", connector_id, direct_tools)
                await direct.wait_for_tool(tool_name, visible=False)
                await direct.assert_denied(tool_name)

                publication = checked(api.post(f"{endpoint}/publish"))
                assert publication == {"connector_id": connector_id, "publication_status": "published"}
                published = checked(api.get(f"{endpoint}/runtime"))
                assert published["published"] is True
                assert published["ready"] is True
                assert published["tools"][0]["enabled"] is False
                await direct.assert_denied(tool_name)
                activation = f"{endpoint}/capabilities?include=tools"
                def set_activation(status: Literal["enabled", "disabled"]) -> None:
                    checked(api.patch(activation, json={"operations": [{
                        "operation": "set_capability_activation", "capability_kind": "tool",
                        "capability_key": _OPERATION, "activation_status": status,
                    }]}))

                set_activation("enabled")
                armed = checked(api.get(f"{endpoint}/runtime"))
                assert armed["published"] and armed["ready"] and armed["tools"][0]["enabled"]
                assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                workers = ((public_admin, tool_name), (second_worker, tool_name))
                await change_exposure(api, "sdk", connector_id, (target,), "direct", exposure, *workers)
                await wait_on_both_workers(visible=True)
                await second_worker_tools.assert_pinned_result(tool_name)

                set_sdk_authoring(api, True)
                try:
                    later_source = source.replace("Hallo, world!", "Draft head must never run").replace('== "ready"', '== "offline"')
                    advanced = await draft_editor.call_tool(SAVE, {
                        "draft_id": revision["draft_id"], "expected_revision_id": revision["revision_id"],
                        "source": later_source,
                    })
                    assert advanced.structured_content is not None
                    new_revision = advanced.structured_content["revision_id"]
                    assert new_revision != revision["revision_id"]
                    new_revision_arguments = {"draft_id": revision["draft_id"], "revision_id": new_revision}
                    validation = await draft_editor.call_tool(VALIDATE, new_revision_arguments)
                    assert validation.structured_content is not None
                    assert validation.structured_content["revision_id"] == new_revision
                    assert validation.structured_content["status"] == "valid"
                    rejected_submission = await draft_editor.call_tool(SUBMIT, new_revision_arguments, raise_on_error=False)
                    assert failure_code(rejected_submission) == "sdk_submission_conflict"
                    head = await author.call_tool(READ, {"draft_id": revision["draft_id"]})
                    assert head.structured_content is not None
                    assert head.structured_content["head_revision_id"] == new_revision
                    assert head.structured_content["source"] == later_source
                    assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                    await second_worker_tools.assert_pinned_result(tool_name)
                finally:
                    set_sdk_authoring(api, False)

                def set_mode(mode: Literal["ask", "direct"], revision: int) -> None:
                    response = checked(api.patch(activation, json={"operations": [{
                        "operation": "set_capability_invocation_policy", "capability_kind": "tool", "capability_key": _OPERATION, "mode": mode, "expected_revision": revision,
                    }]}))
                    assert [(tool["name"], tool["activation_status"], tool["invocation_mode"], tool["policy_revision"])
                            for tool in response["tools"]] == [(_OPERATION, "enabled", mode, revision + 1)]
                    assert checked(second_api.get(activation))["tools"] == response["tools"]

                set_mode("ask", 0)
                if exposure == "code_mode":
                    await second_worker_tools.assert_denied(tool_name)
                set_mode("direct", 1)
                await second_worker_tools.assert_pinned_result(tool_name)
                armed = checked(second_api.get(f"{endpoint}/runtime"))
                await member_tools.wait_for_tool(tool_name, visible=False)
                await member_tools.assert_denied(tool_name)

                override = checked(api.patch(description_url, json={"operations": [{
                    "operation": "set_capability_description", "description": _OVERRIDE_CAPABILITY_DESCRIPTION, "expected_revision": 0,
                }]}))["description"]
                assert override["effective_description"] == _OVERRIDE_CAPABILITY_DESCRIPTION
                if exposure == "direct":
                    listed = {tool.name: tool for tool in await second_worker.list_tools()}
                    assert listed[tool_name].description == "Return a greeting."
                else:
                    await wait_for_description(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika")
                    assert await member_tools.capability_description_visibility(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika") == (False, False)
                restored = checked(second_api.patch(description_url, json={"operations": [{"operation": "use_system_capability_description", "expected_revision": 1}]}))["description"]
                assert restored["effective_description"] == _BASE_CAPABILITY_DESCRIPTION
                if exposure != "direct":
                    await wait_for_description(_BASE_CAPABILITY_DESCRIPTION, "caller")
                    assert await second_worker_tools.capability_description_visibility(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika") == (False, False)

                proposal = {"configuration": {"mode": "offline"}}
                rejected = checked(api.post(f"{endpoint}/configuration/validations", json=proposal))
                assert rejected["valid"] is False
                assert rejected["field_messages"] == {"mode": "Choose the active mode."}
                assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                await second_worker_tools.assert_pinned_result(tool_name)

                saved = checked(second_api.get(configuration_url))
                refused = prepare_configuration(api, saved, {**configuration_changes(saved), **proposal}).approve(api)
                assert refused["status"] == "invalid" and refused["mutation"] == "not_started"
                assert checked(second_api.get(configuration_url)) == saved
                assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                await second_worker_tools.assert_pinned_result(tool_name)

                set_activation("disabled")
                await second_worker_tools.assert_denied(tool_name)
                await wait_on_both_workers(visible=False)
                set_activation("enabled")
                await admin_tools.wait_for_tool(tool_name, visible=True)

                checked(api.post(f"{endpoint}/unpublish"))
                await second_worker_tools.assert_denied(tool_name)
                await wait_on_both_workers(visible=False)
                checked(api.post(f"{endpoint}/publish"))
                republished = checked(api.get(f"{endpoint}/runtime"))
                assert republished["tools"][0]["enabled"] is True
                await wait_on_both_workers(visible=True)

                rejected = target.request_connectors(api, {
                    "connectors": [{"connector_id": submitted["connector_id"], "permission_status": "enabled"}],
                    "capabilities": [{
                        "connector_id": submitted["connector_id"], "capability_kind": "tool",
                        "capability_key": _OPERATION, "permission_status": "disabled",
                    }],
                })
                assert checked(rejected, 422) == {"detail": {"code": "unsupported_resource_kind"}}
                await admin_tools.assert_pinned_result(tool_name)
                blocked = prepare_deletion(api, "sdk", submitted["connector_id"])
                assert checked(blocked, 409)["detail"]["code"] == "connector_has_grants"
                await second_worker_tools.assert_pinned_result(tool_name)
                set_grant(api, target, connector_id, "disabled")
                await second_worker_tools.assert_denied(tool_name)
                await wait_on_both_workers(visible=False)
                if exposure != "direct":
                    set_grant(api, target, connector_id, "enabled")
                    await wait_on_both_workers(visible=True)
                    await change_exposure(second_api, "sdk", connector_id, (target,), exposure, "direct", *workers)
                    await direct.assert_pinned_result(tool_name)
            finally:
                set_grant(api, target, connector_id, "disabled")
                checkpoint = _discovery_checkpoint(second_api)
                pending = prepare_deletion(second_api, "sdk", submitted["connector_id"])
                approve_deletion(api, pending, "sdk", submitted["connector_id"])

            assert second_api.get(f"{endpoint}/configuration").status_code == 404
            assert any(
                event["event"]["metadata"] == {"connector_kind": "sdk", "connector_id": f"sdk:{connector_id}"}
                for event in _discovery_events(second_api, checkpoint)
            )
