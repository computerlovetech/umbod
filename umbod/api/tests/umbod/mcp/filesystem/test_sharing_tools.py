import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Literal
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from jsonschema import SchemaError, ValidationError as SchemaValidationError

from tests.support.fastmcp_applications import CheckedToolSchemas
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.callers import AuthenticationProvenance
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.sharing import (
    FilesystemSharing, GroupSharingTarget, InvalidSharingPolicy,
    SharingRecipientSearchQuery, SharingRecipientSearchResult, SharingScope,
    ShareNodePolicy, ShareNodeResult, SharingPolicyUnavailable, UserSharingTarget,
)
from umbod.core.groups import RegisterGroupMetadata, UpdateGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import ScopedUserSearch
from umbod.infrastructure import create_access_control_driver
from umbod.mcp.connectors.downstream_mcp.provider import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.filesystem.sharing import FilesystemSearchSharingRecipientsTool, FilesystemShareTool
from umbod.mcp.filesystem import FilesystemCallerCapture, FilesystemServiceFactory

from .conftest import FilesystemMcp, caller_snapshot, create_home_node
from .test_browsing import create_node
from .test_tools import root_id

LIST = "filesystem_search_sharing_recipients"
SHARE = "filesystem_share"
DENIED = "filesystem_permission_denied: Filesystem access denied. Choose an accessible node or ask an administrator for namespace access."


def arguments(tool: str, node_id: str) -> dict[str, Any]:
    return {"node_id": node_id, **({"group_id": "writers", "permissions": ["read"]} if tool == SHARE else {"query": "writers"})}


def test_checked_tool_schemas_revalidate_changed_schemas_and_every_payload(tool_schemas: CheckedToolSchemas) -> None:
    schema: dict[str, Any] = {"type": "object", "properties": {"query": {"type": "string"}}}
    tool_schemas.validate({"query": "name"}, schema)
    with pytest.raises(SchemaValidationError):
        tool_schemas.validate({"query": 1}, schema)
    schema["properties"]["query"]["type"] = "invalid"
    with pytest.raises(SchemaError):
        tool_schemas.validate({}, schema)


@pytest.mark.asyncio
async def test_advertised_schemas_and_annotations_are_exact(tool_schemas: CheckedToolSchemas, filesystem_invocation_mcp: FilesystemMcp) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        descriptors = {tool.name: tool for tool in await client.list_tools()}
    for name in (LIST, SHARE):
        descriptor = descriptors[name]
        schema = descriptor.input_schema
        if name == LIST:
            assert len(schema["anyOf"]) == 2
            for branch in schema["anyOf"]:
                assert set(branch["required"]) in ({"node_id", "query"}, {"node_id", "query", "recipient_type"})
                assert branch["additionalProperties"] is False
                assert branch["properties"]["node_id"]["format"] == "uuid"
            for scope in ({}, {"recipient_type": "group"}, {"recipient_type": "user"}, {"recipient_type": "managed"}):
                tool_schemas.validate({"node_id": str(uuid4()), "query": "writers", **scope}, schema)
        assert descriptor.annotations.read_only_hint == (name == LIST)
        assert descriptor.annotations.destructive_hint is False
        assert descriptor.annotations.idempotent_hint is True
        assert descriptor.annotations.open_world_hint is False
    share = descriptors[SHARE]
    for schema, canonical, legacy in (
        (share.input_schema, "ShareNodeCommand", "ShareNodeGroupCommand"),
        (share.output_schema, "CallerShareNodeResult", "LegacyShareNodeGroupResult"),
    ):
        assert len(schema["anyOf"]) == 2
        definitions = {branch["title"]: branch for branch in schema["anyOf"]}
        for name, fields in (
            (canonical, {"node_id", "recipient", "permissions"}),
            (legacy, {"node_id", "group_id", "permissions"}),
        ):
            expected = fields | ({"changed", "visible_to", "view_url"} if schema is share.output_schema else set())
            assert set(definitions[name]["properties"]) == expected | {"recursive"}
            assert set(definitions[name]["required"]) == expected | ({"recursive"} if schema is share.output_schema else set())
            assert definitions[name]["properties"]["recursive"]["type"] == "boolean"
            if schema is share.input_schema:
                assert "default" not in definitions[name]["properties"]["recursive"]
                assert "Omission preserves existing scope" in definitions[name]["properties"]["recursive"]["description"]
            assert definitions[name]["additionalProperties"] is False
            assert definitions[name]["properties"]["permissions"]["minItems"] == 1
    for recipient in ({"type": "group", "group_id": "writers"}, {"type": "user", "user_id": "observed"}):
        tool_schemas.validate({"node_id": str(uuid4()), "recipient": recipient, "permissions": ["read"]}, share.input_schema)
    tool_schemas.validate(arguments(SHARE, str(uuid4())), share.input_schema)
    listing = descriptors[LIST].output_schema
    assert set(listing["properties"]) == set(listing["required"]) == {"recipients", "has_more"}
    assert listing["additionalProperties"] is False
    assert "filesystem_list_sharing_groups" not in descriptors
    assert "search_users" not in descriptors
    assert LIST in share.description
    assert "omitting the display label" in share.description


