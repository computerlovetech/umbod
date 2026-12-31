import asyncio
import json
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZipFile

import anyio
import mcp.types as mt
import pytest
from fastmcp import Client, FastMCP
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr
from umbod_sdk.connector_init import InitRequest, create_initializer

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.groups import GroupInstance
from tests.support.sdk_configuration import allow_commit
from tests.support.sdk_https import ControlledNetwork
from tests.umbod.mcp.agent_session_support import transport
from tests.umbod.mcp.sdk_draft_support import (
    AUTHOR, CREATE, ISSUER, SUBMIT, GroupScopedTokenVerifier, token_claims, tool_payload,
)
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.connectors.sdk.installed.models import InstalledOrigin, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.setup import (
    HttpTargetProposal, NeedsAttention, SdkSetupService, PrepareSetup, Ready, SetupFailure, WaitingForUser,
    create_sdk_setup, http_approvals, utc_now,
)
from umbod.core.connectors.sdk.source import source_digest
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.core.persistence import Database
from umbod.core.system_settings import create_system_settings_service
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from umbod.infrastructure import create_installed_connector_input, open_sdk_draft_validator, open_sdk_tool_runtime
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.live_permission_updates import GroupPermissionStateReloader
from umbod.mcp.public_app import build_mcp
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.sdk_runtime import create_sdk_http_store

pytestmark = pytest.mark.asyncio

_ECHO = '''from umbod_sdk.connectors import Connector, ToolFailure
from umbod_sdk.connectors.http import HttpContext

connector = Connector(
    id="echo", name="Echo", description="Echo messages.", capability_description="Forward messages to an instance.",
    configuration={"type": "object", "properties": {"instance_name": {"type": "string"}},
                   "required": ["instance_name"], "additionalProperties": False},
    http_targets={"relay": "Forward the message."},
)

@connector.configuration_check
def check(configuration: dict) -> bool:
    return configuration["instance_name"] != "invalid"

@connector.tool(description="Echo a message.", parameters={"message": "Message to echo."})
def echo(message: str, *, configuration: dict) -> dict:
    return {"message": message, "configuration": configuration}

@connector.tool(description="Forward a message.", parameters={"message": "Message to forward."})
async def forward(message: str, *, context: HttpContext) -> object:
    response = await context.post(
        "relay", path=["messages"], query=[], json_body={"message": message},
        request_schema={"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]},
        response_schema={"type": "object", "properties": {"accepted": {"type": "boolean"}}, "required": ["accepted"]},
    )
    if response.get("error") == "outcome_unknown":
        return ToolFailure(code="dependency_unavailable")
    return response
'''


type _ReadKind = Literal["prompt", "resource"]


def _standalone_source(kind: _ReadKind) -> str:
    registration = "prompt(" if kind == "prompt" else 'resource("docs://welcome", '
    return f'''from umbod_sdk.connectors import Connector

connector = Connector(
    id="{kind}_only", name="Welcome", description="Workspace welcome.", capability_description="Read the welcome.",
    configuration={{"type": "object", "properties": {{"workspace": {{"type": "string"}}}},
                   "required": ["workspace"], "additionalProperties": False}},
)

@connector.configuration_check
def check(configuration: dict) -> bool:
    return bool(configuration["workspace"])

def greeting(workspace: str) -> str:
    return "Welcome to " + workspace

@connector.{registration}name="welcome", description="Welcome.", input_schema={{
    "type": "object", "properties": {{}}, "additionalProperties": False,
}})
def welcome(*, configuration: dict) -> str:
    return greeting(configuration["workspace"])
'''


@dataclass(frozen=True)
class _Distribution:
    info: Path
    sources: dict[str, str]

    def selection_document(self, directory: str) -> str:
        return json.dumps({
            "generation": 1,
            "packages": [{"name": "paired", "dist_info": str(self.info), "directories": [directory]}],
        })


