import asyncio
import json
from uuid import uuid4

import pytest
import pytest_asyncio
from fastmcp import Client
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import TypeAdapter

from umbod.core.filesystem.models import InputName
from umbod.core.filesystem.namespace import valid_name

from umbod.core.callers import AuthenticationProvenance
from umbod.mcp.tools.registration import ObservedFunctionTool
from tests.support.fastmcp_applications import FastMcpTestApplicationFactory
from .conftest import (
    BROWSING, DELETION, SHARING, UPDATE, UPLOAD, UPLOAD_SESSIONS, FilesystemMcp, FilesystemState, caller_snapshot,
    create_filesystem_server, open_filesystem_state,
)

METADATA = {"content_type": {}, "attributes": {}}
CREATE = "create_filesystem_file"


async def root_id(client: Client) -> str:
    result = await client.call_tool("filesystem_browse", {"operation": "home"})
    return str(result.structured_content["result"]["node"]["id"])


@pytest.mark.asyncio
async def test_observed_tools_publish_safe_schemas(filesystem_invocation_mcp: FilesystemMcp) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        await client.call_tool(CREATE, {"parent_id": await root_id(client), "name": "schema-witness", "metadata": METADATA})
    tools = await filesystem_invocation_mcp.server.list_tools()
    assert len(tools) == 13
    assert all(isinstance(tool, ObservedFunctionTool) for tool in tools)
    async with Client(filesystem_invocation_mcp.server) as client:
        descriptors = {tool.name: tool for tool in await client.list_tools()}
    assert set(descriptors) == {
        "filesystem_browse", "get_filesystem_node", "list_filesystem_children",
        "create_filesystem_file", "create_filesystem_directory", "filesystem_upload", "filesystem_delete_file",
        "update_filesystem_node", "filesystem_replace_content",
        "filesystem_begin_upload", "filesystem_complete_upload", "filesystem_share", "filesystem_search_sharing_recipients",
    }
    assert "Provide at least one of name, parent_id or metadata" in descriptors["update_filesystem_node"].description
    get_node = descriptors["get_filesystem_node"]
    for instruction in ("sensitive", "GET", "without credentials", "expires_at", "five minutes", "get_filesystem_node again"):
        assert instruction in get_node.description
    assert "download" not in get_node.output_schema["required"]
    assert {
        name for name, tool in descriptors.items() if '"download"' in json.dumps(tool.output_schema)
    } == {"get_filesystem_node"}
    replacement = descriptors["filesystem_replace_content"]
    assert set(replacement.input_schema["required"]) == {"node_id", "expected_revision", "content"}
    assert replacement.annotations.destructive_hint
    for instruction in ("complete contents", "UTF-8", "base64", "empties the file", "10 MiB", "stale revision"):
        assert instruction in replacement.description
    deletion_description = descriptors["filesystem_delete_file"].description
    assert "By default it also requires explicit human confirmation" in deletion_description
    assert "new direct calls" in deletion_description
    assert "Any pending approval must still be completed explicitly" in deletion_description
    schema = descriptors[CREATE].input_schema
    assert set(schema["properties"]) == {"parent_id", "name", "metadata"}
    assert set(schema["required"]) == {"parent_id", "name", "metadata"}
    assert schema["properties"]["parent_id"]["format"] == "uuid"
    for name, tool in descriptors.items():
        Draft202012Validator.check_schema(tool.input_schema)
        Draft202012Validator.check_schema(tool.output_schema)
        mutation = name.startswith("create_") or name in {
            "filesystem_browse", "filesystem_upload", "filesystem_delete_file", "filesystem_share", "update_filesystem_node", "filesystem_replace_content",
            "filesystem_begin_upload", "filesystem_complete_upload",
        }
        assert tool.annotations.read_only_hint == (not mutation)
        assert tool.annotations.idempotent_hint == (not mutation or name in {"filesystem_browse", "filesystem_share", "filesystem_complete_upload"})
    assert "content" not in descriptors[CREATE].output_schema["properties"]
    assert "owner" not in descriptors[CREATE].output_schema["properties"]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def full_inventory_json() -> str:
    async with open_filesystem_state() as state:
        full = create_filesystem_server(state, filtered=False)
        return json.dumps({
            tool.name: tool.to_mcp_tool().model_dump(mode="json")
            for tool in await full.server.local_provider.list_tools()
        })