@pytest.mark.asyncio
async def test_human_search_and_addition_use_stable_managed_target_without_credentials(
    filesystem_invocation_mcp: FilesystemMcp, tool_schemas: CheckedToolSchemas,
) -> None:
    credentials = create_agent_credential_service(filesystem_invocation_mcp.database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
    issued = await credentials.create(
        AdministratorPrincipal(memberships=("admins",)),
        CreateAgent(display_name="Research", memberships=(), expires_at=NeverExpires.NEVER),
    )
    recipient = {"type": "managed", "target": {"kind": "agent", "target_id": issued.metadata.agent_id}}
    async with Client(filesystem_invocation_mcp.server) as client:
        descriptors = {tool.name: tool for tool in await client.list_tools()}
        node_id = await create_node(client, await root_id(client), "private", "file")
        result = await client.call_tool(LIST, {"node_id": node_id, "query": "Research", "recipient_type": "managed"})
        assert result.structured_content == {"recipients": [{**recipient, "label": "Research"}], "has_more": False}
        tool_schemas.validate(result.structured_content, descriptors[LIST].output_schema)
        payload = {"node_id": node_id, "recipient": recipient, "permissions": ["read"]}
        tool_schemas.validate(payload, descriptors[SHARE].input_schema)
        first = await client.call_tool(SHARE, payload)
        assert first.structured_content["permissions"] == ["read"]
        assert first.structured_content["recursive"] is False
        second = await client.call_tool(SHARE, {**payload, "permissions": ["discover", "delete", "share"]})
        assert second.structured_content["permissions"] == ["delete", "discover", "read", "share"]
        assert second.structured_content["recipient"] == recipient
        tool_schemas.validate(second.structured_content, descriptors[SHARE].output_schema)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "directory"])
async def test_additive_union_retry_returns_permissions_scope_and_exact_ids(
    filesystem_invocation_mcp: FilesystemMcp, kind: Literal["file", "directory"],
    tool_schemas: CheckedToolSchemas,
) -> None:
    group_id = ' Team/"\n '
    groups = create_group_management(database=filesystem_invocation_mcp.database)
    await groups.register_group_metadata(RegisterGroupMetadata(group_id=group_id, label="Team", description="Registered"))
    node = await create_home_node(filesystem_invocation_mcp, "shared", kind)
    node_id = str(node.id)
    async with Client(filesystem_invocation_mcp.server) as client:
        first = await client.call_tool(SHARE, {"node_id": node_id, "group_id": group_id, "permissions": ["read"]})
        second = await client.call_tool(SHARE, {"node_id": node_id, "group_id": group_id, "permissions": ["discover"]})
        retry = await client.call_tool(SHARE, {"node_id": node_id, "group_id": group_id, "permissions": ["discover"]})
        descriptor = next(tool for tool in await client.list_tools() if tool.name == SHARE)
    assert first.structured_content == {"node_id": node_id, "group_id": group_id, "permissions": ["read"], "recursive": kind == "directory", "changed": True, "visible_to": first.structured_content["visible_to"], "view_url": f"https://admin.example/files?node={node_id}"}
    assert second.structured_content == {"node_id": node_id, "group_id": group_id, "permissions": ["discover", "read"], "recursive": kind == "directory", "changed": True, "visible_to": second.structured_content["visible_to"], "view_url": f"https://admin.example/files?node={node_id}"}
    assert retry.structured_content == {**second.structured_content, "changed": False}
    for result in (first, second, retry):
        tool_schemas.validate(result.structured_content, descriptor.output_schema)
        assert json.loads(result.content[0].text) == result.structured_content
        assert json.dumps(group_id) in result.content[0].text
    assert any(sample.labels["tool_name"] == SHARE and sample.labels["outcome"] == "success"
               for sample in filesystem_invocation_mcp.metrics.metric_samples())


