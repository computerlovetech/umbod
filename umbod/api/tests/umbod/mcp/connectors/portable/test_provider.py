from __future__ import annotations

from asyncio import create_task, sleep, timeout
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from socket import socket
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx2
import mcp.types as mt
import pytest
import uvicorn
from fastmcp import Client, FastMCP
from fastmcp.client.elicitation import ElicitationHandler, ElicitResult
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, AuthProvider, TokenVerifier
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.context import Context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from fastmcp.tools.base import Tool
from mcp.shared.exceptions import MCPError
from pydantic import JsonValue, SecretStr
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send
from umbod_sdk.connectors.api.http import HttpPostRequest, HttpRequest, HttpTransport, RawHttpResponse

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.operations import AdministratorAccess
from umbod.core.agent_tokens import (
    CreateAgent,
    create_agent_credential_service,
    create_agent_credential_verifier,
)
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.capabilities.descriptions import (
    ClearCapabilityDescriptionOverride,
    ConnectorCapabilityDescriptionKey,
    SetCapabilityDescriptionOverride,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
)
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.portable.contracts import (
    PortableFailureCode,
    PortableHttpAccess,
    PortableToolFailure,
    PortableToolResult,
    PreparedPortableConnector,
)
from umbod.core.connectors.portable.draft_validation.models import (
    PortableToolDescription,
)
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
    PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed.catalog_store import (
    DatabaseManagedConnectorCatalogStore,
)
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp,
    PortableHttpAuthenticationKey,
    UnauthenticatedPortableHttp,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.models import (
    InactiveConnectorSnapshot,
    ManagedConnectorReceipt,
    ManagedHttpTargetDeclaration,
    PortableConnectorSubmission,
)
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
    EffectivePortablePin,
    PinnedPortableBundle,
)
from umbod.core.connectors.portable.managed.readiness import ManagedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_store import (
    DatabaseManagedPortableReadinessStore,
)
from umbod.core.connectors.portable.managed.revision_application import PreparedRevisionSwitch
from umbod.core.connectors.portable.managed.revision_application_store import DatabaseRevisionApplicationStore
from umbod.core.connectors.portable.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.tool_names import portable_public_tool_name
from umbod.core.connectors.portable.ports import PortableExecutionError, PortableOutputError
from umbod.core.connectors.portable.validation import json_snapshot
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.failure_evidence import InvocationExceptionEvidence
from umbod.core.invocation.policy import (
    ConnectorInvocationDenied,
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyUpdate,
    InvocationPolicyMode,
)
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings import create_system_settings_service
from umbod.core.system_settings.models import UpdatePortableConnectorSettings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    create_provider_group_mappings_service,
)
from umbod.mcp.auth.agent_tokens import create_public_agent_auth
from umbod.mcp.auth.transport import AuthenticatedMcpTransport, UnauthenticatedMcpTransport
from umbod.mcp.connector_scope import (
    CONNECTOR_SCOPED_HTTP_REQUEST,
    reset_request_connector_scope,
    set_request_connector_scope,
)
from umbod.mcp.connectors.native.approval import require_supported_connector_approval_protocol
from umbod.mcp.connectors.native.tools.discovery.search import ConnectorToolSearchCandidate
from umbod.mcp.connectors.portable import execution as portable_execution, http_execution
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.live_permission_updates import (
    DatabaseGroupPermissionReader,
    GroupPermissionStateReloader,
)
from umbod.mcp.public_app import build_mcp_with_adapters
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.mcp.runtime_adapters import (
    create_configured_downstream_client_factory,
)
from umbod.mcp.settings import MCPAppSettings, MCPSettings, OIDCSettings
from umbod.mcp.signals.events import (
    McpToolInvocationEvent,
    McpToolInvocationFailed,
    McpToolInvocationFailureCategory,
)
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


_HTTP_TARGET = ManagedHttpTargetDeclaration(target_id="slack", description="Read membership")
_HTTP_SECRET = "test-shared-portable-configuration-secret"
_HTTP_TOKEN = "test-bot-token"
_HTTP_AUTHENTICATION = BearerPortableHttp(
    origin="https://slack.com", authentication_type="bearer", bearer_token=SecretStr(_HTTP_TOKEN),
)
_HTTP_REQUEST = HttpPostRequest("slack", "POST", ("api", "chat.postMessage"), (), "status", b'{"channel":"C123","text":"Hello"}')
_GROUP = "greetings"
_ISSUER = "https://accounts.google.com"
_PARAMETERIZED_OPERATIONS = ("read-item", "read_item", "Read_item")
_OPERATIONS = ("hallo_world", "sibling", *_PARAMETERIZED_OPERATIONS)
_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
_ARGUMENT_SCHEMA = {
    "type": "object", "properties": {"item-value": {"type": "string"}},
    "required": ["item-value"], "additionalProperties": False,
}
_DESCRIPTORS = tuple(
    PortableToolDescription(
        operation_name=name, description=f"Run {name}",
        input_schema=_ARGUMENT_SCHEMA if name in _PARAMETERIZED_OPERATIONS else _SCHEMA,
    )
    for name in _OPERATIONS
)
type Exposure = Literal["direct", "deferred", "codemode"]