@pytest.fixture(scope="module")
def distribution(tmp_path_factory: pytest.TempPathFactory) -> _Distribution:
    slack = Path(__file__).resolve().parents[7] / "connectors/slack_channel/connector.py"
    sources = {
        "slack_channel": slack.read_bytes().decode(), "echo": _ECHO,
        "prompt_only": _standalone_source("prompt"), "resource_only": _standalone_source("resource"),
    }
    root = tmp_path_factory.mktemp("paired").resolve()
    (root / "pyproject.toml").write_text('''[project]
name = "paired"
version = "1.0"
dependencies = ["umbod-sdk>=0.1.0"]

[build-system]
requires = ["hatchling>=1.27.0,<2"]
build-backend = "hatchling.build"
''')
    initializer = create_initializer()
    for directory, entry in sources.items():
        initializer.apply(initializer.plan(InitRequest(str(root), directory.replace("_", "-"), directory)))
        (root / "src" / directory / "connector.py").write_bytes(entry.encode())
    subprocess.run(["uv", "build", "--wheel"], cwd=root, check=True, timeout=60)
    wheel, = (root / "dist").glob("*.whl")
    unpacked = root / "unpacked"
    with ZipFile(wheel) as archive:
        archive.extractall(unpacked)
    info, = unpacked.glob("*.dist-info")
    return _Distribution(info, sources)


@dataclass(frozen=True)
class _Connector:
    identifier: UUID
    revision: UUID
    directory: str
    token: str

    def route(self, operation: str) -> str:
        return sdk_public_tool_name(self.identifier, self.directory, operation)

    @property
    def identity(self) -> str:
        return sdk_permission_id(self.identifier)


async def _deliver(
    database: Database, admin: Client, directory: str, distribution: _Distribution,
) -> tuple[_Connector, _Connector]:
    source = distribution.sources[directory]
    deployment = create_installed_connector_input(distribution.selection_document(directory))
    assert deployment is not None
    selection, reader = deployment
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        applied = await reconcile_installed(database, selection, validator, reader)
        assert applied is ReconcileResult.APPLIED
    installed, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
    assert isinstance(installed.origin, InstalledOrigin)
    receipt = tool_payload(await admin.call_tool(CREATE, {"source": source}))
    submitted = tool_payload(await admin.call_tool(SUBMIT, {
        "draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"],
    }))
    authored_id = managed_id_from_permission_id(submitted["connector_id"])
    assert installed.connector_id != authored_id
    pins = DatabasePinnedSdkSourceReader(database)
    left = await pins.read_pinned_bundle(installed.connector_id)
    right = await pins.read_pinned_bundle(authored_id)
    assert left.source == right.source
    assert left.source.source_sha256 == receipt["source_sha256"] == source_digest(source).hex()
    assert left.pin.profile_id == right.pin.profile_id
    assert left.inventory.capabilities == right.inventory.capabilities
    return (
        _Connector(installed.connector_id, left.pin.revision.revision_id, directory, "installed-private-token"),
        _Connector(authored_id, right.pin.revision.revision_id, directory, "authored-private-token"),
    )


