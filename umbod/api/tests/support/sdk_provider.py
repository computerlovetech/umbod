from __future__ import annotations

from hashlib import sha256
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx2
from mcp.client.extension import advertise
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from umbod_sdk.connectors.uploaded_file import UploadedFile
import pytest
from tests.support.sdk_configuration import put_binding, save_settings
from tests.support.mcp_http import streaming_transport
from tests.support.sdk_inputs import task_schema
from fastmcp import Client, FastMCP
from fastmcp.client.elicitation import ElicitationHandler
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken, AuthProvider, TokenVerifier
from fastmcp.server.auth.providers.google import GoogleProvider
from pydantic import JsonValue, SecretStr
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send
from umbod_sdk.connectors.api.http import HttpPostRequest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions, register_group_with_grants
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.group_grants.models import AgentGrantTarget
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupInstance
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.sdk import SdkPermissionCatalog
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.connectors.sdk.targets import HttpBinding, TargetBinding
from umbod.core.connectors.sdk.contracts import SdkToolResult, PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation.models import validated_manifest_snapshot
from umbod.core.connectors.sdk.managed.configuration_schema import inactive_connector_snapshot
from umbod.core.connectors.sdk.source import ConnectorSource, source_digest
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
)
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp, SdkHttpAuthenticationKey
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    SdkConnectorSubmission,
)
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.readiness import ManagedSdkReadiness
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.validation import json_snapshot, read_manifest
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyUpdate,
    InvocationPolicyMode,
)
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore, read_ask_policy_keys
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from tests.support.provider_group_mappings import set_mappings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.mcp.auth.agent_tokens import create_public_managed_auth
from umbod.mcp.auth.transport import AuthenticatedMcpTransport, UnauthenticatedMcpTransport
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST
from umbod.mcp.connectors.sdk.code_names import sdk_code_function
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.live_permission_updates import GroupPermissionStateReloader
from umbod.mcp.public_app import build_mcp_with_adapters
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.settings import MCPAppSettings, MCPSettings, OIDCSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


_HTTP_TARGET = ManagedHttpTargetDeclaration(target_id="slack", description="Read membership")
HTTP_SECRET = "test-shared-sdk-configuration-secret"
HTTP_TOKEN = "test-bot-token"
HTTP_AUTHENTICATION = BearerSdkHttp(
    origin="https://slack.com", authentication_type="bearer", bearer_token=SecretStr(HTTP_TOKEN),
)
HTTP_REQUEST = HttpPostRequest("slack", "POST", ("api", "chat.postMessage"), (), "status", b'{"channel":"C123","text":"Hello"}')
GROUP = "greetings"
_ISSUER = "https://accounts.google.com"
PARAMETERIZED_OPERATIONS = ("read-item", "read_item", "Read_item")
OPERATIONS = ("hallo_world", "sibling", *PARAMETERIZED_OPERATIONS)
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
_SETTINGS_SCHEMA = {**SCHEMA, "properties": {"workspace": {"type": "string"}}}
ARGUMENT_SCHEMA = {
    "type": "object", "properties": {"item-value": {"type": "string"}, "arguments": {"type": "boolean"}},
    "required": ["item-value"], "additionalProperties": False,
}
type Inventory = Literal["tools", "mixed", "reads", "results", "tasks"]
OUTPUTS: dict[str, JsonValue] = {
    "object": {"success": False, "error": {"code": "conflict"}, "result": 1},
    "array": [1, False, None], "string": "value", "number": 0.25, "boolean": False, "null": None,
}