class _Runtime:
    def __init__(self, targets: tuple[ManagedHttpTargetDeclaration, ...]) -> None:
        self.targets = targets
        self.prepared_sources: list[str] = []
        self.invocations: list[str] = []
        self.results: dict[str, PortableToolResult] = {}
        self.before_prepare: Callable[[], Awaitable[None]] | None = None
        self.after_invoke: Callable[[], Awaitable[None]] | None = None

    @asynccontextmanager
    async def open(self) -> AsyncIterator[_Runtime]:
        yield self

    async def prepare(self, source: str) -> PreparedPortableConnector:
        self.prepared_sources.append(source)
        if self.before_prepare is not None:
            await self.before_prepare()
        manifest = {
            "manifest_version": 2,
            "http_targets": {target.target_id: target.description for target in self.targets},
            "configuration_schema": _SCHEMA,
            "tools": [
                {**tool.model_dump(), "handler_id": f"tool:{tool.operation_name}"}
                for tool in _DESCRIPTORS
            ],
        }
        return PreparedPortableConnector(
            source, sha256(source.encode()).digest(), json_snapshot(manifest)
        )

    async def check_configuration(
        self,
        connector: PreparedPortableConnector,
        configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        return ConnectorConfigurationCheckResult(valid=not configuration)

    async def invoke_tool(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
    ) -> PortableToolResult:
        assert not access.approved_targets
        self.invocations.append(operation)
        if self.after_invoke is not None:
            await self.after_invoke()
        if operation in self.results:
            return self.results[operation]
        if operation in _PARAMETERIZED_OPERATIONS:
            return {"operation": operation, "arguments": arguments}
        return "Hallo, world!"

    async def invoke_tool_with_transport(
        self,
        connector: PreparedPortableConnector,
        operation: str,
        configuration: dict[str, JsonValue],
        arguments: dict[str, JsonValue],
        access: PortableHttpAccess,
        transport: HttpTransport,
    ) -> JsonValue:
        assert access.approved_targets == {target.target_id for target in self.targets}
        assert configuration == {}
        self.invocations.append(operation)
        if self.after_invoke is not None:
            await self.after_invoke()
        return (await transport.send(_HTTP_REQUEST)).status


class _BearerVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        if token not in ("verified-member", "verified-ungranted"):
            return None
        return AccessToken(
            token=token, client_id="member", scopes=[],
            claims={"sub": "member", "groups": [_GROUP] if token == "verified-member" else []},
        )


async def _submitted_connector(database: Database, guest: _Runtime) -> UUID:
    source = "pinned source"
    revision = DraftRevision(
        DraftReceipt(uuid4(), uuid4(), sha256(source.encode()).hexdigest()), source
    )
    author = DraftAuthor("issuer", "author")
    await DatabaseDraftStore(database).create(AdministratorDraftAuthor(author), revision)
    submitted = await DatabaseManagedConnectorStore(database).submit(
        PortableConnectorSubmission(
            revision.receipt,
            "offline",
            InactiveConnectorSnapshot(
                "greeting",
                "Greeting",
                "Returns a greeting",
                json_snapshot(_SCHEMA),
                _DESCRIPTORS,
                capability_description="Authored greeting handbook",
                http_targets=guest.targets,
            ),
            submitted_by=author,
        )
    )
    assert isinstance(submitted, ManagedConnectorReceipt)
    connector_id = submitted.connector_id
    if guest.targets:
        await DatabasePortableHttpAuthenticationStore(database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True).put(
            PortableHttpAuthenticationKey(connector_id, revision.receipt.revision_id, _HTTP_TARGET.target_id), _HTTP_AUTHENTICATION,
        )
    catalog = DatabaseManagedConnectorCatalogStore(database)
    await catalog.replace_configuration(connector_id, {})
    assert await ManagedPortableReadiness(
        DatabasePinnedPortableSourceReader(database),
        guest,
        DatabaseManagedPortableReadinessStore(database),
    ).recheck(connector_id) == "ready"
    guest.prepared_sources.clear()
    identity = portable_permission_id(connector_id)
    publishing = await create_connector_publishing_store(database)
    await publishing.publish_connector(identity)
    activation = await create_capability_activation_store(database)
    for operation in _OPERATIONS:
        await activation.set_status(
            CapabilityRef("portable", identity, "tool", operation),
            ActivationStatus.ENABLED,
        )
    return connector_id


@dataclass(frozen=True)
class _Session:
    client: Client
    server: FastMCP
    database: Database
    guest: _Runtime
    connector_id: UUID
    refresh_permissions: Callable[[], Awaitable[bool]]

    def public_name(self, operation: str) -> str:
        return portable_public_tool_name(self.connector_id, operation)

    def code_name(self, operation: str) -> str:
        return f"umbod_portable_{self.connector_id.hex}_{operation.encode('ascii').hex()}"

    async def execute_code(self, code: str) -> dict[str, Any]:
        result = await self.client.call_tool("execute_code", {"code": code})
        assert result.structured_content is not None
        return result.structured_content

    @property
    def permission_id(self) -> str:
        return portable_permission_id(self.connector_id)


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
async def _legacy_transport(app: Starlette, bearer: str) -> AsyncIterator[StreamableHttpTransport]:
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        task = create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Legacy MCP HTTP failed to start")
                await sleep(0.01)
            yield StreamableHttpTransport(
                f"http://127.0.0.1:{listener.getsockname()[1]}/mcp",
                headers={"Authorization": f"Bearer {bearer}"},
            )
        finally:
            server.should_exit = True
            await task


@asynccontextmanager
async def _modern_transport(
    app: Starlette, bearer: str, scoped_message: Callable[[], bool], ungranted_message: Callable[[], bool],
) -> AsyncIterator[StreamableHttpTransport]:
    async with app.router.lifespan_context(app):
        yield _transport(app, bearer, scoped_message, ungranted_message)


def _oidc_verifier(monkeypatch: pytest.MonkeyPatch) -> GoogleProvider:
    provider = GoogleProvider(
        client_id="portable-test.apps.googleusercontent.com",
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
async def _session(
    monkeypatch: pytest.MonkeyPatch,
    grant: Literal["connector", "exact"],
    caller: Literal["member", "agent", "oidc"] = "member",
    *,
    stateless: bool = True,
    scoped_message: Callable[[], bool] = lambda: False,
    ungranted_message: Callable[[], bool] = lambda: False,
    exposure: Exposure = "direct",
    anonymous: bool = False,
    mode: Literal["auto", "legacy"] = "auto",
    elicitation_handler: ElicitationHandler | None = None,
    live_http: bool = False,
) -> AsyncIterator[_Session]:
    persistence = await prepared_inmemory_runtime()
    try:
        database = persistence.database
        guest = _Runtime((_HTTP_TARGET,) if live_http else ())
        monkeypatch.setattr(
            "umbod.mcp.public_app.open_portable_tool_runtime", guest.open
        )
        connector_id = await _submitted_connector(database, guest)
        identity = portable_permission_id(connector_id)
        grants = await create_group_permission_store(database)
        await grants.update_group_permissions(
            permission_grants(
                _GROUP,
                (identity,) if grant == "connector" else (),
                (ConnectorCapabilityRef(identity, "tool", "hallo_world"),)
                if grant == "exact"
                else (),
            )
        )
        oauth = _BearerVerifier(base_url="http://localhost")
        auth: AuthProvider = oauth
        bearer = "verified-member"
        settings = MCPAppSettings(
            mcp=MCPSettings(permission_group_claim="groups", connector_tool_exposure_mode=exposure),
            connector_security={"configuration_secret": _HTTP_SECRET},
        )
        if caller == "oidc":
            auth = _oidc_verifier(monkeypatch)
            settings = MCPAppSettings(
                mcp=MCPSettings(auth_mode="oidc", permission_group_claim="groups", connector_tool_exposure_mode=exposure),
                oidc=OIDCSettings(issuer_url=_ISSUER),
                connector_security={"configuration_secret": _HTTP_SECRET},
            )
            mappings = create_provider_group_mappings_service(database)
            await mappings.replace(
                "administrator",
                (
                    ProviderGroupMapping(
                        external_value="external-greetings", group_id=_GROUP
                    ),
                ),
            )
        if caller == "agent":
            service = create_agent_credential_service(
                database, AdministratorAccess("administrators")
            )
            issued = await service.create(
                AdministratorPrincipal(memberships=("administrators",)),
                CreateAgent(
                    display_name="Greeting agent",
                    group_id=_GROUP,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                ),
            )
            auth = create_public_agent_auth(
                oauth, create_agent_credential_verifier(database)
            )
            bearer = issued.token.get_secret_value()
        permissions = InMemoryGroupConnectorToolPermissions(
            group_claim_fields=("groups",)
        )
        reloader = GroupPermissionStateReloader(
            permission_reader=DatabaseGroupPermissionReader(database),
            runtime_permissions=permissions,
        )
        await reloader.reload_group_permissions()
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        server = await build_mcp_with_adapters(
            settings,
            UnauthenticatedMcpTransport() if anonymous else AuthenticatedMcpTransport(auth),
            ConnectorRuntime(
                connector_registrations=[],
                connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
                connector_publishing_store=await create_connector_publishing_store(database),
                connector_tool_mappings=[],
            ),
            (None, permissions),
            persistence,
            telemetry=create_configured_mcp_telemetry(settings),
            downstream_client_factory=await create_configured_downstream_client_factory(
                settings, database,
                ciphers=ciphers,
            ),
            ciphers=ciphers,
        )
        if not anonymous:
            await server.managed_portable_tool_provider.reconcile()
        app = create_mcp_http_app(
            server,
            path="/mcp",
            stateless_http=stateless,
            max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES,
        )
        transport = (
            _legacy_transport(app, bearer) if mode == "legacy"
            else _modern_transport(app, bearer, scoped_message, ungranted_message)
        )
        async with transport as connection, Client(
            connection, mode=mode, elicitation_handler=elicitation_handler,
        ) as client:
            yield _Session(
                client,
                server,
                database,
                guest,
                connector_id,
                reloader.reload_group_permissions,
            )
    finally:
        await persistence.shutdown()


async def _set_policy(
    session: _Session,
    operation: str,
    mode: InvocationPolicyMode,
    expected_revision: int,
) -> int:
    store = DatabaseConnectorInvocationPolicyStore(session.database)
    result = await store.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
        ConnectorInvocationPolicyKey("portable", session.permission_id, operation),
        mode,
        expected_revision,
    ),))
    assert isinstance(result, tuple)
    (policy,) = result
    return policy.revision