@pytest.mark.asyncio
async def test_eligible_groups_use_current_metadata_and_exclude_protected_collisions(tool_schemas: CheckedToolSchemas, filesystem_invocation_mcp: FilesystemMcp) -> None:
    groups = create_group_management(database=filesystem_invocation_mcp.database)
    group_id = ' Exact/"\n '
    label = 'Current "label"\nnext'
    await groups.register_group_metadata(RegisterGroupMetadata(group_id=group_id, label="Old", description="Old"))
    await groups.update_group_metadata(group_id, UpdateGroupMetadata(label=label, description="Current", expected_revision=1))
    async with Client(filesystem_invocation_mcp.server) as client:
        node_id = await create_node(client, await root_id(client), "owned", "file")
        await create_access_control_driver(database=filesystem_invocation_mcp.database).add_grant(AccessGrant(
            node_id=UUID(node_id), principal=Principal(type=PrincipalType.GROUP, issuer="https://issuer", id="writers"),
            permissions=set(), recursive=True,
        ))
        result = await client.call_tool(LIST, {"node_id": node_id, "query": "Current", "recipient_type": "group"})
        descriptor = next(tool for tool in await client.list_tools() if tool.name == LIST)
        blocked = await client.call_tool(SHARE, arguments(SHARE, node_id), raise_on_error=False)
        unknown = await client.call_tool(SHARE, {"node_id": node_id, "group_id": "unregistered", "permissions": ["read"]}, raise_on_error=False)
    assert result.structured_content == {
        "recipients": [{"type": "group", "group_id": group_id, "label": label}], "has_more": False,
    }
    tool_schemas.validate(result.structured_content, descriptor.output_schema)
    assert json.loads(result.content[0].text) == result.structured_content
    assert json.dumps(label) in result.content[0].text
    for failure in (blocked, unknown):
        assert failure.content[0].text == "filesystem_invalid_sharing_policy: Invalid filesystem sharing policy. Select valid recipients and permissions, then retry."
        assert failure.structured_content is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [LIST, SHARE])
async def test_invalid_arguments_rejected_before_caller_capture(
    sharing_validation_mcp: FilesystemMcp, tool: str, subtests: pytest.Subtests,
) -> None:
    patches = (
        {"node_id": "invalid"}, {"node_id": None},
        *[{field: "SECRET"} for field in ("caller", "owner", "issuer", "recursive", "revision", "principal", "inheritance")],
    )
    async with Client(sharing_validation_mcp.server) as client:
        for patch in patches:
            with subtests.test(patch=patch):
                captures = sharing_validation_mcp.callers.count
                result = await client.call_tool(tool, {**arguments(tool, str(uuid4())), **patch}, raise_on_error=False)
                assert result.content[0].text.startswith("filesystem_invalid_sharing: Invalid filesystem sharing arguments. ")
                assert result.structured_content is None
                assert sharing_validation_mcp.callers.count == captures