@pytest.mark.asyncio
@pytest.mark.parametrize("factory,names", [
    (BROWSING, {"filesystem_browse"}),
    (DELETION, {"filesystem_delete_file"}),
    (UPLOAD, {"filesystem_browse", "filesystem_upload"}),
    (UPLOAD_SESSIONS, {"filesystem_begin_upload", "filesystem_complete_upload"}),
    (UPDATE, {"update_filesystem_node"}),
    (SHARING, {"filesystem_search_sharing_recipients", "filesystem_share"}),
])
async def test_focused_tools_match_full_registration_and_own_their_schemas(
    filesystem_state: FilesystemState, factory: FastMcpTestApplicationFactory[FilesystemState], names: set[str],
    full_inventory_json: str,
) -> None:
    first = create_filesystem_server(filesystem_state, filtered=False, focused=factory)
    second = create_filesystem_server(filesystem_state, filtered=False, focused=factory)
    inventory = json.loads(full_inventory_json)
    expected = {name: schema for name, schema in inventory.items() if name in names}
    assert set(expected) == names
    first_tools = await first.server.local_provider.list_tools()
    assert {tool.name: tool.to_mcp_tool().model_dump(mode="json") for tool in first_tools} == expected
    for tool in first_tools:
        assert tool.output_schema is not None
        for schema in (tool.parameters, tool.output_schema):
            nested = next(value for value in schema.values() if isinstance(value, (dict, list)) and value)
            nested.clear()
    later = create_filesystem_server(filesystem_state, filtered=False, focused=factory)
    for application in (second, later):
        tools = await application.server.local_provider.list_tools()
        assert {tool.name: tool.to_mcp_tool().model_dump(mode="json") for tool in tools} == expected