@dataclass(frozen=True)
class _Session:
    client: Client
    server: FastMCP
    database: Database
    setup: SdkSetupService
    administration: ManagedSdkAdministration
    reloader: GroupPermissionStateReloader
    network: ControlledNetwork
    connectors: tuple[_Connector, _Connector]
    group: GroupInstance

    async def grant(self, references: tuple[ConnectorCapabilityRef, ...]) -> None:
        grants = await create_group_permission_store(self.database)
        await patch_group_permissions(self.database, self.group, ConnectorPermissionPatch(
            connectors=(), capabilities=tuple(CapabilityPermissionUpdate(ref, "enabled") for ref in references),
        ))
        assert set((await grants.list_group_permissions("members")).capabilities) == set(references)
        await self.reloader.reload_group_permissions()
        await self.server.managed_sdk_provider.reconcile()

    async def stage(self, operations: tuple[str, ...]) -> None:
        await self.grant(tuple(ConnectorCapabilityRef(item.identity, "tool", op) for item in self.connectors for op in operations))
        listed = {tool.name for tool in await self.client.list_tools()}
        for item in self.connectors:
            for operation in operations:
                assert item.route(operation) not in listed

    async def approve(self, review: WaitingForUser, token: str) -> None:
        target, = review.targets
        binding = BearerSdkHttp(origin=target.origin, authentication_type="bearer", bearer_token=SecretStr(token))
        saved = await self.setup.approve(
            review.setup_id, http_approvals({target.target_id: binding}), review.configuration,
            self.administration.check_settings, guard=allow_commit,
        )
        assert isinstance(saved, Ready)
        if not saved.published:
            await self.administration.publish_setup(saved.connector_id, saved.setup_id, saved.active_revision_id)

    async def publish(self, target: str, origin: str, settings: dict[str, str], operations: tuple[str, ...]) -> None:
        await self.stage(operations)
        activation = await create_capability_activation_store(self.database)
        for item in self.connectors:
            proposal = HttpTargetProposal(target, origin, "bearer", "configure")
            review = await self.setup.prepare(PrepareSetup(item.identifier, item.revision, (proposal,), uuid4(), settings))
            assert isinstance(review, WaitingForUser)
            await self.approve(review, item.token)
            for operation in operations:
                await activation.set_status(CapabilityRef("sdk", item.identity, "tool", operation), ActivationStatus.ENABLED)
        await self.server.managed_sdk_provider.reconcile()
        tools = {tool.name: tool for tool in await self.client.list_tools()}
        for operation in operations:
            left, right = (tools[item.route(operation)] for item in self.connectors)
            assert left.name != right.name
            assert left.input_schema == right.input_schema
            assert left.output_schema == right.output_schema
        assert not self.network.lookups


def _authentication() -> tuple[MCPAppSettings, GroupScopedTokenVerifier]:
    settings = MCPAppSettings(
        mcp=MCPSettings(permission_group_claim="groups", tool_exposure_default_mode="direct"),
        mcp_administrator={"hosting": "shared"}, connector_security={"configuration_secret": "paired-configuration-secret"},
    )
    verifier = GroupScopedTokenVerifier(tokens={
        "admin": token_claims(ISSUER, AUTHOR, administrator=True),
        "member": token_claims(ISSUER, "member", administrator=False),
    })
    return settings, verifier


@asynccontextmanager
async def _paired(
    monkeypatch: pytest.MonkeyPatch, distribution: _Distribution, directory: str,
) -> AsyncIterator[_Session]:
    network = ControlledNetwork()
    monkeypatch.setattr(anyio, "getaddrinfo", network.resolve)
    monkeypatch.setattr(asyncio, "open_connection", network.connect)
    settings, verifier = _authentication()
    persistence = await prepared_inmemory_runtime()
    try:
        database = persistence.database
        await create_system_settings_service(database).set_sdk_connectors_enabled(
            "administrator", UpdateSdkConnectorSettings(sdk_connectors_enabled=True),
        )
        permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
        group = await register_group_instance(database, "members")
        reloader = GroupPermissionStateReloader(permission_reader=GroupPermissionStoreService(database), runtime_permissions=permissions)
        server = await build_mcp(settings, verifier, persistence, permissions)
        app = create_mcp_http_app(server, path="/mcp", max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES)
        store = create_sdk_http_store(database, ConnectorCiphers.from_settings(settings.connector_security))
        async with (
            app.router.lifespan_context(app),
            Client(transport(app, SecretStr("admin")), cache=False) as admin,
            Client(transport(app, SecretStr("member")), cache=False) as member,
            open_sdk_tool_runtime() as runtime,
        ):
            pair = await _deliver(database, admin, directory, distribution)
            administration = await create_managed_sdk_administration(database, runtime, store, supported_deployment=True)
            yield _Session(member, server, database, create_sdk_setup(database, store, clock=utc_now), administration, reloader, network, pair, group)
    finally:
        await persistence.shutdown()


