from base64 import b64decode
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthProvider
from fastmcp.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from mcp_types import BlobResourceContents, TextResourceContents
from pydantic import SecretStr

from tests.support.tool_exposure import seed_provider_exposure
from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    preview_skill_snapshot,
    skill_source_snapshot,
)
from tests.umbod.core.permissions.connector_grants.service_target import RoutableService, ServiceAdapter
from tests.umbod.mcp.agent_session_support import (
    AGENT_ADMIN, AGENT_GROUP, AGENT_ISSUER, AgentApplication, managed_application, transport,
)
from tests.umbod.mcp.managed_filesystem_support import FILE_TOOLS, configure_files, shared_namespace, upload
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.agent_tokens import CreateAgent
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.models import AccessGrant, Permission, Principal, PrincipalType, managed_principal
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, NamespaceAssignment
from umbod.core.group_grants.authorization import InvalidManagedCredential, authorize_in_session
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_IDENTITIES,
    DEFAULT_TARGET_REGISTRY,
    BearerBinding,
    GrantTargetNotFound,
    GrantTargetRegistry,
    IdentityRegistration,
    IdentityRegistrations,
    ManagedCredential,
    TargetPolicy,
)
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.permissions.authority import read_connector_grants_in_session
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database, TransactionMode
from umbod.core.skills import PublishedSkillSnapshot, SkillRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.target_grants import SkillGrantManagementService
from tests.umbod.mcp.sdk_draft_support import assert_submission_hidden, draft_harness
from umbod.core.system_settings.target_exposure import replace_target_exposure_in_session
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth

pytestmark = pytest.mark.asyncio


class _FilesystemService(ServiceAdapter):
    policy = TargetPolicy(
        administration="replacement", domains=frozenset({"filesystem"}), opt_in=frozenset({"filesystem"}),
    )


class _ServiceTokens:
    def __init__(self) -> None:
        self._issued: dict[SecretStr, ManagedCredential] = {}

    def issue(self, target: GrantTarget, adapter: ServiceAdapter) -> SecretStr:
        token = SecretStr(f"service-test-{uuid4().hex}")
        self._issued[token] = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
        return token

    def verifier(
        self, database: Database, registry: GrantTargetRegistry,
    ) -> Callable[[SecretStr], Awaitable[ManagedCredential | None]]:
        async def verify(presented: SecretStr) -> ManagedCredential | None:
            credential = self._issued.get(presented)
            if credential is None:
                return None
            async with database.read_session() as session:
                try:
                    await authorize_in_session(session, credential, registry=registry)
                except InvalidManagedCredential:
                    return None
            return credential

        return verify


@dataclass(frozen=True)
class _Service:
    host: AgentApplication
    adapter: ServiceAdapter
    registry: GrantTargetRegistry
    target: GrantTarget
    token: SecretStr
    tokens: _ServiceTokens

    async def grant_write(self) -> None:
        write = ConnectorCapabilityRef(self.host.connector.identity, "tool", "write")
        await self.host.set_grants(self.registry, self.target, 0, write)

    async def defer(self, *, enabled: bool) -> None:
        async with self.host.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await replace_target_exposure_in_session(
                session, self.target, enabled=enabled, registry=self.registry,
                overrides={f"connector:{self.host.connector.identity}": "deferred"},
            )


def _service_identities(adapter: ServiceAdapter, tokens: _ServiceTokens) -> IdentityRegistrations:
    binding = BearerBinding("test-service", lambda raw: raw.startswith("service-test-"), tokens.verifier, False)
    return IdentityRegistrations((
        *DEFAULT_IDENTITIES.entries, IdentityRegistration(adapter.registration(), binding),
    ))


@asynccontextmanager
async def _service(tmp_path: Path, adapter_type: type[ServiceAdapter]) -> AsyncIterator[_Service]:
    adapter = adapter_type()
    tokens = _ServiceTokens()
    identities = _service_identities(adapter, tokens)

    def compose(oauth: AuthProvider, database: Database) -> PublicManagedMultiAuth:
        return create_public_managed_auth(oauth, database, identities)

    async with managed_application(tmp_path, "direct", compose) as host:
        target = await adapter.create(host.database, host.agent_id, ())
        yield _Service(host, adapter, identities.registry, target, tokens.issue(target, adapter), tokens)