@pytest.mark.asyncio
async def test_share_requires_explicit_nonempty_valid_permissions_and_group(
    sharing_validation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    payloads = (
        {}, {"node_id": str(uuid4())},
        *[{"node_id": str(uuid4()), "group_id": value, "permissions": ["read"]} for value in ("", " \n", None, 1)],
        *[{"node_id": str(uuid4()), "group_id": "writers", "permissions": value}
          for value in ([], ["READ"], ["unknown"], [None], [True], "read", None)],
    )
    async with Client(sharing_validation_mcp.server) as client:
        for payload in payloads:
            with subtests.test(payload=payload):
                captures = sharing_validation_mcp.callers.count
                result = await client.call_tool(SHARE, payload, raise_on_error=False)
                assert result.content[0].text.startswith("filesystem_invalid_sharing: Invalid filesystem sharing arguments. ")
                assert sharing_validation_mcp.callers.count == captures


@pytest.mark.asyncio
@pytest.mark.parametrize("provenance,subject,issuer,memberships", [
    (AuthenticationProvenance.LOCAL_TEST, "alice", "https://issuer", ("writers",)),
    (AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED, "alice", "https://issuer", ("writers",)),
    (AuthenticationProvenance.LOCAL_SIMULATION, "alice", "https://issuer", ("writers",)),
    (AuthenticationProvenance.LOCAL_SEMANTIC, "alice", "https://issuer", ("writers",)),
    (AuthenticationProvenance.UPSTREAM_VERIFIED, "alice", "foreign", ("writers",)),
    (AuthenticationProvenance.UPSTREAM_VERIFIED, "admin", "https://issuer", ("umbod-admins", "writers")),
])
async def test_missing_and_private_nodes_are_indistinguishable_without_direct_authority(
    filesystem_invocation_mcp: FilesystemMcp, subtests: pytest.Subtests, provenance: AuthenticationProvenance,
    subject: str, issuer: str, memberships: tuple[str, ...],
) -> None:
    async with Client(filesystem_invocation_mcp.server) as client:
        node_id = await create_node(client, await root_id(client), "private", "file")
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(subject, issuer, memberships, provenance))
        for tool in (LIST, SHARE):
            with subtests.test(tool=tool):
                private = await client.call_tool(tool, arguments(tool, node_id), raise_on_error=False)
                missing = await client.call_tool(tool, arguments(tool, str(uuid4())), raise_on_error=False)
                assert private.content[:1] == missing.content[:1]
                assert private.meta["computerlove.tech/umbod"]["guidance"] == missing.meta["computerlove.tech/umbod"]["guidance"]
                assert private.content[0].text == DENIED


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,recipient_type", [(LIST, "legacy"), (SHARE, "legacy"), (SHARE, "group"), (SHARE, "user")])
async def test_discovery_has_no_io_and_each_invocation_captures_and_calls_once(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, tool: str, recipient_type: str,
    tool_schemas: CheckedToolSchemas,
) -> None:
    snapshot = filesystem_invocation_mcp.callers.current.get()
    node_id = uuid4()
    service = Mock(spec=FilesystemSharing)
    service.search_recipients = AsyncMock(return_value=SharingRecipientSearchResult(recipients=(), has_more=False))
    recipient = (
        UserSharingTarget(type="user", user_id="observed") if recipient_type == "user"
        else GroupSharingTarget(type="group", group_id="writers")
    )
    authoritative = ShareNodeResult(
        node_id=node_id, recipient=recipient, permissions={Permission.READ, Permission.DISCOVER}, recursive=False, changed=False,
    )
    service.share = AsyncMock(return_value=authoritative)
    factory = Mock(return_value=service)
    monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", factory)
    captures = filesystem_invocation_mcp.callers.count
    async with Client(filesystem_invocation_mcp.server) as client:
        descriptors = {descriptor.name: descriptor for descriptor in await client.list_tools()}
        assert factory.call_count == 0
        assert filesystem_invocation_mcp.callers.count == captures
        payload = (
            {"node_id": str(node_id), "recipient": recipient.model_dump(mode="json"), "permissions": ["read"]}
            if recipient_type != "legacy" else arguments(tool, str(node_id))
        )
        for _ in range(2):
            response = await client.call_tool(tool, payload)
            if tool == SHARE:
                assert response.structured_content["view_url"] is None
                assert json.loads(response.content[0].text) == response.structured_content
                tool_schemas.validate(response.structured_content, descriptors[SHARE].output_schema)
            if recipient_type != "legacy":
                assert response.structured_content == {**authoritative.model_dump(mode="json"), "visible_to": {"type": "restricted"}, "view_url": None}
    assert filesystem_invocation_mcp.callers.count == captures + 2
    assert factory.call_count == 2
    if tool == LIST:
        assert service.search_recipients.await_count == 2
        service.search_recipients.assert_awaited_with(snapshot, node_id, SharingRecipientSearchQuery(
            query="writers", scope=SharingScope(recipient_types=frozenset({"group", "user", "managed"})),
        ))
        service.share.assert_not_awaited()
    else:
        assert service.share.await_count == 2
        service.share.assert_awaited_with(snapshot, node_id, ShareNodePolicy(
            recipient=recipient, permissions={Permission.READ},
        ))
        service.search_recipients.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [LIST, SHARE])