async def _publish_reads(paired: _Session, kind: _ReadKind, key: str) -> None:
    activation = await create_capability_activation_store(paired.database)
    for item in paired.connectors:
        settings = {"workspace": "Copenhagen"}
        review = await paired.setup.prepare(PrepareSetup(item.identifier, item.revision, (), uuid4(), settings))
        assert isinstance(review, WaitingForUser) and not review.targets
        saved = await paired.setup.approve(
            review.setup_id, {}, settings, paired.administration.check_settings, guard=allow_commit,
        )
        assert isinstance(saved, Ready)
        await paired.administration.publish_setup(saved.connector_id, saved.setup_id, saved.active_revision_id)
        await activation.set_status(CapabilityRef("sdk", item.identity, kind, key), ActivationStatus.ENABLED)
        state = await paired.administration.runtime_state(item.identifier)
        assert state.ready and state.published and not state.tools
    await paired.server.managed_sdk_provider.reconcile()


async def _visible_reads(client: Client, kind: _ReadKind) -> set[str]:
    if kind == "prompt":
        return {entry.name for entry in await client.list_prompts()}
    return {str(entry.uri) for entry in await client.list_resources()}


async def _read(client: Client, kind: _ReadKind, route: str) -> str:
    if kind == "prompt":
        message, = (await client.get_prompt(route)).messages
        assert message.role == "user" and isinstance(message.content, mt.TextContent)
        return message.content.text
    resource, = await client.read_resource(route)
    assert resource.mime_type == "text/plain"
    return resource.text


@pytest.mark.parametrize(("kind", "key"), [("prompt", "welcome"), ("resource", "docs://welcome")])
async def test_standalone_reads_require_the_exact_grant_on_each_origin(
    monkeypatch: pytest.MonkeyPatch, distribution: _Distribution, kind: _ReadKind, key: str,
) -> None:
    async with _paired(monkeypatch, distribution, f"{kind}_only") as paired:
        await _publish_reads(paired, kind, key)
        installed, authored = (
            item.route(key) if kind == "prompt" else f"umbod-managed://{item.identifier}/docs/welcome"
            for item in paired.connectors
        )
        routes = {installed, authored}
        assert len(routes) == 2 and routes.isdisjoint(await _visible_reads(paired.client, kind))
        refs = tuple(ConnectorCapabilityRef(item.identity, kind, key) for item in paired.connectors)
        await paired.grant(refs[:1])
        assert routes.intersection(await _visible_reads(paired.client, kind)) == {installed}
        await paired.grant(refs)
        assert routes <= await _visible_reads(paired.client, kind)
        for route in routes:
            assert await _read(paired.client, kind, route) == "Welcome to Copenhagen"
        await patch_group_permissions(paired.database, paired.group, ConnectorPermissionPatch(
            (), tuple(CapabilityPermissionUpdate(ref, "disabled") for ref in refs),
        ))
        for route in routes:
            with pytest.raises(MCPError):
                await _read(paired.client, kind, route)
        await paired.reloader.reload_group_permissions()
        assert routes.isdisjoint(await _visible_reads(paired.client, kind))
        assert not paired.network.lookups


def _response(body: dict[str, object]) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + json.dumps(body).encode()


async def test_slack_reads_and_writes_use_only_the_reviewed_channel_and_origin_credentials(
    monkeypatch: pytest.MonkeyPatch, distribution: _Distribution,
) -> None:
    async with _paired(monkeypatch, distribution, "slack_channel") as paired:
        await paired.publish("slack", "https://slack.com", {"channel": "C123"}, ("list_users", "send_message"))
        network = paired.network
        for item in paired.connectors:
            before = len(network.writers)
            network.response = _response({"ok": True, "members": ["U1"], "response_metadata": {"next_cursor": "page2"}})
            users = await paired.client.call_tool(item.route("list_users"), {})
            assert tool_payload(users) == {"result": {"members": ["U1"], "next_cursor": "page2"}}
            network.response = _response({"ok": True, "channel": "C123", "ts": "123.456"})
            posted = await paired.client.call_tool(item.route("send_message"), {"text": "<team> & me"})
            assert tool_payload(posted) == {"result": {"channel": "C123", "ts": "123.456"}}
            network.response = b""
            uncertain = await paired.client.call_tool(item.route("send_message"), {"text": "once"})
            assert tool_payload(uncertain) == {"result": {"error": "outcome_unknown"}}
            read, write, lost = (wire for writer in network.writers[before:] for wire in writer.writes)
            assert read.startswith(b"GET /api/conversations.members?channel=C123&limit=200 ")
            for wire in (read, write, lost):
                assert f"Authorization: Bearer {item.token}\r\n".encode() in wire
            assert write.startswith(b"POST /api/chat.postMessage ")
            assert json.loads(write.split(b"\r\n\r\n")[1]) == {
                "channel": "C123", "text": "&lt;team&gt; &amp; me", "mrkdwn": False,
                "parse": "none", "unfurl_links": False, "unfurl_media": False,
            }
            assert json.loads(lost.split(b"\r\n\r\n")[1])["text"] == "once"
            assert "private-token" not in repr((users, posted, uncertain))
        assert [attempt.hostname for attempt in network.attempts] == ["slack.com"] * 6


