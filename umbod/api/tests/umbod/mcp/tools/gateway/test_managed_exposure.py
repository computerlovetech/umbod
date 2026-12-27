import pytest
from fastmcp.exceptions import ToolError

from tests.support import sdk_provider as harness
from tests.support.connector_permissions import permission_grants
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.tool_exposure import Exposure, ProviderExposure


pytestmark = pytest.mark.asyncio


async def test_deferred_discovery_preserves_scope_schema_and_executable_name(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="deferred") as session:
        tools = {tool.name: tool for tool in await session.client.list_tools()}
        assert session.public_name("hallo_world") not in tools
        assert "execute_code" not in tools
        search = tools["search_tools"]
        assert "Search connector tools currently accessible to the authenticated user." in search.description
        assert "Greeting: Authored greeting handbook (1 operations)" in search.description
        assert search.input_schema["required"] == ["query"]
        assert search.input_schema["properties"]["connector_ids"] == {
            "default": [],
            "description": "Optional connector IDs from the capability manifest used to narrow search results.",
            "items": {"type": "string"},
            "type": "array",
        }
        assert set(tools["execute_tool"].input_schema["required"]) == {"tool_name", "arguments"}
        query = {"query": "hallo"}
        search_result = await session.client.call_tool("search_tools", query)
        scoped = await session.client.call_tool("search_tools", {**query, "connector_ids": [session.permission_id]})
        unknown = await session.client.call_tool("search_tools", {**query, "connector_ids": ["unknown"]})
        assert unknown.structured_content == {"matches": []}
        assert scoped.structured_content == search_result.structured_content
        match, = scoped.structured_content["matches"]
        assert set(match) == {
            "tool_name", "description", "connector_id", "operation_name", "input_schema", "output_schema", "executors", "relevance_score",
        }
        assert match["input_schema"] == harness.SCHEMA
        assert match["connector_id"] == session.permission_id
        assert match["executors"] == ["execute_tool"]
        assert match["tool_name"] == session.public_name("hallo_world")
        result = await session.client.call_tool("execute_tool", {"tool_name": match["tool_name"], "arguments": {}})
        assert result.structured_content == {"result": "Hallo, world!"}


async def test_code_mode_instructions_require_discovery_and_input_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        tools = await session.client.list_tools()
        descriptions = {tool.name: tool.description for tool in tools}
        assert [t.name for t in tools].count("search_tools") == 1
        assert session.public_name("hallo_world") not in descriptions
        assert "execute_tool" not in descriptions
        assert "whenever a request may require an external service" in descriptions["search_tools"]
        assert "Search by the user's goal and domain" in descriptions["search_tools"]
        assert "Before writing code, use search_tools" in descriptions["execute_code"]
        assert "follow each input_schema" in descriptions["execute_code"]


@pytest.mark.parametrize(("arguments", "reason"), [
    ({"query": ""}, "string_too_short"),
    ({"query": "read", "limit": 0}, "greater_than_equal"),
    ({"query": "read", "limit": -1}, "greater_than_equal"),
    ({"query": "read", "limit": 51}, "less_than_equal"),
])
async def test_search_rejects_invalid_input(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, object], reason: str,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure="deferred") as session:
        with pytest.raises(ToolError, match=reason):
            await session.client.call_tool("search_tools", arguments)
        assert not session.guest.prepared_sources


@pytest.mark.parametrize("options,expected", [({}, 5), ({"limit": 3}, 3), ({"limit": 50}, 5)])
async def test_search_honors_result_limit(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, int], expected: int,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure="deferred") as session:
        result = await session.client.call_tool("search_tools", {"query": "Greeting", **options})
        assert len(result.structured_content["matches"]) == expected


async def test_deferred_manifest_and_known_name_are_request_local(monkeypatch: pytest.MonkeyPatch) -> None:
    ungranted = False
    async with harness.session(
        monkeypatch, "exact", exposure="deferred", ungranted_message=lambda: ungranted,
    ) as session:
        for ungranted in (False, True, False):
            listed = {tool.name: tool for tool in await session.client.list_tools()}
            assert {"search_tools", "execute_tool"} <= listed.keys()
            assert ("Authored greeting handbook" in listed["search_tools"].description) == (not ungranted)
            result = await session.client.call_tool("search_tools", {"query": "hallo"})
            assert [m["tool_name"] for m in result.structured_content["matches"]] == (
                [] if ungranted else [session.public_name("hallo_world")]
            )
            request, arguments = harness.tool_call(session, "deferred", "hallo_world", {})
            execution = await session.client.call_tool(request, arguments, raise_on_error=False)
            assert execution.is_error == ungranted
        assert session.guest.invocations == ["hallo_world", "hallo_world"]