def _tool_call(
    session: _Session,
    exposure: Literal["direct", "deferred"],
    operation: str,
    arguments: dict[str, JsonValue],
) -> tuple[str, dict[str, JsonValue]]:
    name = session.public_name(operation)
    if exposure == "deferred":
        return "execute_tool", {"tool_name": name, "arguments": arguments}
    return name, arguments


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_modern_portable_ask_seals_exact_call_and_dispatches_once(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async with _session(monkeypatch, "connector", exposure=exposure) as session:
        operation = "read-item"
        await _set_policy(session, operation, "ask", 0)
        name, arguments = _tool_call(session, exposure, operation, {"item-value": "one"})
        pending = await session.client.session.call_tool(name, arguments, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        assert RESPONSE_METADATA_KEY not in (pending.meta or {})
        assert pending.request_state is not None and pending.request_state.startswith("v1.")
        assert session.public_name(operation) in pending.input_requests["connector_approval"].params.message
        assert not session.guest.invocations
        declined = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state,
            input_responses={"connector_approval": mt.ElicitResult(action="decline")},
        )
        assert isinstance(declined, mt.CallToolResult) and declined.is_error
        assert declined.structured_content is None
        assert declined.meta is not None
        guidance = declined.meta[RESPONSE_METADATA_KEY]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "portable_invocation_denied"
        assert guidance["recovery"]["retry"] == "never"
        assert not session.guest.invocations

        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        _, changed = _tool_call(session, exposure, operation, {"item-value": "two"})
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await session.client.session.call_tool(
                name, changed, request_state=pending.request_state, input_responses=approval,
            )
        assert not session.guest.invocations
        accepted = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(accepted, mt.CallToolResult) and not accepted.is_error
        assert accepted.structured_content == {"result": {"operation": operation, "arguments": {"item-value": "one"}}}
        replay = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(replay, mt.CallToolResult) and replay.is_error
        assert session.guest.invocations == [operation]


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_invalid_portable_arguments_are_rejected_before_approval(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async with _session(monkeypatch, "connector", exposure=exposure) as session:
        operation = "read-item"
        await _set_policy(session, operation, "ask", 0)
        name, arguments = _tool_call(session, exposure, operation, {"item-value": {"private": "not a string"}})
        result = await session.client.session.call_tool(name, arguments, allow_input_required=True)
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert result.structured_content is None
        assert result.meta is not None
        guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "invalid_arguments"
        assert guidance["recovery"]["retry"] == "after_correction"
        assert "Correct the reported arguments" in str(result.content)
        assert "not a string" not in result.model_dump_json()
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ["disable", "unpublish", "configuration", "grant", "policy"])
async def test_modern_portable_approval_does_not_authorize_a_withdrawn_invocation(
    monkeypatch: pytest.MonkeyPatch, withdrawal: str,
) -> None:
    async with _session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        revision = await _set_policy(session, operation, "ask", 0)
        name = session.public_name(operation)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        await _withdraw_invocation(session, operation, revision, withdrawal)

        result = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state,
            input_responses={"connector_approval": mt.ElicitResult(action="accept", content={"value": True})},
        )
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.invocations


async def _revoke_exact_tool_grant(session: _Session, operation: str) -> None:
    grants = await create_group_permission_store(session.database)
    await grants.update_group_permissions(UpdateGroupPermissionsRequest(
        group_id=_GROUP,
        connectors=(),
        capabilities=(CapabilityPermissionUpdate(
            ConnectorCapabilityRef(session.permission_id, "tool", operation), "disabled",
        ),),
    ))


async def _withdraw_invocation(session: _Session, operation: str, revision: int, withdrawal: str) -> None:
    if withdrawal == "disable":
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(
            CapabilityRef("portable", session.permission_id, "tool", operation), ActivationStatus.DISABLED,
        )
    elif withdrawal == "unpublish":
        publication = await create_connector_publishing_store(session.database)
        await publication.unpublish_connector(session.permission_id)
    elif withdrawal == "configuration":
        await DatabaseManagedConnectorCatalogStore(session.database).replace_configuration(
            session.connector_id, {},
        )
    elif withdrawal == "grant":
        await _revoke_exact_tool_grant(session, operation)
    else:
        await _set_policy(session, operation, "direct", revision)