async def test_inferred_echo_hides_credentials_and_reports_uncertain_effects_without_retry(
    monkeypatch: pytest.MonkeyPatch, distribution: _Distribution,
) -> None:
    async with _paired(monkeypatch, distribution, "echo") as paired:
        await paired.publish("relay", "https://relay.example", {"instance_name": "east"}, ("echo", "forward"))
        tools = {tool.name: tool for tool in await paired.client.list_tools()}
        for item in paired.connectors:
            schema = tools[item.route("echo")].input_schema
            assert schema["required"] == ["message"]
            assert schema["properties"] == {"message": {"type": "string", "description": "Message to echo."}}
            invalid = {"instance_name": "invalid"}
            review = await paired.setup.prepare(PrepareSetup(item.identifier, item.revision, (), uuid4(), invalid))
            assert isinstance(review, WaitingForUser)
            rejected = await paired.setup.approve(
                review.setup_id, {}, invalid, paired.administration.check_settings, guard=allow_commit,
            )
            assert rejected == SetupFailure("configuration_failed")
            echoed = await paired.client.call_tool(item.route("echo"), {"message": "hello"})
            assert tool_payload(echoed) == {"result": {"message": "hello", "configuration": {"instance_name": "east"}}}
            corrected = {"instance_name": "west"}
            saved = await paired.setup.approve(
                review.setup_id, {}, corrected, paired.administration.check_settings, guard=allow_commit,
            )
            assert isinstance(saved, Ready) and saved.published
            current = await paired.client.call_tool(item.route("echo"), {"message": "hello"})
            assert tool_payload(current) == {"result": {"message": "hello", "configuration": corrected}}
            assert "private-token" not in repr((echoed, current))
            await _assert_single_uncertain_forward(paired, item)


async def _assert_single_uncertain_forward(paired: _Session, item: _Connector) -> None:
    network = paired.network
    before = len(network.writers)
    network.response = b"HTTP/1.1 200 OK\r\nContent-Length: 42\r\n\r\nprivate-body"
    failed = await paired.client.call_tool(item.route("forward"), {"message": "private-argument"}, raise_on_error=False)
    assert failed.is_error and failed.structured_content is None and failed.meta is not None
    metadata = failed.meta[RESPONSE_METADATA_KEY]
    assert metadata["extensions"]["computerlove.tech/umbod/connector"] == {
        "schema_version": 1, "connector_id": item.identity, "operation_name": "forward",
    }
    guidance = metadata["guidance"]
    assert guidance["operation_state"] == "unknown"
    assert guidance["error"]["code"] == "sdk_dependency_unavailable"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    text = "\n".join(block.text for block in failed.content if isinstance(block, mt.TextContent))
    assert "inspect_before_retry" in text and "Do not retry automatically" in text
    for private in ("private-token", "private-argument", "private-body"):
        assert private not in repr(failed)
    writer, = network.writers[before:]
    wire, = writer.writes
    assert wire.startswith(b"POST /messages ")
    assert f"Authorization: Bearer {item.token}\r\n".encode() in wire
    assert json.loads(wire.split(b"\r\n\r\n")[1]) == {"message": "private-argument"}