@pytest.mark.parametrize("error_type,expected", [
    (InvalidSharingPolicy, "filesystem_invalid_sharing_policy: Invalid filesystem sharing policy. Select valid recipients and permissions, then retry."),
    (SharingPolicyUnavailable, "filesystem_policy_unavailable: Filesystem sharing configuration unavailable. Ask an administrator to check the sharing configuration."),
    (RuntimeError, "filesystem_operation_failed: Filesystem operation failed."),
])
async def test_failures_are_sanitized_and_observed(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch,
    tool: str, error_type: type[Exception], expected: str,
) -> None:
    service = Mock(spec=FilesystemSharing)
    setattr(service, "share" if tool == SHARE else "search_recipients", AsyncMock(side_effect=error_type("SECRET /private")))
    monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", lambda: service)
    async with Client(filesystem_invocation_mcp.server) as client:
        result = await client.call_tool(tool, arguments(tool, str(uuid4())), raise_on_error=False)
    assert result.content[0].text == expected
    assert result.structured_content is None
    assert any(sample.labels["tool_name"] == tool and sample.labels["outcome"] == "failure"
               for sample in filesystem_invocation_mcp.metrics.metric_samples())


@pytest.mark.asyncio
async def test_connector_scope_excludes_sharing_before_capture(
    filesystem_invocation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    factory = Mock()
    monkeypatch.setattr(filesystem_invocation_mcp.services, "sharing", factory)
    captures = filesystem_invocation_mcp.callers.count
    token = set_request_connector_scope("connector-only")
    try:
        async with Client(filesystem_invocation_mcp.server) as client:
            descriptors = await client.list_tools()
            assert {LIST, SHARE}.isdisjoint(descriptor.name for descriptor in descriptors)
            for tool, recipient_type in ((LIST, "legacy"), (SHARE, "legacy"), (SHARE, "group"), (SHARE, "user")):
                with subtests.test(tool=tool, recipient_type=recipient_type):
                    payload = arguments(tool, str(uuid4()))
                    if recipient_type != "legacy":
                        payload.pop("group_id")
                        payload["recipient"] = {"type": recipient_type, f"{recipient_type}_id": "observed"}
                    result = await client.call_tool(tool, payload, raise_on_error=False)
                    assert result.is_error
                    assert filesystem_invocation_mcp.callers.count == captures
                    factory.assert_not_called()
    finally:
        reset_request_connector_scope(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [LIST, SHARE])
async def test_direct_authority_is_fresh_and_concurrent_callers_are_isolated(
    filesystem_invocation_mcp: FilesystemMcp, tool: str,
) -> None:
    policies = create_access_control_driver(database=filesystem_invocation_mcp.database)
    principal = Principal(type=PrincipalType.USER, issuer="https://issuer", id="bob")
    async with Client(filesystem_invocation_mcp.server) as client:
        node_id = await create_node(client, await root_id(client), "private", "file")
    await policies.add_grant(AccessGrant(
        node_id=UUID(node_id), principal=principal,
        permissions={Permission.DISCOVER, Permission.SHARE}, recursive=False,
    ))

    async def invoke(subject: str) -> bool:
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            subject, "https://issuer", (), AuthenticationProvenance.UPSTREAM_VERIFIED,
        ))
        async with Client(filesystem_invocation_mcp.server) as client:
            result = await client.call_tool(tool, arguments(tool, node_id), raise_on_error=False)
        return result.is_error

    assert await asyncio.gather(invoke("bob"), invoke("charlie")) == [False, True]
    await policies.remove_grant(UUID(node_id), principal)
    assert await invoke("bob") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [FilesystemSearchSharingRecipientsTool, FilesystemShareTool])