@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_indirect_tool_mode_keeps_read_only_capabilities_independently_grantable(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure=exposure, inventory="reads") as session:
        identity = session.permission_id
        grants = await create_group_permission_store(session.database)
        await grants.update_group_permissions(permission_grants(harness.GROUP, (), (
            ConnectorCapabilityRef(identity, "prompt", "hallo_world"),
            ConnectorCapabilityRef(identity, "resource_template", "hello://world/{person}"),
        )))
        await session.refresh_permissions()
        name = session.public_name("hallo_world")
        prompt, = (item for item in await session.client.list_prompts() if item.name == name)
        assert prompt.description == "Greeting prompt"
        uri = f"umbod-managed://{session.connector_id}/hello/world"
        template, = (item for item in await session.client.list_resource_templates() if item.uri_template == uri + "/{person}")
        assert template.description == "Greeting template"
        assert not session.guest.prepared_sources
        assert (await session.client.get_prompt(name)).messages[0].content.text == "Prompt greeting"
        assert (await session.client.read_resource(uri + "/Ada"))[0].text == "hello://world/Ada"
        result = await session.client.call_tool("search_tools", {"query": "hallo"})
        assert result.structured_content == {"matches": []}


async def test_activation_refresh_is_idempotent_and_isolates_same_named_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="deferred", second_provider=True) as session:
        other, = session.other_ids
        operation = "hallo_world"
        name = session.public_name(operation)
        other_name = sdk_public_tool_name(other, "greeting", operation)
        grants = await create_group_permission_store(session.database)
        await grants.update_group_permissions(permission_grants(
            harness.GROUP, (), tuple(
                ConnectorCapabilityRef(identity, "tool", operation)
                for identity in (session.permission_id, sdk_permission_id(other))
            ),
        ))
        await session.refresh_permissions()
        activation = await create_capability_activation_store(session.database)
        for enabled in (True, False, False, True, True):
            await activation.set_status(
                CapabilityRef("sdk", session.permission_id, "tool", operation),
                ActivationStatus.ENABLED if enabled else ActivationStatus.DISABLED,
            )
            await session.server.managed_sdk_provider.reconcile()
            result = await session.client.call_tool("search_tools", {"query": "hallo"})
            assert sorted(m["tool_name"] for m in result.structured_content["matches"]) == (
                sorted([name, other_name]) if enabled else [other_name]
            )
            execution = await session.client.call_tool(
                "execute_tool", {"tool_name": name, "arguments": {}}, raise_on_error=False,
            )
            assert execution.is_error == (not enabled)
        assert session.guest.invocations == [operation] * 3
        events = await DatabaseEventStream(session.database).list_after(0, 100)
        changes = [
            entry for entry in events if entry.event.event_type == "connector.capability_activation.changed"
            and entry.event.metadata["connector_id"] == session.permission_id
            and entry.event.metadata["capability_key"] == operation
        ]
        assert len(changes) == 3
        assert all(entry.event.metadata == {
            "connector_kind": "sdk", "connector_id": session.permission_id,
            "capability_kind": "tool", "capability_key": operation,
        } for entry in changes)


async def test_overlapping_grants_allow_only_the_winning_route_per_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    groups = ("direct", "deferred", "code")
    async with harness.session(monkeypatch, "exact", member_groups=groups, second_provider=True) as session:
        other, = session.other_ids
        other_name = sdk_public_tool_name(other, "greeting", "hallo_world")
        other_identity = sdk_permission_id(other)
        operations = ("hallo_world", "sibling", "read-item")
        grants = await create_group_permission_store(session.database)
        for count, group in enumerate(groups, start=1):
            await grants.update_group_permissions(permission_grants(
                group, (), (
                    *(ConnectorCapabilityRef(session.permission_id, "tool", op) for op in operations[:count]),
                    ConnectorCapabilityRef(other_identity, "tool", "hallo_world"),
                ),
            ))
        await session.refresh_permissions()
        key = f"connector:{session.permission_id}"
        policy = ProviderExposure(mode="direct", groups={
            "deferred": Exposure(mode="deferred"), "code": Exposure(mode="code_mode"),
        })
        policies = {
            key: policy,
            f"connector:{other_identity}": ProviderExposure(mode="direct", groups={
                group: Exposure(mode="deferred") for group in groups
            }),
        }
        await seed_provider_exposure(session.database, policies)
        session.server.tool_exposure_runtime.replace_exposure(policies)
        direct, deferred, code = map(session.public_name, operations)
        listed = {tool.name for tool in await session.client.list_tools()}
        assert {direct, "search_tools", "execute_code", "execute_tool"} <= listed
        assert not {deferred, code, other_name} & listed
        search = await session.client.call_tool("search_tools", {"query": "Greeting"})
        assert {m["tool_name"]: m["executors"] for m in search.structured_content["matches"]} == {
            deferred: ["execute_tool"], code: ["execute_code"], other_name: ["execute_tool"],
        }
        for name in (direct, code):
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        for operation in operations[:2]:
            assert (await session.execute_code(f"{session.code_name(operation)}()"))["outcome"] == "failure"
        for name in (deferred, code, other_name):
            assert (await session.client.call_tool(name, {}, raise_on_error=False)).is_error
        assert not session.guest.invocations
        direct_result = await session.client.call_tool(direct, {})
        deferred_result = await session.client.call_tool("execute_tool", {"tool_name": deferred, "arguments": {}})
        assert direct_result.structured_content == deferred_result.structured_content == {"result": "Hallo, world!"}
        program = f"{session.code_name('read-item')}(**{{'item-value': 'ok'}})"
        assert (await session.execute_code(program))["outcome"] == "success"
        other_result = await session.client.call_tool("execute_tool", {"tool_name": other_name, "arguments": {}})
        assert other_result.structured_content == direct_result.structured_content
        assert session.guest.invocations == [*operations, "hallo_world"]