@pytest.mark.asyncio
async def test_full_registration_rejects_private_arguments_before_caller_capture(
    filesystem_invocation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    cases = (
        ("filesystem_browse", "filesystem_invalid_browse"),
        ("filesystem_delete_file", "filesystem_invalid_delete"),
        ("filesystem_upload", "filesystem_invalid_upload"),
        ("filesystem_begin_upload", "filesystem_invalid_upload"),
        ("filesystem_complete_upload", "filesystem_invalid_upload"),
        ("update_filesystem_node", "filesystem_invalid_update"),
        ("filesystem_search_sharing_recipients", "filesystem_invalid_sharing"),
        ("filesystem_share", "filesystem_invalid_sharing"),
    )
    async with Client(filesystem_invocation_mcp.server) as client:
        for name, code in cases:
            with subtests.test(tool=name):
                captures = filesystem_invocation_mcp.callers.count
                result = await client.call_tool(name, {"owner": "private-authority"}, raise_on_error=False)
                assert result.is_error
                assert result.content[0].text.startswith(code + ":")
                assert result.structured_content is None
                assert "private-authority" not in repr((result.content, result.meta))
                assert filesystem_invocation_mcp.callers.count == captures


@pytest.mark.asyncio
async def test_focused_servers_keep_callers_and_home_directories_separate() -> None:
    async with open_filesystem_state() as left, open_filesystem_state() as right:
        first = create_filesystem_server(left, filtered=False, focused=BROWSING)
        second = create_filesystem_server(right, filtered=False, focused=BROWSING)
        async with Client(first.server) as one, Client(second.server) as two:
            home = await root_id(one)
            assert left.callers.count == 1
            assert right.callers.count == 0
            assert await root_id(two) != home
            assert await root_id(one) == home
        assert left.callers.count == 2
        assert right.callers.count == 1


@pytest.mark.asyncio
async def test_registrations_own_their_nested_schema_data(filesystem_state: FilesystemState) -> None:
    first = create_filesystem_server(filesystem_state, filtered=False).server
    second = create_filesystem_server(filesystem_state, filtered=False).server
    tools = {tool.name: tool for tool in await first.local_provider.list_tools()}
    expected = {name: tool.to_mcp_tool().model_dump(mode="json") for name, tool in tools.items()}

    browse = tools["filesystem_browse"]
    browse_output = browse.output_schema
    node_output = tools["get_filesystem_node"].output_schema
    children_output = tools["list_filesystem_children"].output_schema
    assert browse_output is not None and node_output is not None and children_output is not None
    browse.parameters["properties"]["target"].clear()
    browse_output["oneOf"][0].clear()
    node_output["properties"]["id"].clear()
    children_output["properties"]["nodes"].clear()

    later = create_filesystem_server(filesystem_state, filtered=False).server
    for server in (second, later):
        assert {
            tool.name: tool.to_mcp_tool().model_dump(mode="json")
            for tool in await server.local_provider.list_tools()
        } == expected


@pytest.mark.asyncio
async def test_discovery_schemas_validate_filesystem_argument_shapes(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    identifier = str(uuid4())
    base = {"parent_id": identifier, "name": "report.txt", "metadata": METADATA}
    async with Client(filesystem_invocation_mcp.server) as client:
        await client.call_tool(CREATE, {**base, "parent_id": await root_id(client)})
    async with Client(filesystem_invocation_mcp.server) as client:
        schemas = {tool.name: tool.input_schema for tool in await client.list_tools()}
    valid = {
        "get_filesystem_node": [{"node_id": identifier}],
        "list_filesystem_children": [{"parent_id": identifier}],
        "create_filesystem_file": [base],
        "create_filesystem_directory": [base, {**base, "inheritance": "inherit"}, {**base, "inheritance": "independent"}],
        "filesystem_upload": [
            {**base, "content": {"encoding": "utf-8", "text": ""}},
            {**base, "content": {"encoding": "base64", "data": "YQ=="}},
        ],
        "filesystem_replace_content": [
            {"node_id": identifier, "expected_revision": 1, "content": {"encoding": "utf-8", "text": ""}},
            {"node_id": identifier, "expected_revision": 2, "content": {"encoding": "base64", "data": "YQ=="}},
        ],
        "filesystem_begin_upload": [{**base, "size_bytes": 0}],
        "filesystem_complete_upload": [{"upload_id": identifier}],
        "filesystem_delete_file": [{"node_id": identifier, "expected_revision": 1}],
        "update_filesystem_node": [
            {"node_id": identifier, "expected_revision": 1, **change}
            for change in ({"name": "renamed"}, {"parent_id": identifier},
                           {"metadata": {"content_type": {}}},
                           {"metadata": {"attributes": {"description": ""}}})
        ],
        "filesystem_browse": [
            {"operation": operation, "target": target}
            for operation in ("ls", "tree", "stat")
            for target in ({"type": "root"}, {"type": "path", "path": "/a//b/"},
                           {"type": "node", "node_id": identifier})
        ] + [{"operation": "home"}, {"operation": "namespaces"}, {"operation": "shared_with_me"}],
        "filesystem_search_sharing_recipients": [{"node_id": identifier, "query": " Alice "}],
        "filesystem_share": [
            {"node_id": identifier, "recipient": {"type": kind, key: identifier},
             "permissions": ["read"]}
            for kind, key in (("group", "group_id"), ("user", "user_id"))
        ] + [{
            "node_id": identifier, "recipient": {"type": "managed", "target": {"kind": "service", "target_id": "a" * 32}},
            "permissions": ["discover", "read", "write", "delete", "share"],
        }],
    }
    directory = schemas["create_filesystem_directory"]
    assert directory["properties"]["inheritance"]["default"] == "inherit"
    for mode in (None, "unknown"):
        assert not Draft202012Validator(directory).is_valid({**base, "inheritance": mode})
    assert set(valid) == set(schemas)
    for name, arguments in valid.items():
        validator = Draft202012Validator(schemas[name], format_checker=FormatChecker())
        for argument in arguments:
            validator.validate(argument)
    for name in ("create_filesystem_file", "create_filesystem_directory",
                 "filesystem_upload", "filesystem_begin_upload"):
        validator = Draft202012Validator(schemas[name], format_checker=FormatChecker())
        argument = valid[name][0]
        for invalid_name in ("", ".", "..", "a/b", "a\\b", "a\x00b"):
            assert not validator.is_valid({**argument, "name": invalid_name}), (name, invalid_name)
        assert not validator.is_valid({**argument, "parent_id": "not-a-uuid"})
        assert not validator.is_valid({**argument, "metadata": {"content_type": {"value": "text/plain"}, "attributes": {}}})
    assert "anyOf" not in schemas["update_filesystem_node"]
    assert {"name", "parent_id", "metadata"} <= schemas["update_filesystem_node"]["properties"].keys()
    update = Draft202012Validator(schemas["update_filesystem_node"])
    for change in ({}, {"metadata": {}}, {"metadata": {"attributes": {}}}, {"name": ""}):
        assert not update.is_valid({"node_id": identifier, "expected_revision": 1, **change})
    browse = Draft202012Validator(schemas["filesystem_browse"], format_checker=FormatChecker())
    for argument in (
        {"operation": "home", "target": {"type": "root"}},
        {"operation": "stat"},
        {"operation": "stat", "target": {"type": "node", "node_id": "bad"}},
        {"operation": "ls", "target": {"type": "root"}, "max_entries": 0},
        {"operation": "ls", "target": {"type": "root"}, "max_entries": 1001},
        {"operation": "tree", "target": {"type": "root"}, "depth": 17},
        {"operation": "stat", "target": {"type": "path", "path": "relative"}},
    ):
        assert not browse.is_valid(argument)
    upload = Draft202012Validator(schemas["filesystem_upload"])
    for content in ({"encoding": "utf-8", "data": "wrong"},
                    {"encoding": "base64", "text": "wrong"},
                    {"encoding": "other", "text": ""}):
        assert not upload.is_valid({**base, "content": content})
    begin = Draft202012Validator(schemas["filesystem_begin_upload"])
    assert not begin.is_valid({**base, "size_bytes": -1})


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "a\x00b", "\ud800", "a", ".hidden", "é", ".\n", "..\n", "a\nb"])
def test_input_name_annotation_preserves_domain_validation(name: str) -> None:
    assert TypeAdapter(InputName).validate_python(name) == name
    schema = TypeAdapter(InputName).json_schema()
    if name != "\ud800":
        assert Draft202012Validator(schema).is_valid(name) == valid_name(name)
    assert "UTF-8" in schema["description"]