@pytest.mark.parametrize("stage", ["capture", "factory", "service"])
async def test_cancellation_propagates(
    tool_type: type[FilesystemSearchSharingRecipientsTool | FilesystemShareTool], stage: str,
) -> None:
    callers = Mock(spec=FilesystemCallerCapture)
    callers.capture.return_value = caller_snapshot(
        "alice", "https://issuer", ("writers",), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    service = Mock(spec=FilesystemSharing)
    service.search_recipients = AsyncMock(side_effect=asyncio.CancelledError())
    service.share = AsyncMock(side_effect=asyncio.CancelledError())
    factory = Mock(spec=FilesystemServiceFactory)
    factory.sharing.return_value = service
    if stage == "capture":
        callers.capture.side_effect = asyncio.CancelledError()
    elif stage == "factory":
        factory.sharing.side_effect = asyncio.CancelledError()
    tool = tool_type(callers, factory)
    with pytest.raises(asyncio.CancelledError):
        await tool.run(arguments(tool.name, str(uuid4())))



@pytest.mark.asyncio
@pytest.mark.parametrize("recipient_type", ["group", "user"])
@pytest.mark.parametrize("kind", ["file", "directory"])
async def test_canonical_recipients_union_retry_and_direct_node_access(
    filesystem_invocation_mcp: FilesystemMcp, recipient_type: str, kind: str,
    tool_schemas: CheckedToolSchemas,
) -> None:
    directory = DatabaseIdentityDirectory(filesystem_invocation_mcp.database)
    await directory.observe(IdentityObservation(
        issuer="https://issuer", subject="bob", claim="groups", groups=(), name="Bob Reader",
        email="", email_verification="unknown", observed_at=datetime.now(timezone.utc),
    ))
    users = await directory.search_user_names(ScopedUserSearch(issuer="https://issuer", query="Bob", limit=50, excluded_subjects=frozenset()))
    recipient = (
        {"type": "user", "user_id": users.users[0].user_id}
        if recipient_type == "user" else {"type": "group", "group_id": "writers"}
    )
    async with Client(filesystem_invocation_mcp.server) as client:
        parent_id = await root_id(client)
        node_id = await create_node(client, parent_id, "shared", kind)
        child_id = await create_node(client, node_id, "private-child", "file") if kind == "directory" else ""
        command = {"node_id": node_id, "recipient": recipient}
        descriptor = next(tool for tool in await client.list_tools() if tool.name == SHARE)
        first = await client.call_tool(SHARE, {**command, "permissions": ["read"]})
        second = await client.call_tool(SHARE, {**command, "permissions": ["discover"]})
        retry = await client.call_tool(SHARE, {**command, "permissions": ["discover"]})
        assert first.structured_content == {**command, "permissions": ["read"], "recursive": kind == "directory", "changed": True, "visible_to": first.structured_content["visible_to"], "view_url": f"https://admin.example/files?node={node_id}"}
        assert second.structured_content == {**command, "permissions": ["discover", "read"], "recursive": kind == "directory", "changed": True, "visible_to": second.structured_content["visible_to"], "view_url": f"https://admin.example/files?node={node_id}"}
        assert retry.structured_content == {**second.structured_content, "changed": False}
        for response in (first, second, retry):
            tool_schemas.validate(response.structured_content, descriptor.output_schema)
            assert json.loads(response.content[0].text) == response.structured_content
        filesystem_invocation_mcp.callers.current.set(caller_snapshot(
            "bob", "https://issuer", ("writers",) if recipient_type == "group" else (),
            AuthenticationProvenance.UPSTREAM_VERIFIED,
        ))
        assert not (await client.call_tool("get_filesystem_node", {"node_id": node_id})).is_error
        parent = await client.call_tool("get_filesystem_node", {"node_id": parent_id}, raise_on_error=False)
        assert parent.is_error
        catalog = await client.call_tool("filesystem_browse", {"operation": "namespaces"})
        assert all(value["root_node_id"] != parent_id for value in catalog.structured_content["result"]["namespaces"])
        if child_id:
            inherited = await client.call_tool("get_filesystem_node", {"node_id": child_id}, raise_on_error=False)
            assert not inherited.is_error


@pytest.mark.asyncio
async def test_malformed_recipient_never_captures_or_invokes_core(
    sharing_validation_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
    tool_schemas: CheckedToolSchemas,
) -> None:
    recipients = (
        None, {}, {"type": "unknown", "user_id": "observed"}, {"user_id": "observed"},
        {"type": "user"}, {"type": "group"}, {"type": "user", "user_id": ""},
        {"type": "user", "user_id": " \n"}, {"type": "user", "user_id": None},
        {"type": "user", "user_id": 1},
        {"type": "group", "group_id": 1},
        {"type": "managed", "target": {"kind": "service", "target_id": str(uuid4())}},
        {"type": "managed", "target": {"kind": "service", "target_id": uuid4().hex, "issuer": "SECRET"}},
        {"type": "managed", "target": {"kind": "service", "target_id": uuid4().hex}, "label": "SECRET"},
        {"type": "user", "user_id": "observed", "group_id": "writers"},
        *[{"type": "user", "user_id": "observed", field: "SECRET"}
          for field in ("issuer", "subject", "recursive", "owner", "label")],
    )
    factory = Mock()
    monkeypatch.setattr(sharing_validation_mcp.services, "sharing", factory)
    async with Client(sharing_validation_mcp.server) as client:
        descriptor = next(tool for tool in await client.list_tools() if tool.name == SHARE)
        for recipient in recipients:
            with subtests.test(recipient=recipient):
                captures = sharing_validation_mcp.callers.count
                payload = {"node_id": str(uuid4()), "recipient": recipient, "permissions": ["read"]}
                with pytest.raises(SchemaValidationError):
                    tool_schemas.validate(payload, descriptor.input_schema)
                result = await client.call_tool(SHARE, payload, raise_on_error=False)
                assert result.content[0].text.startswith("filesystem_invalid_sharing: Invalid filesystem sharing arguments. ")
                assert sharing_validation_mcp.callers.count == captures
                factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_omitted_scope_preserves_legacy_grant_until_explicit_upgrade(
    filesystem_invocation_mcp: FilesystemMcp, legacy: bool,
) -> None:
    policies = create_access_control_driver(database=filesystem_invocation_mcp.database)
    async with Client(filesystem_invocation_mcp.server) as client:
        node_id = await create_node(client, await root_id(client), "legacy", "directory")
        await policies.add_grant(AccessGrant(
            node_id=UUID(node_id), principal=Principal(type=PrincipalType.GROUP, issuer="https://issuer", id="writers"),
            permissions={Permission.READ}, recursive=False,
        ))
        target = {"group_id": "writers"} if legacy else {"recipient": {"type": "group", "group_id": "writers"}}
        payload = {"node_id": node_id, "permissions": ["read"], **target}
        repeated = await client.call_tool(SHARE, payload)
        assert repeated.structured_content["recursive"] is False
        assert repeated.structured_content["changed"] is False
        upgraded = await client.call_tool(SHARE, {**payload, "recursive": True})
        assert upgraded.structured_content["recursive"] is True
        assert upgraded.structured_content["changed"] is True
        preserved = await client.call_tool(SHARE, {**payload, "recursive": False})
        assert preserved.structured_content["recursive"] is True
        assert preserved.structured_content["changed"] is False


@pytest.mark.asyncio
async def test_canonical_request_rejects_mixed_legacy_fields_and_authority(
    sharing_validation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    patches = (
        {"group_id": "writers"}, {"user_id": "observed"}, {"issuer": "SECRET"},
        {"subject": "SECRET"}, {"recursive": "invalid"}, {"permissions": []}, {"permissions": [True]},
        {"recipient": {"type": "group", "group_id": ""}},
        {"recipient": {"type": "managed", "target": {"kind": "service", "target_id": uuid4().hex}}, "permissions": ["share"], "rights_version": "v2"},
        {"recipient": {"type": "group", "group_id": " \n"}},
    )
    async with Client(sharing_validation_mcp.server) as client:
        for patch in patches:
            with subtests.test(patch=patch):
                captures = sharing_validation_mcp.callers.count
                response = await client.call_tool(SHARE, {
                    "node_id": str(uuid4()), "recipient": {"type": "user", "user_id": "observed"},
                    "permissions": ["read"], **patch,
                }, raise_on_error=False)
                assert response.content[0].text.startswith("filesystem_invalid_sharing: Invalid filesystem sharing arguments. ")
                assert sharing_validation_mcp.callers.count == captures


@pytest.mark.asyncio
async def test_personal_namespace_root_never_exposes_sharing_even_with_old_share_grants(
    filesystem_invocation_mcp: FilesystemMcp, subtests: pytest.Subtests,
) -> None:
    filesystem = filesystem_invocation_mcp
    async with Client(filesystem.server) as client:
        root = await root_id(client)
        await create_access_control_driver(database=filesystem.database).add_grant(AccessGrant(
            node_id=UUID(root), principal=Principal(type=PrincipalType.USER, issuer="https://issuer", id="alice"),
            permissions=set(Permission), recursive=True,
        ))
        inspected = await client.call_tool("get_filesystem_node", {"node_id": root})
        assert inspected.structured_content["permissions"]["can_share"] is False
        assert inspected.structured_content["sharing"] == {"can_share": False}
        for tool in (LIST, SHARE):
            with subtests.test(tool=tool):
                denied = await client.call_tool(tool, arguments(tool, root), raise_on_error=False)
                missing = await client.call_tool(tool, arguments(tool, str(uuid4())), raise_on_error=False)
                assert denied.is_error and missing.is_error
                assert denied.content[:1] == missing.content[:1]
                assert denied.meta["computerlove.tech/umbod"]["guidance"] == missing.meta["computerlove.tech/umbod"]["guidance"]