def _manifest(targets: tuple[ManagedHttpTargetDeclaration, ...], inventory: Inventory) -> dict[str, Any]:
    argument_schema = task_schema() if inventory == "tasks" else ARGUMENT_SCHEMA
    tools = [
        {
            "operation_name": name, "description": f"Run {name}", "handler_id": f"tool:{name}",
            "input_schema": argument_schema if name in PARAMETERIZED_OPERATIONS else SCHEMA,
        }
        for name in OPERATIONS
    ]
    manifest: dict[str, Any] = {
        "manifest_version": 2, "connector_id": "greeting", "display_name": "Greeting",
        "description": "Returns a greeting", "capability_description": "Authored greeting handbook",
        "configuration_check_handler_id": "configuration_check",
        "http_targets": {target.target_id: target.description for target in targets},
        "configuration_schema": _SETTINGS_SCHEMA, "tools": tools,
    }
    if inventory == "results":
        tools.extend({
            "operation_name": f"result_{kind}", "description": f"Return {kind}",
            "handler_id": f"tool:result_{kind}", "input_schema": SCHEMA, "output_schema": {"type": kind},
        } for kind in OUTPUTS)
    if inventory in ("tools", "results", "tasks"):
        return manifest
    manifest.update(
        manifest_version=3,
        prompts=[{
            "name": "hallo_world", "description": "Greeting prompt", "handler_id": "prompt:hallo_world",
            "input_schema": SCHEMA,
        }],
        resources=[
            {"name": "hello", "description": "Greeting resource", "handler_id": "resource:hello",
             "uri_template": "hello://world", "input_schema": SCHEMA},
            {"name": "person", "description": "Greeting template", "handler_id": "resource:person",
             "uri_template": "hello://world/{person}", "input_schema": {
                 **SCHEMA, "properties": {"person": {"type": "string"}}, "required": ["person"],
             }},
        ],
    )
    if inventory == "reads":
        manifest["tools"] = []
    else:
        tools.append({
            "operation_name": "upload", "description": "Upload PDF", "handler_id": "tool:upload",
            "input_schema": SCHEMA, "upload": "document",
        })
    return manifest


type Exposure = Literal["direct", "deferred", "codemode"]