@pytest.mark.asyncio
@pytest.mark.parametrize(("exposure", "response"), [
    ("deferred", "accept"), ("deferred", "decline"), ("deferred", "grant"),
    ("deferred", "policy"), ("codemode", "accept"), ("codemode", "grant"),
])
async def test_legacy_portable_ask_honors_elicitation_and_readmits(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["deferred", "codemode"], response: str,
) -> None:
    observed_messages: list[str] = []
    operation = "hallo_world"

    async def decide(message: str, *args: object) -> dict[str, bool] | ElicitResult[dict[str, bool]]:
        observed_messages.append(message)
        assert not session.guest.invocations
        if response == "decline":
            return ElicitResult(action="decline")
        if response != "accept":
            await _withdraw_invocation(session, operation, revision, response)
        return {"value": True}

    async with timeout(10), _session(
        monkeypatch, "exact", exposure=exposure, stateless=False, mode="legacy", elicitation_handler=decide,
    ) as session:
        revision = await _set_policy(session, operation, "ask", 0)
        if exposure == "codemode":
            code_result = await session.execute_code(f"{session.code_name(operation)}(arguments={{}})")
            outcome = code_result["nested_calls"][0]["outcome"]
            assert outcome == ("success" if response == "accept" else "failure")
        else:
            name, arguments = _tool_call(session, "deferred", operation, {})
            result = await session.client.call_tool(name, arguments, raise_on_error=False)
            assert result.is_error is (response != "accept")
        assert len(observed_messages) == 1
        assert session.public_name(operation) in observed_messages[0]
        assert session.guest.invocations == ([operation] if response == "accept" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ['{"item-value": "value"}', '{"item-value": 42}'])
async def test_modern_portable_code_mode_ask_fails_closed(
    monkeypatch: pytest.MonkeyPatch, arguments: str,
) -> None:
    denials: list[str] = []

    def record_shared_denial(context: Context) -> Literal["legacy", "modern"]:
        try:
            return require_supported_connector_approval_protocol(context)
        except ConnectorInvocationDenied as error:
            denials.append(str(error))
            raise

    monkeypatch.setattr(portable_execution, "require_supported_connector_approval_protocol", record_shared_denial)
    async with _session(monkeypatch, "connector", exposure="codemode") as session:
        operation = "read-item"
        await _set_policy(session, operation, "ask", 0)
        prepared_before_call = list(session.guest.prepared_sources)
        result = await session.execute_code(f"{session.code_name(operation)}(arguments={arguments})")
        assert result["outcome"] == "failure"
        assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        assert denials == ["Modern codemode approval is unsupported"]
        assert session.guest.prepared_sources == prepared_before_call
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_portable_ask_cannot_be_approved_with_an_agent_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact", "agent") as session:
        operation = "hallo_world"
        await _set_policy(session, operation, "ask", 0)
        result = await session.client.session.call_tool(
            session.public_name(operation), {}, allow_input_required=True,
        )
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.invocations


@pytest.fixture
def portable_http_upstream(monkeypatch: pytest.MonkeyPatch) -> list[HttpRequest]:
    requests: list[HttpRequest] = []

    def create_transport(
        target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
    ) -> HttpTransport:
        class RecordingTransport:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "slack.com"
                authorization = await authorize()
                assert isinstance(authorization, TrustedBearerAuthorization)
                assert authorization.token.get_secret_value() == _HTTP_TOKEN
                requests.append(request)
                return RawHttpResponse(200, b"")

        return RecordingTransport()

    monkeypatch.setattr(http_execution, "create_bound_portable_https_transport", create_transport)
    return requests


@pytest.mark.asyncio
async def test_portable_http_post_rechecks_revoked_authentication_before_sending(
    monkeypatch: pytest.MonkeyPatch, portable_http_upstream: list[HttpRequest],
) -> None:
    async with _session(monkeypatch, "exact", live_http=True) as session:
        name = session.public_name("hallo_world")
        result = await session.client.call_tool(name, {})
        assert result.structured_content == {"result": 200}
        assert portable_http_upstream == [_HTTP_REQUEST]
        authentication = DatabasePortableHttpAuthenticationStore(session.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)

        create_transport = http_execution.create_bound_portable_https_transport
        entered_authorization = False

        def revoke_before_authorizing(
            target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
        ) -> HttpTransport:
            async def revoke_then_authorize() -> TrustedAuthorization:
                nonlocal entered_authorization
                entered_authorization = True
                await authentication.delete(PortableHttpAuthenticationKey(session.connector_id, pin.active_revision_id, target))
                return await authorize()

            return create_transport(target, host, revoke_then_authorize)

        monkeypatch.setattr(http_execution, "create_bound_portable_https_transport", revoke_before_authorizing)
        rejected = await session.client.call_tool(name, {}, raise_on_error=False)
        assert entered_authorization
        assert rejected.is_error
        assert portable_http_upstream == [_HTTP_REQUEST]
        denied = await session.client.call_tool(name, {}, raise_on_error=False)
        assert denied.is_error
        assert portable_http_upstream == [_HTTP_REQUEST]

        provider = session.server.managed_portable_tool_provider
        assert provider is not None
        await provider.reconcile()
        assert name not in {tool.name for tool in await session.client.list_tools()}

        key = PortableHttpAuthenticationKey(session.connector_id, pin.active_revision_id, "slack")
        await authentication.put(key, _HTTP_AUTHENTICATION)
        await provider.reconcile()
        assert name in {tool.name for tool in await session.client.list_tools()}


@pytest.mark.asyncio
async def test_portable_http_only_sends_anonymous_requests_for_explicitly_configured_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[HttpRequest] = []

    def create_transport(
        target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
    ) -> HttpTransport:
        class RecordingTransport:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "slack.com"
                assert isinstance(await authorize(), NoTrustedAuthorization)
                requests.append(request)
                return RawHttpResponse(200, b"")

        return RecordingTransport()

    monkeypatch.setattr(http_execution, "create_bound_portable_https_transport", create_transport)
    async with _session(monkeypatch, "exact", live_http=True) as session:
        name = session.public_name("hallo_world")
        authentication = DatabasePortableHttpAuthenticationStore(session.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)
        key = PortableHttpAuthenticationKey(session.connector_id, pin.active_revision_id, "slack")
        await authentication.put(key, UnauthenticatedPortableHttp(
            origin=_HTTP_AUTHENTICATION.origin, authentication_type="none",
        ))
        result = await session.client.call_tool(name, {})
        assert result.structured_content == {"result": 200}
        assert requests == [_HTTP_REQUEST]

        await authentication.delete(key)
        assert (await session.client.call_tool(name, {}, raise_on_error=False)).is_error
        assert requests == [_HTTP_REQUEST]


@pytest.mark.asyncio
async def test_portable_http_wrong_key_denies_invocation_without_egress(
    monkeypatch: pytest.MonkeyPatch, portable_http_upstream: list[HttpRequest],
) -> None:
    async with _session(monkeypatch, "connector", live_http=True) as session:
        name = session.public_name("hallo_world")
        store = DatabasePortableHttpAuthenticationStore(session.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True)
        snapshot = await store.read(session.connector_id)
        key = PortableHttpAuthenticationKey(session.connector_id, snapshot.active_revision_id, "slack")
        await DatabasePortableHttpAuthenticationStore(session.database, AuthenticatedTextCipher("wrong-key"), bearer_encryption_available=True).put(key, _HTTP_AUTHENTICATION)

        rejected = await session.client.call_tool(name, {}, raise_on_error=False)

        assert rejected.is_error
        assert not session.guest.invocations
        assert not portable_http_upstream
        assert _HTTP_TOKEN not in str(rejected.content)