async def test_service_exposure_reroutes_only_its_granted_operation_not_the_same_id_agent(tmp_path: Path) -> None:
    async with _service(tmp_path, RoutableService) as service:
        host = service.host
        with pytest.raises(GrantTargetNotFound):
            DEFAULT_TARGET_REGISTRY.adapter(service.target)
        await service.grant_write()
        await service.defer(enabled=False)
        read, write = host.connector.route("read"), host.connector.route("write")
        deferred = {"tool_name": write, "arguments": {}}
        async with Client(transport(host.app, service.token)) as client, host.mcp_client() as agent:
            assert [tool.name for tool in await client.list_tools()] == [write]
            assert [tool.name for tool in await agent.list_tools()] == [read]
            assert (await client.call_tool(write, {})).structured_content == {"result": {"ok": True}}
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool(read, {})
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("filesystem_browse", {"operation": "home"})
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("execute_tool", deferred)
            assert host.invocations == ["write"]

            await service.defer(enabled=True)
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
            found = await client.call_tool("search_tools", {"query": "channel"})
            assert found.structured_content is not None
            assert [hit["tool_name"] for hit in found.structured_content["matches"]] == [write]
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool(write, {})
            with pytest.raises(ToolError, match="Unknown tool"):
                await client.call_tool("execute_tool", {"tool_name": read, "arguments": {}})
            assert host.invocations == ["write"]
            result = await client.call_tool("execute_tool", deferred)
            assert result.structured_content == {"result": {"ok": True}}
            assert [tool.name for tool in await agent.list_tools()] == [read]
            await agent.call_tool(read, {})
            await host.set_grants(service.registry, service.target, 1)
            assert await client.list_tools() == []
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("execute_tool", deferred)
            assert host.invocations == ["write", "write", "read"]


async def test_service_cannot_discover_ask_through_deferred_override(tmp_path: Path) -> None:
    async with _service(tmp_path, RoutableService) as service:
        await service.grant_write()
        await service.defer(enabled=True)
        host = service.host
        await host.set_ask(ConnectorInvocationPolicyKey("sdk", host.connector.identity, "write"))
        await host.refresh_policies()
        async with Client(transport(host.app, service.token)) as client, host.mcp_client() as agent:
            assert await client.list_tools() == []
            assert [tool.name for tool in await agent.list_tools()] == [host.connector.route("read")]