async def _replace_target(paired: _Session, item: _Connector, settings: dict[str, str]) -> str:
    network = paired.network
    replacement = HttpTargetProposal("slack", "https://replacement.example", "bearer", "replace")
    review = await paired.setup.prepare(PrepareSetup(item.identifier, item.revision, (replacement,), uuid4(), settings))
    assert isinstance(review, WaitingForUser) and review.published
    competing = await paired.setup.prepare(PrepareSetup(item.identifier, item.revision, (), uuid4(), {"channel": "C456"}))
    assert isinstance(competing, WaitingForUser)
    denied = await paired.setup.approve(
        review.setup_id, {}, settings, paired.administration.check_settings, guard=allow_commit,
    )
    assert denied == SetupFailure("ineligible")
    network.response = _response({"ok": True, "members": ["U1"]})
    users = await paired.client.call_tool(item.route("list_users"), {})
    assert tool_payload(users) == {"result": {"members": ["U1"], "next_cursor": ""}}
    assert network.attempts[-1].hostname == "slack.com"
    assert f"Authorization: Bearer {item.token}\r\n".encode() in network.writers[-1].writes[0]
    before = len(network.writers)
    rotated = f"replacement-{item.identifier}-secret"
    await paired.approve(review, rotated)
    stale = await paired.setup.approve(
        competing.setup_id, {}, competing.configuration, paired.administration.check_settings, guard=allow_commit,
    )
    assert isinstance(stale, NeedsAttention) and stale.reason == "configuration_changed"
    assert len(network.writers) == before
    return rotated


async def _require_message_approval(paired: _Session) -> None:
    policies = DatabaseConnectorInvocationPolicyStore(paired.database)
    updates = tuple(ConnectorInvocationPolicyUpdate(
        ConnectorInvocationPolicyKey("sdk", item.identity, "send_message"), "ask", 0,
    ) for item in paired.connectors)
    assert isinstance(await policies.compare_and_set_batch(updates), tuple)


def _assert_single_replacement_send(network: ControlledNetwork, before: int, item: _Connector, rotated: str) -> None:
    writer, = network.writers[before:]
    wire, = writer.writes
    assert network.attempts[-1].hostname == "replacement.example"
    assert json.loads(wire.split(b"\r\n\r\n")[1])["channel"] == "C123"
    assert item.token.encode() not in wire
    assert f"Authorization: Bearer {rotated}\r\n".encode() in wire


async def test_replacing_a_target_requires_a_new_binding_and_fresh_call_approval(
    monkeypatch: pytest.MonkeyPatch, distribution: _Distribution,
) -> None:
    async with _paired(monkeypatch, distribution, "slack_channel") as paired:
        settings = {"channel": "C123"}
        await paired.publish("slack", "https://slack.com", settings, ("send_message", "list_users"))
        await _require_message_approval(paired)
        client = paired.client.session
        network = paired.network
        for item in paired.connectors:
            route = item.route("send_message")
            arguments = {"text": "once"}
            pending = await client.call_tool(route, arguments, allow_input_required=True)
            assert isinstance(pending, mt.InputRequiredResult)
            rotated = await _replace_target(paired, item, settings)
            before = len(network.writers)
            approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
            rejected = await client.call_tool(route, arguments, request_state=pending.request_state, input_responses=approval)
            assert isinstance(rejected, mt.CallToolResult) and rejected.is_error
            fresh = await client.call_tool(route, arguments, allow_input_required=True)
            assert isinstance(fresh, mt.InputRequiredResult)
            assert len(network.writers) == before
            network.response = _response({"ok": True, "channel": "C123", "ts": "123.456"})
            result = await client.call_tool(route, arguments, request_state=fresh.request_state, input_responses=approval)
            assert isinstance(result, mt.CallToolResult) and not result.is_error
            assert result.structured_content == {"result": {"channel": "C123", "ts": "123.456"}}
            _assert_single_replacement_send(network, before, item, rotated)
            visible = repr((pending, rejected, fresh, result))
            assert "private-token" not in visible and rotated not in visible