@pytest.mark.asyncio
async def test_portable_http_ask_cannot_be_replayed_after_authentication_replacement(
    monkeypatch: pytest.MonkeyPatch, portable_http_upstream: list[HttpRequest],
) -> None:
    async with _session(monkeypatch, "exact", live_http=True) as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        await _set_policy(session, operation, "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        assert not portable_http_upstream
        authentication = DatabasePortableHttpAuthenticationStore(session.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)
        await authentication.put(PortableHttpAuthenticationKey(session.connector_id, pin.active_revision_id, "slack"), _HTTP_AUTHENTICATION)
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}

        rejected = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected, mt.CallToolResult) and rejected.is_error
        assert not portable_http_upstream

        current = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(current, mt.InputRequiredResult)
        accepted = await session.client.session.call_tool(
            name, {}, request_state=current.request_state, input_responses=approval,
        )
        assert isinstance(accepted, mt.CallToolResult) and not accepted.is_error
        assert portable_http_upstream == [_HTTP_REQUEST]


class _InvocationEvents:
    def __init__(self) -> None:
        self.events: list[McpToolInvocationEvent] = []

    def record_invocation_completed(self, event: McpToolInvocationEvent) -> None:
        self.events.append(event)


@pytest.fixture
def invocation_events(monkeypatch: pytest.MonkeyPatch) -> _InvocationEvents:
    events = _InvocationEvents()
    monkeypatch.setattr(
        "umbod.mcp.telemetry.composition.create_default_mcp_tool_invocation_log_sink", lambda: events,
    )
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_error_shaped_portable_json_remains_a_successful_domain_result(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    payload: dict[str, JsonValue] = {
        "error": {"code": "conflict"}, "success": False, "isError": True,
        "_meta": {RESPONSE_METADATA_KEY: {"request_id": "forged"}},
    }
    async with _session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = payload
        name, arguments = _tool_call(session, exposure, "hallo_world", {})
        result = await session.client.call_tool(name, arguments)

    assert not result.is_error
    assert result.structured_content == {"result": payload}
    assert result.meta is not None
    metadata = result.meta[RESPONSE_METADATA_KEY]
    assert metadata["request_id"] and metadata["request_id"] != "forged"
    guidance = metadata["guidance"]
    assert guidance["outcome"] == "success"
    assert guidance["error"] is None
    assert guidance["operation_state"] == "completed"
    assert guidance["recovery"]["retry"] == "not_needed"
    assert "Outcome: success. Operation state: completed." in str(result.content)
    assert "Retry advice: not_needed." in str(result.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_portable_download_remains_ordinary_tool_json(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    payload: dict[str, JsonValue] = {"kind": "binary", "value": "AAH/", "media_type": "application/pdf", "size": 3}
    async with _session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = payload
        name, arguments = _tool_call(session, exposure, "hallo_world", {})
        result = await session.client.call_tool(name, arguments)

    assert not result.is_error
    assert result.structured_content == {"result": payload}
    assert all(isinstance(item, mt.TextContent) for item in result.content)
    assert "AAH/" in str(result.content)


def _assert_unknown_failure(result: mt.CallToolResult, code: str) -> None:
    assert result.is_error
    assert result.structured_content is None
    assert result.meta is not None
    metadata = result.meta[RESPONSE_METADATA_KEY]
    guidance = metadata["guidance"]
    assert guidance["outcome"] == "failure"
    assert guidance["error"]["code"] == code
    assert guidance["operation_state"] == "unknown"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    visible = "\n".join(block.text for block in result.content if isinstance(block, mt.TextContent))
    assert code in visible
    assert "Outcome: failure. Operation state: unknown." in visible
    assert "Retry advice: inspect_before_retry." in visible
    assert "Do not retry automatically" in visible
    assert metadata["request_id"] in visible


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_portable_business_failure_signals_failure_without_a_success_payload(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"], invocation_events: _InvocationEvents,
) -> None:
    async with _session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = PortableToolFailure(PortableFailureCode.CONFLICT)
        name, arguments = _tool_call(session, exposure, "hallo_world", {})
        result = await session.client.session.call_tool(name, arguments)
        assert isinstance(result, mt.CallToolResult)
        _assert_unknown_failure(result, "portable_conflict")

    (event,) = (
        event for event in invocation_events.events
        if event.started.tool.tool_name == session.public_name("hallo_world")
    )
    assert isinstance(event, McpToolInvocationFailed)
    assert event.failure_category == McpToolInvocationFailureCategory.TOOL_ERROR


@pytest.mark.asyncio
async def test_code_mode_keeps_portable_business_failure_in_the_isolated_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "connector", exposure="codemode") as session:
        session.guest.results["read-item"] = PortableToolFailure(PortableFailureCode.CONFLICT)
        result = await session.execute_code(f"{session.code_name('read-item')}(arguments={{'item-value': 'private-input'}})")
        assert result["outcome"] == "failure"
        (nested,) = result["nested_calls"]
        assert nested["outcome"] == "failure"
        assert nested["arguments"] == {}
        assert "portable_conflict" in nested["error"]
        assert "inspect_before_retry" in nested["error"]
        assert "Do not retry automatically" in nested["error"]
        assert "private-input" not in str(result)
        assert RESPONSE_METADATA_KEY not in str(result)
        assert "_meta" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "live_http"),
    [(PortableExecutionError, False), (RuntimeError, True), (ConnectorInvocationDenied, True)],
)
async def test_portable_dispatch_failure_is_generic_to_callers_and_sanitized_in_diagnostics(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception], live_http: bool, invocation_events: _InvocationEvents,
) -> None:
    private_message = "private connector failure detail"

    async def fail() -> None:
        raise error_type(private_message)

    async with _session(monkeypatch, "exact", live_http=live_http) as session:
        session.guest.after_invoke = fail
        result = await session.client.session.call_tool(session.public_name("hallo_world"), {})
        assert isinstance(result, mt.CallToolResult)
        _assert_unknown_failure(result, "tool_operation_failed")
        assert private_message not in result.model_dump_json()

    (event,) = invocation_events.events
    assert isinstance(event, McpToolInvocationFailed)
    assert event.failure_category == McpToolInvocationFailureCategory.CONNECTOR_ERROR
    assert isinstance(event.evidence, InvocationExceptionEvidence)
    assert event.evidence.exception_type == error_type.__name__
    assert private_message not in event.evidence.stacktrace


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_invalid_portable_output_preserves_completion_without_disclosing_the_result(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async def invalid_output() -> None:
        raise PortableOutputError("private result")

    async with _session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.after_invoke = invalid_output
        name, arguments = _tool_call(session, exposure, "hallo_world", {})
        result = await session.client.session.call_tool(name, arguments)

    assert isinstance(result, mt.CallToolResult) and result.is_error and result.meta is not None
    assert result.structured_content is None
    guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
    assert guidance["error"]["code"] == "tool_response_contract_invalid"
    assert guidance["operation_state"] == "completed"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    assert "operation already completed" in str(result.content)
    assert "private result" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_policy_change_during_preparation_prevents_portable_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact") as session:
        operation = "hallo_world"

        async def require_approval() -> None:
            await _set_policy(session, operation, "ask", 0)

        session.guest.before_prepare = require_approval
        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool(session.public_name(operation), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


async def _switch_ready_pin(session: _Session) -> None:
    store = DatabaseRevisionApplicationStore(
        session.database, DatabasePortableHttpAuthenticationStore(
            session.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True,
        ),
    )
    current = await store.read_snapshot(session.connector_id)
    active = current.active_pin
    candidate = await PortableConnectorDrafts(DatabaseDraftStore(session.database)).save_revision(
        AdministratorDraftAuthor(DraftAuthor("issuer", "second-admin")), active.revision.draft_id,
        active.revision.revision_id, "new pinned source",
    )
    assert isinstance(candidate, DraftReceipt)
    await store.switch(PreparedRevisionSwitch(
        current, EffectivePortablePin(candidate, active.profile_id),
        InactiveConnectorSnapshot(
            current.declared_connector_id, "New greeting", "Greets the caller", json_snapshot(_SCHEMA),
            current.tools, "New greeting capability",
        ), {},
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_at", ["prepare", "dispatch"])
async def test_active_pin_switch_fences_calls_that_have_not_dispatched(
    monkeypatch: pytest.MonkeyPatch, switch_at: Literal["prepare", "dispatch"],
) -> None:
    async with _session(monkeypatch, "exact") as session:
        operation = "hallo_world"

        async def change_pin() -> None:
            await _switch_ready_pin(session)

        if switch_at == "prepare":
            session.guest.before_prepare = change_pin
            with pytest.raises(ToolError, match="Portable tool is not available"):
                await session.client.call_tool(session.public_name(operation), {})
            assert not session.guest.invocations
        else:
            session.guest.after_invoke = change_pin
            result = await session.client.call_tool(session.public_name(operation), {})
            assert result.structured_content == {"result": "Hallo, world!"}
            assert session.guest.invocations == [operation]
        assert session.guest.prepared_sources == ["pinned source"]


@pytest.mark.asyncio
async def test_pin_changed_before_bundle_read_is_denied_without_preparing_the_guest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "exact") as session:
        read_bundle = DatabasePinnedPortableSourceReader.read_pinned_bundle

        async def read_after_pin_change(reader: DatabasePinnedPortableSourceReader, connector_id: UUID) -> PinnedPortableBundle:
            await _switch_ready_pin(session)
            return await read_bundle(reader, connector_id)

        monkeypatch.setattr(DatabasePinnedPortableSourceReader, "read_pinned_bundle", read_after_pin_change)
        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_ask_continuation_does_not_authorize_a_new_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        ask = await _set_policy(session, operation, "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        direct = await _set_policy(session, operation, "direct", ask)
        await _switch_ready_pin(session)

        rejected = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected, mt.CallToolResult) and rejected.is_error

        assert await _set_policy(session, operation, "ask", direct) > ask
        rejected_again = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected_again, mt.CallToolResult) and rejected_again.is_error
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("grant", "caller", "authoring_enabled"),
    [("exact", "member", False), ("exact", "member", True), ("connector", "member", False), ("connector", "agent", False)],
)
async def test_direct_tools_use_exact_or_connector_grants_independent_of_authoring(
    monkeypatch: pytest.MonkeyPatch,
    grant: Literal["exact", "connector"],
    caller: Literal["member", "agent"],
    authoring_enabled: bool,
) -> None:
    async with _session(monkeypatch, grant, caller) as session:
        await create_system_settings_service(session.database).set_portable_connectors_enabled(
            "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=authoring_enabled),
        )
        listed = {
            tool.name
            for tool in await session.client.list_tools()
            if tool.name.startswith("portable.")
        }
        expected = _OPERATIONS if grant == "connector" else ("hallo_world",)
        assert listed == {session.public_name(operation) for operation in expected}
        assert not session.guest.prepared_sources
        result = await session.client.call_tool(session.public_name("hallo_world"), {})
        assert result.structured_content == {"result": "Hallo, world!"}
        assert result.content[0].text == "Hallo, world!"
        if grant == "exact":
            with pytest.raises(ToolError):
                await session.client.call_tool(session.public_name("sibling"), {})
            assert session.guest.invocations == ["hallo_world"]


async def _search_matches(session: _Session) -> set[str]:
    result = await session.client.call_tool("search_tools", {"query": "hallo_world", "connector_ids": [session.permission_id]})
    assert result.structured_content is not None
    return {item["tool_name"] for item in result.structured_content["matches"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_capability_description_override_only_changes_reconciled_granted_discovery(
    monkeypatch: pytest.MonkeyPatch, exposure: Exposure,
) -> None:
    ungranted = False
    async with _session(
        monkeypatch, "exact", exposure=exposure, ungranted_message=lambda: ungranted,
    ) as session:
        key = ConnectorCapabilityDescriptionKey(kind="portable", connector_id=session.permission_id)
        store = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(session.database).create()
        provider = session.server.managed_portable_tool_provider

        async def discovery(query: str) -> tuple[list[dict[str, Any]], str]:
            tools = {tool.name: tool.description for tool in await session.client.list_tools()}
            result = await session.client.call_tool("search_tools", {
                "query": query, "connector_ids": [session.permission_id],
            })
            assert result.structured_content is not None
            return result.structured_content["matches"], tools["search_tools"]

        base_matches, base_manifest = await discovery("handbook")
        assert "Authored greeting handbook" in base_manifest
        assert [match["tool_name"] for match in base_matches] == [session.public_name("hallo_world")]

        await store.set(SetCapabilityDescriptionOverride(
            key=key, description="Curated paprika", expected_revision=0,
        ))
        assert await discovery("paprika") == ([], base_manifest)
        await provider.reconcile()
        override_matches, override_manifest = await discovery("paprika")
        assert "Curated paprika" in override_manifest
        assert "Authored greeting handbook" not in override_manifest
        assert len(override_matches) == 1
        assert {key: value for key, value in override_matches[0].items() if key != "relevance_score"} == {
            key: value for key, value in base_matches[0].items() if key != "relevance_score"
        }
        assert override_matches[0]["description"] == "Run hallo_world"

        ungranted = True
        hidden_matches, hidden_manifest = await discovery("paprika")
        assert hidden_matches == []
        assert "Curated paprika" not in hidden_manifest
        assert session.permission_id not in hidden_manifest

        ungranted = False
        await store.clear(ClearCapabilityDescriptionOverride(key=key, expected_revision=1))
        await provider.reconcile()
        assert await discovery("handbook") == (base_matches, base_manifest)
        assert await discovery("paprika") == ([], base_manifest)
        assert session.guest.prepared_sources == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("grant", "caller"), [("exact", "member"), ("connector", "member"), ("exact", "oidc")])
async def test_deferred_search_and_execution_use_the_same_portable_grants(
    monkeypatch: pytest.MonkeyPatch, grant: Literal["exact", "connector"], caller: Literal["member", "oidc"],
) -> None:
    async with _session(monkeypatch, grant, caller, exposure="deferred") as session:
        listed = {tool.name: tool for tool in await session.client.list_tools()}
        assert not any(name.startswith("portable.") for name in listed)
        assert "Greeting" in listed["search_tools"].description
        assert session.public_name("hallo_world") in await _search_matches(session)
        assert not session.guest.prepared_sources
        result = await session.client.call_tool("execute_tool", {
            "tool_name": session.public_name("hallo_world"), "arguments": {},
        })
        assert result.structured_content == {"result": "Hallo, world!"}
        if grant == "exact":
            assert session.public_name("sibling") not in await _search_matches(session)
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {
                    "tool_name": session.public_name("sibling"), "arguments": {},
                })
            assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("grant", "caller"), [("exact", "member"), ("connector", "member"), ("exact", "oidc"), ("exact", "agent")])