async def test_enabled_sdk_submission_is_unavailable_to_service_bearers(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = ServiceAdapter()
    tokens = _ServiceTokens()
    async with draft_harness(
        monkeypatch, surface="public", identities=_service_identities(adapter, tokens),
    ) as harness:
        target = await adapter.create(harness.database, uuid4().hex, ())
        await assert_submission_hidden(harness, tokens.issue(target, adapter).get_secret_value())


async def test_service_membership_changes_take_effect_without_rotating_the_bearer(tmp_path: Path) -> None:
    async with _service(tmp_path, ServiceAdapter) as service:
        host = service.host
        async with host.database.read_session() as session:
            group = await read_group_instance(session, AGENT_GROUP)
        assert group is not None
        await service.grant_write()
        read, write = host.connector.route("read"), host.connector.route("write")
        async with Client(transport(host.app, service.token)) as client:
            assert [tool.name for tool in await client.list_tools()] == [write]
            await service.adapter.set_memberships(host.database, service.target, (group,))
            assert {tool.name for tool in await client.list_tools()} == {read, write}
            await host.set_grants(service.registry, service.target, 1)
            assert [tool.name for tool in await client.list_tools()] == [read]
            await client.call_tool(read, {})
            with pytest.raises(ToolError, match="insufficient permissions"):
                await client.call_tool("unrelated_extension", {})
            await service.adapter.set_memberships(host.database, service.target, ())
            assert await client.list_tools() == []
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool(read, {})
            assert host.invocations == ["read"]


@pytest.mark.parametrize("change", ["rotate", "expire", "revoke"])
async def test_service_credential_loss_rejects_an_existing_session_before_dispatch(
    tmp_path: Path, change: str,
) -> None:
    async with _service(tmp_path, ServiceAdapter) as service:
        await service.grant_write()
        host = service.host
        connection = transport(host.app, service.token)
        name = host.connector.route("write")
        async with Client(connection, mode="legacy") as client, host.http_client() as http:
            assert [tool.name for tool in await client.list_tools()] == [name]
            session_id = connection.get_session_id()
            assert session_id is not None
            assert client.initialize_result is not None
            headers = {
                "Authorization": f"Bearer {service.token.get_secret_value()}",
                "Accept": "application/json, text/event-stream",
                "Mcp-Session-Id": session_id,
                "MCP-Protocol-Version": client.initialize_result.protocol_version,
            }
            request = {"jsonrpc": "2.0", "id": 80, "method": "tools/call", "params": {"name": name, "arguments": {}}}
            accepted = await http.post("/mcp", headers=headers, json=request)
            assert accepted.status_code == 200 and host.invocations == ["write"]
            if change == "rotate":
                service.adapter.credential_id = uuid4().hex
            elif change == "expire":
                service.adapter.expires_at = datetime(2000, 1, 1, tzinfo=UTC)
            else:
                service.adapter.revoked = True
            denied = await http.post("/mcp", headers=headers, json={**request, "id": 81})
            assert denied.status_code == 401
            assert host.invocations == ["write"]
        async with host.database.read_session() as session:
            saved = await read_connector_grants_in_session(session, service.target, registry=service.registry)
            assert saved.direct == (ConnectorCapabilityRef(host.connector.identity, "tool", "write"),)
        if change == "rotate":
            replacement = service.tokens.issue(service.target, service.adapter)
            async with Client(transport(host.app, replacement)) as rotated:
                assert [tool.name for tool in await rotated.list_tools()] == [name]


async def test_filesystem_only_service_cannot_lend_write_or_its_gate_to_same_id_agent(tmp_path: Path) -> None:
    async with _service(tmp_path, _FilesystemService) as service:
        host = service.host
        namespace = await shared_namespace(host)
        agent = GrantTarget(kind="agent", target_id=host.agent_id)
        write = NamespaceAssignment(namespace_id=namespace.id, access="read_write")
        read = NamespaceAssignment(namespace_id=namespace.id, access="read")
        await configure_files(host, service.target, write, enabled=True, registry=service.registry)
        async with Client(transport(host.app, service.token)) as client, host.mcp_client() as peer:
            node, uri = await upload(client, str(namespace.root_node_id))
            assert (await client.read_resource(uri))[0].text == "first draft"
            assert not FILE_TOOLS.intersection(tool.name for tool in await peer.list_tools())
            await configure_files(host, agent, read, enabled=True, registry=service.registry)
            assert (await peer.read_resource(uri))[0].text == "first draft"
            change = {
                "node_id": node["id"], "expected_revision": node["revision"],
                "content": {"encoding": "utf-8", "text": "reviewed"},
            }
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await peer.call_tool("filesystem_replace_content", change)
            await client.call_tool("filesystem_replace_content", change)
            assert (await peer.read_resource(uri))[0].text == "reviewed"
            assert {tool.name for tool in await client.list_tools()} == FILE_TOOLS
            await configure_files(host, service.target, write, enabled=False, registry=service.registry)
            assert await client.list_tools() == []
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("get_filesystem_node", {"node_id": node["id"]})
            await service.adapter.remove(host.database, service.target, service.registry)
            assert (await peer.read_resource(uri))[0].text == "reviewed"


async def _writable_root(service: _Service) -> str:
    namespace = await shared_namespace(service.host)
    write = NamespaceAssignment(namespace_id=namespace.id, access="read_write")
    await configure_files(service.host, service.target, write, enabled=True, registry=service.registry)
    return str(namespace.root_node_id)


async def _items_only(service: _Service, target: GrantTarget, *, enabled: bool) -> None:
    grants = FilesystemGrantManagementService(
        service.host.database, AdministratorAccess("administrators"), AGENT_ISSUER, registry=service.registry,
    )
    state = await grants.read(AGENT_ADMIN, target)
    await grants.replace(
        AGENT_ADMIN, target, expected_etag=state.etag, enabled=True, node_shares_enabled=enabled, direct=(),
    )


async def _home(client: Client) -> str:
    result = await client.call_tool("filesystem_browse", {"operation": "home"})
    return result.structured_content["result"]["node"]["id"]


async def test_same_id_accounts_have_distinct_homes_and_explicit_delegation_survives_rotation(tmp_path: Path) -> None:
    async with _service(tmp_path, _FilesystemService) as service:
        host = service.host
        agent = GrantTarget(kind="agent", target_id=host.agent_id)
        await _items_only(service, service.target, enabled=False)
        await _items_only(service, agent, enabled=True)
        async with Client(transport(host.app, service.token)) as owner, host.mcp_client() as peer:
            root = await _home(owner)
            assert root != await _home(peer)
            node, uri = await upload(owner, root)
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await peer.read_resource(uri)
            search = {"node_id": node["id"], "query": "Automation", "recipient_type": "managed"}
            found = await owner.call_tool("filesystem_search_sharing_recipients", search)
            recipient = {"type": "managed", "target": {"kind": "agent", "target_id": host.agent_id}}
            assert found.structured_content["recipients"] == [{**recipient, "label": "Automation"}]
            command = {"node_id": node["id"], "recipient": recipient, "permissions": ["discover", "read", "write"]}
            for changed in (True, False):
                shared = await owner.call_tool("filesystem_share", command)
                assert shared.structured_content["changed"] is changed
            assert (await peer.read_resource(uri))[0].text == "first draft"
            inspected = await peer.call_tool("get_filesystem_node", {"node_id": node["id"]})
            assert inspected.structured_content["permissions"] == {
                "can_discover": True, "can_read": True, "can_write": True, "can_delete": False, "can_share": False,
            }
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await peer.call_tool("filesystem_search_sharing_recipients", search)
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await peer.call_tool("filesystem_share", command)
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await peer.call_tool("filesystem_delete_file", {"node_id": node["id"], "expected_revision": node["revision"]})
            assert (await peer.read_resource(uri))[0].text == "first draft"
            await _items_only(service, agent, enabled=False)
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await peer.read_resource(uri)
        service.adapter.credential_id = uuid4().hex
        replacement = service.tokens.issue(service.target, service.adapter)
        async with Client(transport(host.app, replacement)) as rotated:
            assert await _home(rotated) == root
            assert (await rotated.read_resource(uri))[0].text == "first draft"


async def test_item_only_service_cannot_lend_private_file_to_same_id_agent(tmp_path: Path) -> None:
    async with _service(tmp_path, _FilesystemService) as service:
        host = service.host
        author = await host.credentials.create(
            AGENT_ADMIN, CreateAgent(display_name="Author", memberships=(), expires_at=NeverExpires.NEVER),
        )
        await _items_only(service, GrantTarget(kind="agent", target_id=author.metadata.agent_id), enabled=False)
        async with Client(transport(host.app, author.token)) as owner:
            root = await _home(owner)
            node, uri = await upload(owner, root)
        agent = GrantTarget(kind="agent", target_id=host.agent_id)
        async with Client(transport(host.app, service.token), mode="legacy") as client, host.mcp_client() as peer:
            await DatabaseAccessControl(host.database).add_grant(AccessGrant(
                node_id=UUID(node["id"]), principal=managed_principal(service.target, AGENT_ISSUER),
                permissions={Permission.DISCOVER, Permission.READ}, recursive=False,
            ))
            await _items_only(service, service.target, enabled=False)
            await _items_only(service, agent, enabled=True)
            browse = {"operation": "shared_with_me"}
            empty = {"entries": [], "truncated": False}
            assert (await client.call_tool("filesystem_browse", browse)).structured_content["result"] == empty
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await client.read_resource(uri)
            await _items_only(service, service.target, enabled=True)
            namespaces = await client.call_tool("filesystem_browse", {"operation": "namespaces"})
            personal, = namespaces.structured_content["result"]["namespaces"]
            assert personal["kind"] == "personal" and personal["root_node_id"] != root
            result = await client.call_tool("filesystem_browse", browse)
            entry, = result.structured_content["result"]["entries"]
            assert entry["id"] == node["id"] and entry["parent_id"] == {}
            assert entry["visible_to"] == {"type": "restricted"}
            assert entry["view_url"].endswith(f'/files?node={entry["id"]}')
            assert entry["sharing"] == {"can_share": False}
            assert root not in str(result.content)
            assert not {"owner", "download", "namespace_id", "grants"} & entry.keys()
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await client.call_tool("get_filesystem_node", {"node_id": root})
            stat = await client.call_tool("filesystem_browse", {
                "operation": "stat", "target": {"type": "node", "node_id": entry["id"]},
            })
            assert stat.structured_content["result"] == {
                "node": entry, "breadcrumbs": {"complete": False, "items": [
                    {"id": entry["id"], "name": "report.txt", "kind": "file"},
                ]},
            }
            assert (await client.read_resource(uri))[0].text == "first draft"
            assert (await peer.call_tool("filesystem_browse", browse)).structured_content["result"] == empty
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await peer.read_resource(uri)


async def test_recursive_share_revocation_leaves_only_exact_group_folder_until_membership_loss(tmp_path: Path) -> None:
    async with _service(tmp_path, _FilesystemService) as service:
        host = service.host
        root = await _writable_root(service)
        async with Client(transport(host.app, service.token)) as author:
            folder = await author.call_tool("create_filesystem_directory", {
                "parent_id": root, "name": "drafts", "metadata": {"attributes": {}, "content_type": {}},
            })
            parent = folder.structured_content["id"]
            agent = GrantTarget(kind="agent", target_id=host.agent_id)
            direct = managed_principal(agent, AGENT_ISSUER)
            group = Principal(type=PrincipalType.GROUP, issuer=AGENT_ISSUER, id=AGENT_GROUP)
            access = DatabaseAccessControl(host.database)
            for principal, recursive in ((direct, True), (group, False)):
                await access.add_grant(AccessGrant(
                    node_id=UUID(parent), principal=principal, permissions={Permission.DISCOVER, Permission.READ},
                    recursive=recursive,
                ))
            node, uri = await upload(author, parent)
        await _items_only(service, agent, enabled=True)
        policy = {"internal:filesystem": ProviderExposure(groups={AGENT_GROUP: Exposure(mode="deferred")})}
        await seed_provider_exposure(host.database, policy)
        host.server.tool_exposure_runtime.replace_exposure(policy)
        async with host.mcp_client() as client:
            browse = {"operation": "shared_with_me"}
            deferred = {"tool_name": "filesystem_browse", "arguments": browse}
            result = await client.call_tool("execute_tool", deferred)
            entry, = result.structured_content["result"]["entries"]
            assert entry["id"] == parent and entry["parent_id"] == {}
            assert root not in str(result.content)
            children = {"parent_id": parent}
            command = {"tool_name": "list_filesystem_children", "arguments": children}
            listing = await client.call_tool("execute_tool", command)
            assert [item["id"] for item in listing.structured_content["nodes"]] == [node["id"]]
            assert (await client.read_resource(uri))[0].text == "first draft"
            await access.remove_grant(UUID(parent), direct)
            remaining = await client.call_tool("execute_tool", command)
            assert remaining.structured_content == {"nodes": []}
            with pytest.raises(MCPError, match="filesystem_permission_denied"):
                await client.read_resource(uri)
            await host.remove_memberships()
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("execute_tool", deferred)
            revoked = await client.call_tool("filesystem_browse", browse)
            assert revoked.structured_content["result"]["entries"] == []
            with pytest.raises(ToolError, match="filesystem_permission_denied"):
                await client.call_tool("list_filesystem_children", children)


async def test_service_skills_gate_protects_extension_and_discovered_snapshot_files(tmp_path: Path) -> None:
    async with _service(tmp_path, ServiceAdapter) as service:
        database = service.host.database
        source = await configure_skill_source(database)
        snapshots = DatabaseSkillSnapshotStore(database, registry=service.registry)
        preview = await preview_skill_snapshot(snapshots, source, "approved")
        approved = await snapshots.approve_candidate(str(source.id), preview.candidate_id)
        assert isinstance(approved, PublishedSkillSnapshot)
        ref = SkillRef(source_id=source.id, name="triage")
        grants = SkillGrantManagementService(database, AdministratorAccess("administrators"), registry=service.registry)
        state = await grants.read(AGENT_ADMIN, service.target)
        staged = await grants.replace(AGENT_ADMIN, service.target, state.etag, False, (ref,))
        base = f"skill://{source.id}/triage/"
        uri, file, manifest = base + "SKILL.md", base + "data/labels.bin", base + "_manifest"
        connection = transport(service.host.app, service.token)
        async with Client(connection, extensions=[SkillsClientExtension()]) as client:
            assert await client.list_skills() == []
            enabled = await grants.replace(AGENT_ADMIN, service.target, staged.etag, True, staged.direct)
            assert [skill.uri for skill in await client.list_skills(cache_mode="refresh")] == [uri]
            skill = await client.get_skill(uri)
            assert {resource.uri for resource in skill.resources} == {uri, file}
            expected = skill_source_snapshot("approved").skills[0]
            [entrypoint] = await client.read_resource(uri)
            assert isinstance(entrypoint, TextResourceContents) and entrypoint.text.encode() == expected.skill_md
            [listing] = await client.read_resource(manifest)
            assert isinstance(listing, TextResourceContents) and "data/labels.bin" in listing.text
            [asset] = await client.read_resource(file)
            assert isinstance(asset, BlobResourceContents) and b64decode(asset.blob) == expected.files[0].content

            disabled = await grants.replace(AGENT_ADMIN, service.target, enabled.etag, False, enabled.direct)
            assert disabled.direct == (ref,)
            assert await client.list_skills(cache_mode="refresh") == []
            with pytest.raises(MCPError, match="Unknown skill URI"):
                await client.get_skill(uri, cache_mode="refresh")
            for resource_uri in (uri, manifest, file):
                with pytest.raises(MCPError, match="not found or not authorized"):
                    await client.read_resource(resource_uri)