@pytest.mark.asyncio
async def test_bootstrap_group_can_create_private_nodes_and_filter_children(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        created = await client.call_tool(CREATE, {"parent_id": root, "name": "private", "metadata": METADATA})
        child_id = str(created.data.id)
        assert created.data.name == "private"
        assert (await client.call_tool("get_filesystem_node", {"node_id": child_id})).data.id == created.data.id
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            "bob", "https://issuer", ("writers",), AuthenticationProvenance.UPSTREAM_VERIFIED
        ))
        listed = await client.call_tool("list_filesystem_children", {"parent_id": root}, raise_on_error=False)
        assert listed.is_error
        denied = await client.call_tool("get_filesystem_node", {"node_id": child_id}, raise_on_error=False)
        missing = await client.call_tool("get_filesystem_node", {"node_id": str(uuid4())}, raise_on_error=False)
        assert denied.content[:1] == missing.content[:1]
        assert denied.meta["computerlove.tech/umbod"]["guidance"] == missing.meta["computerlove.tech/umbod"]["guidance"]
        assert "filesystem_permission_denied" in denied.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["create_filesystem_file", "create_filesystem_directory"])
async def test_creation_is_observed_and_projects_no_storage_keys(
    filesystem_invocation_mcp: FilesystemMcp, tool: str,
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        result = await client.call_tool(tool, {"parent_id": root, "name": "empty", "metadata": METADATA})
        payload = dict(result.structured_content)
        if tool == "create_filesystem_directory":
            assert payload.pop("inheritance") == "inherit"
        assert set(payload) == {
            "id", "parent_id", "name", "kind", "metadata", "created_at", "updated_at", "revision", "sharing", "permissions", "visible_to", "view_url"
        }
    assert any(sample.labels["tool_name"] == tool and sample.labels["outcome"] == "success"
               for sample in filesystem_invocation_mcp.metrics.metric_samples())


@pytest.mark.asyncio
@pytest.mark.parametrize("provenance", [
    AuthenticationProvenance.LOCAL_TEST, AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
    AuthenticationProvenance.LOCAL_SIMULATION, AuthenticationProvenance.LOCAL_SEMANTIC,
])
async def test_nonverified_callers_remain_denied(
    filesystem_invocation_mcp: FilesystemMcp, provenance: AuthenticationProvenance,
) -> None:
    filesystem_invocation_mcp.callers.current.set(caller_snapshot("alice", "https://issuer", ("writers",), provenance))
    async with Client(filesystem_invocation_mcp.server) as client:
        result = await client.call_tool("filesystem_browse", {"operation": "home"}, raise_on_error=False)
    assert result.is_error
    assert "filesystem_permission_denied" in result.content[0].text


@pytest.mark.asyncio
async def test_same_group_identifier_from_other_issuer_has_no_access(filesystem_invocation_mcp: FilesystemMcp) -> None:
    home = await filesystem_invocation_mcp.services.homes().get_or_provision(filesystem_invocation_mcp.callers.current.get())
    filesystem_invocation_mcp.callers.current.set(caller_snapshot(
        "alice", "https://other-issuer", ("writers",), AuthenticationProvenance.UPSTREAM_VERIFIED
    ))
    async with Client(filesystem_invocation_mcp.server) as client:
        result = await client.call_tool("get_filesystem_node", {"node_id": str(home.id)}, raise_on_error=False)
    assert result.is_error


@pytest.mark.asyncio
async def test_invalid_body_and_authority_injection_are_rejected(
    filesystem_invocation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    cases = {
        "invalid parent": {"parent_id": "not-a-uuid", "name": "file", "metadata": METADATA},
        "missing metadata": {"name": "file"},
        "owner": {"name": "file", "metadata": METADATA, "owner": "alice"},
        "caller": {"name": "file", "metadata": METADATA, "caller": {}},
        "grants": {"name": "file", "metadata": METADATA, "grants": []},
        "content": {"name": "file", "metadata": METADATA, "content": "secret"},
    }
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        for label, arguments in cases.items():
            with subtests.test(case=label):
                captures = filesystem_invocation_mcp.callers.count
                result = await client.call_tool(CREATE, {"parent_id": root, **arguments}, raise_on_error=False)
                assert result.is_error
                assert filesystem_invocation_mcp.callers.count == captures


@pytest.mark.asyncio
async def test_filesystem_invalid_names_and_collisions_have_fixed_errors(filesystem_invocation_mcp: FilesystemMcp) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        root = await root_id(client)
        invalid = await client.call_tool(CREATE, {"parent_id": root, "name": "../sensitive", "metadata": METADATA}, raise_on_error=False)
        assert invalid.content[0].text == "filesystem_invalid_name: Invalid filesystem name. Use a nonempty UTF-8 name other than . or .., without slashes, backslashes, or null characters."
        await client.call_tool(CREATE, {"parent_id": root, "name": "duplicate", "metadata": METADATA})
        collision = await client.call_tool(CREATE, {"parent_id": root, "name": "duplicate", "metadata": METADATA}, raise_on_error=False)
        assert collision.content[0].text == "filesystem_name_collision: Filesystem name already exists. Inspect the existing node before retrying, or choose a different name."


@pytest.mark.asyncio
async def test_concurrent_callers_and_later_membership_revocation_are_isolated(
    filesystem_invocation_mcp: FilesystemMcp,
) -> None:
    async def invoke(subject: str) -> bool:
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            subject, "https://issuer", (), AuthenticationProvenance.UPSTREAM_VERIFIED
        ))
        async with Client(filesystem_invocation_mcp.server) as client:
            return (await client.call_tool("get_filesystem_node", {"node_id": str(home.id)}, raise_on_error=False)).is_error

    home = await filesystem_invocation_mcp.services.homes().get_or_provision(filesystem_invocation_mcp.callers.current.get())
    assert await asyncio.gather(invoke("alice"), invoke("bob")) == [False, True]
    assert await invoke("bob") is True
    assert filesystem_invocation_mcp.callers.count == 3