async def test_code_mode_search_and_execution_keep_canonical_identity(
    monkeypatch: pytest.MonkeyPatch, grant: Literal["exact", "connector"], caller: Literal["member", "oidc", "agent"],
) -> None:
    async with _session(monkeypatch, grant, caller, exposure="codemode") as session:
        operation = "hallo_world"
        public_name = session.public_name(operation)
        alias = session.code_name(operation)
        listed = {tool.name: tool for tool in await session.client.list_tools()}
        assert public_name not in listed and alias not in listed and "execute_tool" not in listed
        response = await session.client.call_tool("search_tools", {"query": operation, "connector_ids": [session.permission_id]})
        assert response.structured_content is not None
        match = next(item for item in response.structured_content["matches"] if item["tool_name"] == public_name)
        assert match["code_function_name"] == alias
        assert match["input_schema"] == _SCHEMA
        assert not session.guest.prepared_sources
        for name in (public_name, alias):
            with pytest.raises(ToolError):
                await session.client.call_tool(name, {})
        result = await session.execute_code(f"{alias}(arguments={{}})")
        assert result["outcome"] == "success"
        assert result["final_value"] == {"result": "Hallo, world!"}
        assert [call["tool_name"] for call in result["nested_calls"]] == [public_name]
        if grant == "exact":
            result = await session.execute_code(f"{session.code_name('sibling')}(arguments={{}})")
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
            assert session.guest.invocations == [operation]