class _Runtime:
    def __init__(self, targets: tuple[ManagedHttpTargetDeclaration, ...], inventory: Inventory) -> None:
        self.targets = targets
        self.manifest = _manifest(targets, inventory)
        self.maximum_bytes = 0
        self.prepared_sources: list[ConnectorSource] = []
        self.invocations: list[str] = []
        self.results: dict[str, SdkToolResult] = {}
        self.before_prepare: Callable[[], Awaitable[None]] | None = None
        self.after_invoke: Callable[[], Awaitable[None]] | None = None

    @asynccontextmanager
    async def open(self, *, maximum_uploaded_file_bytes: int) -> AsyncIterator[_Runtime]:
        self.maximum_bytes = maximum_uploaded_file_bytes
        yield self

    def snapshot(self) -> InactiveConnectorSnapshot:
        return inactive_connector_snapshot(validated_manifest_snapshot(read_manifest(self.manifest)))

    async def prepare(self, source: ConnectorSource) -> PreparedSdkConnector:
        self.prepared_sources.append(source)
        if self.before_prepare is not None:
            await self.before_prepare()
        return PreparedSdkConnector(source, source_digest(source), json_snapshot(self.manifest))

    async def invoke_upload(
        self, connector: PreparedSdkConnector, operation: str, configuration: dict[str, JsonValue],
        file: UploadedFile, *bindings: TargetBinding,
    ) -> SdkToolResult:
        self.invocations.append(operation)
        return sha256(file.read()).hexdigest()

    async def render_prompt(
        self, connector: PreparedSdkConnector, name: str, configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue], *bindings: TargetBinding,
    ) -> str:
        self.invocations.append(f"prompt:{name}")
        return "Prompt greeting"

    async def read_resource(
        self, connector: PreparedSdkConnector, uri: str, configuration: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> JsonValue:
        self.invocations.append(uri)
        return uri

    async def check_configuration(
        self,
        connector: PreparedSdkConnector,
        configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        return ConnectorConfigurationCheckResult(valid=configuration.keys() <= {"workspace"})

    async def invoke_tool(
        self,
        connector: PreparedSdkConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        *bindings: TargetBinding,
    ) -> SdkToolResult:
        bind, = bindings
        binding = bind(connector.manifest).invocation.binding
        assert isinstance(binding, HttpBinding)
        assert binding.approved_targets == {target.target_id for target in self.targets}
        self.invocations.append(operation)
        if self.after_invoke is not None:
            await self.after_invoke()
        if self.targets:
            assert configuration == {}
            return (await binding.transport.send(HTTP_REQUEST)).status
        if "workspace" in configuration:
            return configuration["workspace"]
        if operation in self.results:
            return self.results[operation]
        if operation in PARAMETERIZED_OPERATIONS:
            return {"operation": operation, "arguments": arguments}
        return "Hallo, world!"


class _BearerVerifier(TokenVerifier):
    def __init__(self, member_groups: tuple[str, ...]) -> None:
        super().__init__(base_url="http://localhost")
        self._member_groups = member_groups

    async def verify_token(self, token: str) -> AccessToken | None:
        if token not in ("verified-member", "verified-ungranted"):
            return None
        return AccessToken(
            token=token, client_id="member", scopes=[],
            claims={"sub": "member", "groups": list(self._member_groups) if token == "verified-member" else []},
        )


async def _submitted_connector(database: Database, guest: _Runtime) -> UUID:
    source = "pinned source"
    revision = DraftRevision(
        DraftReceipt(uuid4(), uuid4(), source_digest(source).hex()), source
    )
    author = DraftAuthor("issuer", "author")
    await DatabaseDraftStore(database).create(AdministratorDraftAuthor(author), revision)
    submitted = await DatabaseManagedConnectorStore(database).submit(
        SdkConnectorSubmission(
            revision.receipt,
            "offline",
            guest.snapshot(),
            submitted_by=author,
        )
    )
    assert isinstance(submitted, ManagedConnectorReceipt)
    connector_id = submitted.connector_id
    await save_settings(database, connector_id, {})
    if guest.targets:
        store = DatabaseSdkHttpAuthenticationStore(database, AuthenticatedTextCipher(HTTP_SECRET), bearer_encryption_available=True)
        for target in guest.targets:
            key = SdkHttpAuthenticationKey(connector_id, revision.receipt.revision_id, target.target_id)
            await put_binding(database, store, key, HTTP_AUTHENTICATION)
    assert await ManagedSdkReadiness(
        DatabasePinnedSdkSourceReader(database),
        guest,
        DatabaseManagedSdkReadinessStore(database),
    ).recheck(connector_id) == "ready"
    guest.prepared_sources.clear()
    identity = sdk_permission_id(connector_id)
    publishing = await create_connector_publishing_store(database)
    await publishing.publish_connector(identity)
    activation = await create_capability_activation_store(database)
    for kind, key in guest.snapshot().capabilities.identities:
        if key == "upload":
            continue
        await activation.set_status(
            CapabilityRef("sdk", identity, kind, key),
            ActivationStatus.ENABLED,
        )
    return connector_id


@dataclass(frozen=True)
class Session:
    client: Client
    server: FastMCP
    database: Database
    group: GroupInstance
    guest: _Runtime
    connector_id: UUID
    other_ids: tuple[UUID, ...]
    refresh_permissions: Callable[[], Awaitable[bool]]

    async def grant_capabilities(self, *refs: ConnectorCapabilityRef) -> None:
        await patch_group_permissions(self.database, self.group, ConnectorPermissionPatch(
            connectors=(), capabilities=tuple(CapabilityPermissionUpdate(ref, "enabled") for ref in refs),
        ))
        await self.refresh_permissions()

    async def replace_agent_grants(self, revision: int, *refs: ConnectorCapabilityRef) -> None:
        access = AdministratorAccess("administrators")
        principal = AdministratorPrincipal(memberships=("administrators",))
        credentials = create_agent_credential_service(self.database, access, registry=DEFAULT_TARGET_REGISTRY)
        agent, = await credentials.list_agents(principal)
        catalog = SdkPermissionCatalog(DatabaseManagedConnectorCatalogStore(self.database))
        service = ConnectorGrantManagementService(self.database, access, catalog, registry=DEFAULT_TARGET_REGISTRY)
        target = AgentGrantTarget(kind="agent", agent_id=agent.agent_id)
        await service.replace(principal, target, revision, refs)

    def public_name(self, operation: str) -> str:
        return sdk_public_tool_name(self.connector_id, "greeting", operation)

    def code_name(self, operation: str) -> str:
        return sdk_code_function(self.connector_id, "greeting", operation)

    async def execute_code(self, code: str) -> dict[str, Any]:
        result = await self.client.call_tool("execute_code", {"code": code})
        assert result.structured_content is not None
        return result.structured_content

    @property
    def permission_id(self) -> str:
        return sdk_permission_id(self.connector_id)


def _transport(
    app: Starlette, bearer: str, scoped_message: Callable[[], bool], ungranted_message: Callable[[], bool],
) -> StreamableHttpTransport:
    async def marked_request(scope: Scope, receive: Receive, send: Send) -> None:
        if scoped_message():
            scope = {**scope, CONNECTOR_SCOPED_HTTP_REQUEST: True}
        if ungranted_message():
            headers = [pair for pair in scope["headers"] if pair[0] != b"authorization"]
            scope = {**scope, "headers": [*headers, (b"authorization", b"Bearer verified-ungranted")]}
        await app(scope, receive, send)

    def create_http_client(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=marked_request), **options)

    return StreamableHttpTransport(
        "http://localhost/mcp",
        headers={"Authorization": f"Bearer {bearer}"},
        httpx_client_factory=create_http_client,
    )


@asynccontextmanager
async def _modern_transport(
    app: Starlette, bearer: str, scoped_message: Callable[[], bool], ungranted_message: Callable[[], bool],
) -> AsyncIterator[StreamableHttpTransport]:
    async with app.router.lifespan_context(app):
        yield _transport(app, bearer, scoped_message, ungranted_message)


def _oidc_verifier(monkeypatch: pytest.MonkeyPatch) -> GoogleProvider:
    provider = GoogleProvider(
        client_id="sdk-test.apps.googleusercontent.com",
        client_secret="test-only-secret",
        base_url="http://localhost",
        jwt_signing_key="a" * 32,
    )

    async def verify(token: str) -> AccessToken:
        return AccessToken(
            token=token,
            client_id="member",
            scopes=provider.required_scopes,
            claims={"iss": _ISSUER, "groups": ["external-greetings"]},
        )

    monkeypatch.setattr(provider, "verify_token", verify)
    return provider


@asynccontextmanager
async def session(
    monkeypatch: pytest.MonkeyPatch,
    grant: Literal["all_tools", "exact"],
    caller: Literal["member", "agent", "oidc"] = "member",
    *,
    member_groups: tuple[str, ...] = (GROUP,),
    scoped_message: Callable[[], bool] = lambda: False,
    ungranted_message: Callable[[], bool] = lambda: False,
    exposure: Exposure = "direct",
    anonymous: bool = False,
    mode: Literal["auto", "legacy"] = "auto",
    elicitation_handler: ElicitationHandler | None = None,
    live_http: bool = False,
    second_provider: bool = False,
    inventory: Inventory = "tools",
) -> AsyncIterator[Session]:
    persistence = await prepared_inmemory_runtime()
    try:
        database = persistence.database
        guest = _Runtime((
            _HTTP_TARGET, ManagedHttpTargetDeclaration(target_id="audit", description="Audit membership"),
        ) if live_http else (), inventory)
        monkeypatch.setattr(
            "umbod.mcp.public_app.open_sdk_tool_runtime", guest.open
        )
        connector_id = await _submitted_connector(database, guest)
        identity = sdk_permission_id(connector_id)
        other_ids = (await _submitted_connector(database, guest),) if second_provider else ()
        default_mode = "code_mode" if exposure == "codemode" else exposure
        if inventory == "reads":
            group = await register_group_instance(database, GROUP)
        else:
            operations = OPERATIONS if grant == "all_tools" else ("hallo_world",)
            if inventory == "results" and grant == "all_tools":
                operations = (*operations, *(f"result_{kind}" for kind in OUTPUTS))
            group = await register_group_with_grants(
                database, GROUP, (), tuple(ConnectorCapabilityRef(identity, "tool", name) for name in operations),
            )
        oauth = _BearerVerifier(member_groups)
        auth: AuthProvider = oauth
        bearer = "verified-member"
        settings = MCPAppSettings(
            mcp=MCPSettings(permission_group_claim="groups", tool_exposure_default_mode=default_mode, maximum_uploaded_file_bytes=8),
            connector_security={"configuration_secret": HTTP_SECRET},
        )
        if caller == "oidc":
            auth = _oidc_verifier(monkeypatch)
            settings = MCPAppSettings(
                mcp=MCPSettings(auth_mode="oidc", permission_group_claim="groups", tool_exposure_default_mode=default_mode),
                oidc=OIDCSettings(issuer_url=_ISSUER),
                connector_security={"configuration_secret": HTTP_SECRET},
            )
            mappings = create_provider_group_mappings_service(database)
            await set_mappings(
                mappings,
                (
                    ProviderGroupMapping(
                        external_value="external-greetings", group_id=GROUP
                    ),
                ),
            )
        if caller == "agent":
            service = create_agent_credential_service(
                database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY
            )
            principal = AdministratorPrincipal(memberships=("administrators",))
            issued = await service.create(
                principal,
                CreateAgent(
                    display_name="Greeting agent",
                    memberships=(group,),
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                ),
            )
            auth = create_public_managed_auth(
                oauth, database, DEFAULT_IDENTITIES
            )
            bearer = issued.token.get_secret_value()
        permissions = InMemoryGroupConnectorToolPermissions(
            group_claim_fields=("groups",)
        )
        reloader = GroupPermissionStateReloader(
            permission_reader=GroupPermissionStoreService(database),
            runtime_permissions=permissions,
        )
        await reloader.reload_group_permissions()
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        server = await build_mcp_with_adapters(
            settings,
            UnauthenticatedMcpTransport() if anonymous else AuthenticatedMcpTransport(auth),
            persistence,
            group_permission_runtime_state=permissions,
            telemetry=create_configured_mcp_telemetry(settings),
            downstream_client_factory=await create_configured_downstream_client_factory(
                settings, database,
                ciphers=ciphers,
            ),
            ciphers=ciphers,
            registry=DEFAULT_TARGET_REGISTRY,
        )
        if not anonymous:
            await server.managed_sdk_provider.reconcile()
            server.caller_snapshot_middleware.replace_ask_policies(await read_ask_policy_keys(database))
        app = create_mcp_http_app(
            server,
            path="/mcp",
            max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        )
        transport = (
            streaming_transport(app, bearer) if mode == "legacy"
            else _modern_transport(app, bearer, scoped_message, ungranted_message)
        )
        async with transport as connection, Client(
            connection, mode=mode, elicitation_handler=elicitation_handler, cache=False,
            extensions=[advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})] if inventory == "mixed" else [],
        ) as client:
            yield Session(
                client,
                server,
                database,
                group,
                guest,
                connector_id,
                other_ids,
                reloader.reload_group_permissions,
            )
    finally:
        await persistence.shutdown()


async def set_policy(
    session: Session,
    operation: str,
    mode: InvocationPolicyMode,
    expected_revision: int,
) -> int:
    store = DatabaseConnectorInvocationPolicyStore(session.database)
    result = await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
        ConnectorInvocationPolicyKey("sdk", session.permission_id, operation),
        mode,
        expected_revision,
    ),))
    assert isinstance(result, tuple)
    (policy,) = result
    return policy.revision


def tool_call(
    session: Session,
    exposure: Literal["direct", "deferred"],
    operation: str,
    arguments: dict[str, JsonValue],
) -> tuple[str, dict[str, JsonValue]]:
    name = session.public_name(operation)
    if exposure == "deferred":
        return "execute_tool", {"tool_name": name, "arguments": arguments}
    return name, arguments