@pytest.mark.asyncio
async def test_code_mode_aliases_preserve_exact_operation_and_json_argument_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "connector", exposure="codemode") as session:
        response = await session.client.call_tool("search_tools", {"query": "read item", "connector_ids": [session.permission_id]})
        assert response.structured_content is not None
        matches = {match["operation_name"]: match for match in response.structured_content["matches"]}
        for operation in _PARAMETERIZED_OPERATIONS:
            match = matches[operation]
            alias = match["code_function_name"]
            assert alias == session.code_name(operation)
            assert match["input_schema"] == _ARGUMENT_SCHEMA
            result = await session.execute_code(f"{alias}(arguments={{'item-value': 'one'}})")
            assert result["outcome"] == "success"
            assert result["final_value"] == {"result": {"operation": operation, "arguments": {"item-value": "one"}}}
        assert session.guest.invocations == list(_PARAMETERIZED_OPERATIONS)

        other_id = await _submitted_connector(session.database, session.guest)
        other_permission = portable_permission_id(other_id)
        grants = await create_group_permission_store(session.database)
        await grants.update_group_permissions(permission_grants(_GROUP, (other_permission,), ()))
        await session.refresh_permissions()
        await session.server.managed_portable_tool_provider.reconcile()
        response = await session.client.call_tool("search_tools", {"query": "read item", "connector_ids": [other_permission]})
        assert response.structured_content is not None
        other = next(match for match in response.structured_content["matches"] if match["operation_name"] == "read-item")
        assert other["code_function_name"] != matches["read-item"]["code_function_name"]
        result = await session.execute_code(f"{other['code_function_name']}(arguments={{'item-value': 'two'}})")
        assert result["outcome"] == "success"
        assert [call["tool_name"] for call in result["nested_calls"]] == [portable_public_tool_name(other_id, "read-item")]


class _CompetingCodeCandidate:
    def __init__(self, name: str, schema: dict[str, Any] = _SCHEMA) -> None:
        self._name = name
        self._schema = schema
        self.called = False

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [ConnectorToolSearchCandidate(
            tool_name=self._name, description="Competing tool", connector_id="other",
            operation_name="competing", input_schema=self._schema,
        )]

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return (self._name,)

    async def owns_tool(self, tool_name: str) -> bool:
        return tool_name == self._name

    async def execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        self.called = True
        return ToolResult(structured_content={"result": "wrong tool"})


@pytest.mark.asyncio
async def test_an_unrelated_tool_with_non_python_argument_names_does_not_block_code_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact", exposure="codemode") as session:
        competitor = _CompetingCodeCandidate("other_tool", _ARGUMENT_SCHEMA)
        session.server.connector_tool_registry.add_gateway_provider(competitor)
        result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
        assert result["outcome"] == "success"
        assert result["final_value"] == {"result": "Hallo, world!"}
        assert not competitor.called


@pytest.mark.asyncio
async def test_reserved_alias_cannot_dispatch_to_a_competing_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact", exposure="codemode") as session:
        alias = session.code_name("hallo_world")
        competitor = _CompetingCodeCandidate(alias)
        session.server.connector_tool_registry.add_gateway_provider(competitor)
        result = await session.execute_code(f"{alias}(arguments={{}})")
        assert result["outcome"] == "failure"
        assert not result["nested_calls"]

        await _revoke_exact_tool_grant(session, "hallo_world")
        await session.refresh_permissions()
        result = await session.execute_code(f"{alias}()")
        assert result["outcome"] == "failure"
        assert not result["nested_calls"]
        assert not competitor.called
        assert not session.guest.prepared_sources


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_anonymous_wrappers_do_not_expose_published_portable_tools(monkeypatch: pytest.MonkeyPatch, exposure: Exposure) -> None:
    async with _session(monkeypatch, "connector", exposure=exposure, anonymous=True) as session:
        name = session.public_name("hallo_world")
        assert name not in await _search_matches(session)
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
        else:
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_code_mode_readmits_on_each_nested_call(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact", exposure="codemode") as session:
        async def revoke() -> None:
            await _revoke_exact_tool_grant(session, "hallo_world")

        session.guest.after_invoke = revoke
        call = f"{session.code_name('hallo_world')}(arguments={{}})"
        result = await session.execute_code(f"{call}\n{call}")
        assert result["outcome"] == "failure"
        assert [call["outcome"] for call in result["nested_calls"]] == ["success", "failure"]
        assert session.guest.prepared_sources == ["pinned source"]
        assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
async def test_deferred_denies_known_name_before_cached_grant_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _session(monkeypatch, "exact", exposure="deferred") as session:
        name = session.public_name("hallo_world")
        assert name in await _search_matches(session)
        await _revoke_exact_tool_grant(session, "hallo_world")

        assert name in await _search_matches(session)
        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        assert not session.guest.prepared_sources
        await session.refresh_permissions()
        assert name not in await _search_matches(session)


@pytest.mark.asyncio
async def test_stale_discovery_cannot_admit_a_revoked_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "exact") as session:
        name = session.public_name("hallo_world")
        await _revoke_exact_tool_grant(session, "hallo_world")

        assert name in {tool.name for tool in await session.client.list_tools()}
        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool(name, {})
        assert not session.guest.prepared_sources

        await session.refresh_permissions()
        assert name not in {tool.name for tool in await session.client.list_tools()}


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ["unpublish", "disable", "configuration"])
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_stale_discovery_cannot_admit_tools_after_runtime_state_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch,
    withdrawal: str,
    exposure: Exposure,
) -> None:
    async with _session(monkeypatch, "connector", exposure=exposure) as session:
        name = session.public_name("hallo_world")
        if withdrawal == "unpublish":
            publication = await create_connector_publishing_store(session.database)
            await publication.unpublish_connector(session.permission_id)
        elif withdrawal == "disable":
            activation = await create_capability_activation_store(session.database)
            await activation.set_status(
                CapabilityRef("portable", session.permission_id, "tool", "hallo_world"),
                ActivationStatus.DISABLED,
            )
        else:
            await DatabaseManagedConnectorCatalogStore(
                session.database
            ).replace_configuration(session.connector_id, {})

        names = {tool.name for tool in await session.client.list_tools()} if exposure == "direct" else await _search_matches(session)
        assert name in names
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
            assert result["outcome"] == "failure"
            assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        else:
            tool_name, arguments = (
                ("execute_tool", {"tool_name": name, "arguments": {}})
                if exposure == "deferred"
                else (name, {})
            )
            with pytest.raises(ToolError, match="Portable tool is not available"):
                await session.client.call_tool(tool_name, arguments)
        assert not session.guest.invocations


class _RetainedPortableToolCaller(Middleware):
    def __init__(self, name: str) -> None:
        self._name = name
        self._tool: Tool | None = None

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        self._tool = next(tool for tool in tools if tool.name == self._name)
        return tools

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        if self._tool is not None and context.message.name == self._name:
            return await self._tool.run(context.message.arguments or {})
        return await call_next(context)


@pytest.mark.asyncio
async def test_a_retained_tool_object_readmits_after_disabling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "connector") as session:
        name = session.public_name("hallo_world")
        session.server.middleware.insert(0, _RetainedPortableToolCaller(name))
        await session.client.list_tools()
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(
            CapabilityRef("portable", session.permission_id, "tool", "hallo_world"),
            ActivationStatus.DISABLED,
        )
        await session.server.managed_portable_tool_provider.reconcile()

        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool(name, {})
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_withdrawal_during_source_preparation_prevents_handler_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "connector") as session:
        grants = await create_group_permission_store(session.database)

        async def revoke() -> None:
            await grants.update_group_permissions(UpdateGroupPermissionsRequest(
                group_id=_GROUP, connectors=(ConnectorPermissionUpdate(session.permission_id, "disabled"),),
                capabilities=(),
            ))

        session.guest.before_prepare = revoke
        with pytest.raises(ToolError, match="Portable tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "codemode"])
async def test_oidc_membership_withdrawal_during_preparation_prevents_handler_execution(
    monkeypatch: pytest.MonkeyPatch, exposure: Exposure,
) -> None:
    async with _session(monkeypatch, "connector", "oidc", exposure=exposure) as session:
        mappings = create_provider_group_mappings_service(session.database)

        async def remove_membership() -> None:
            await mappings.reset("administrator")

        session.guest.before_prepare = remove_membership
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
            assert result["outcome"] == "failure"
            assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        else:
            with pytest.raises(ToolError, match="Portable tool is not available"):
                await session.client.call_tool(session.public_name("hallo_world"), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_connector_scoped_request_cannot_discover_or_call_a_portable_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _session(monkeypatch, "connector") as session:
        handle = set_request_connector_scope("downstream")
        try:
            name = session.public_name("hallo_world")
            assert name not in {tool.name for tool in await session.client.list_tools()}
            with pytest.raises(ToolError):
                await session.client.call_tool(name, {})
        finally:
            reset_request_connector_scope(handle)
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_stateful_session_checks_the_scope_of_each_http_message(
    monkeypatch: pytest.MonkeyPatch, exposure: Exposure,
) -> None:
    scoped = False

    def current_scope() -> bool:
        return scoped

    async with timeout(10):
        async with _session(monkeypatch, "connector", stateless=False, scoped_message=current_scope, exposure=exposure) as session:
            name = session.public_name("hallo_world")

            async def discovered_names() -> set[str]:
                if exposure == "direct":
                    return {tool.name for tool in await session.client.list_tools()}
                return await _search_matches(session)

            assert name in await discovered_names()
            if exposure == "codemode":
                result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
                assert result["outcome"] == "success"
            else:
                tool_name, arguments = _tool_call(session, exposure, "hallo_world", {})
                assert not (await session.client.call_tool(tool_name, arguments)).is_error
            assert len(session.guest.invocations) == 1
            session.guest.invocations.clear()
            scoped = True
            assert name not in await discovered_names()
            if exposure == "codemode":
                result = await session.execute_code(f"{session.code_name('hallo_world')}(arguments={{}})")
                assert result["outcome"] == "failure"
                assert not result["nested_calls"]
            else:
                tool_name, arguments = _tool_call(session, exposure, "hallo_world", {})
                denial = "not found or not authorized" if exposure == "direct" else "Unknown tool"
                with pytest.raises(ToolError, match=denial):
                    await session.client.call_tool(tool_name, arguments)
            assert not session.guest.invocations


@pytest.mark.asyncio
async def test_stateful_code_mode_binds_the_current_messages_verified_group_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    ungranted = False

    def current_ungranted() -> bool:
        return ungranted

    async with timeout(10):
        async with _session(monkeypatch, "exact", stateless=False, ungranted_message=current_ungranted, exposure="codemode") as session:
            name = session.public_name("hallo_world")
            call = f"{session.code_name('hallo_world')}(arguments={{}})"
            assert name in await _search_matches(session)
            assert (await session.execute_code(call))["outcome"] == "success"

            ungranted = True
            assert name not in await _search_matches(session)
            result = await session.execute_code(call)
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
            assert session.guest.invocations == ["hallo_world"]
