from asyncio import Event, TaskGroup, wait, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from json import loads
from pathlib import Path
from typing import Any, Literal, Never
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx2
import jwt
import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken, AuthProvider
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from jsonschema import Draft202012Validator, FormatChecker
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent, TextResourceContents
from starlette.applications import Starlette

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.application_failures import CapturingApplicationFailures
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config import load_app_config_without_env_file
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.operations import AdministratorAccess
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service, create_agent_credential_verifier
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.setup import (
    close_deleted_setups_in_session, register_setup_in_session,
)
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.connectors.portable.draft_validation import DraftValidationReport, DraftValidationUnavailable, PortableDraftValidation
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftReadUnavailable, DraftRevision, DraftValidationSummary, DraftWriteUnconfirmed,
)
from umbod.core.connectors.portable.drafts.schema import DRAFT_TABLE, REVISION_TABLE, DraftRow, RevisionRow
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore, ManagedSubmissionWriteUnconfirmed
from umbod.core.connectors.portable.managed.models import PortableConnectorSubmission
from umbod.core.connectors.portable.managed.ports import ManagedSubmissionWriteResult
from umbod.core.connectors.portable.managed.http_authentication import BearerPortableHttp, PortableHttpAuthenticationKey
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader
from umbod.core.connectors.portable.managed.schema import MANAGED_CONNECTOR_TABLE, ManagedConnectorRow
from umbod.core.connectors.portable.setup import HttpSetupService, PrepareHttpSetup, SetupFailure, SetupResult, utc_now
from umbod.core.diagnostics import ApplicationFailureKind
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, InsertCommand, NoFilter, PersistenceBusyError, PersistenceRuntime, Query,
    TransactionMode, Unordered,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings import SettingsStorageUnavailable, SystemSettingsService, create_system_settings_service_with_defaults
from umbod.core.system_settings.models import UpdatePortableConnectorSettings
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
from umbod.hosting.local_runtime import configure_local_runtime
from umbod.hosting.administrator import build_administrator_app
from umbod.mcp.agent_behaviour.reservations import connector_tool_name_available
from umbod.mcp.auth.agent_tokens import create_public_agent_auth
from umbod.mcp.auth.factory import MCPAuthProvider, MCPAuthProviderFactory
from umbod.mcp.auth.group_scope import ALL_MCP_GROUPS, OneMcpGroup
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.public_app import build_starlette_app, create_runtime_context
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory, create_configured_openapi_runtime_adapters
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores, StoreBackedConnectorRuntimeStateSourceStrategy
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry import McpTelemetryDependencies
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.rest.main import create_app

pytestmark = pytest.mark.asyncio

_CREATE = "portable_connector_create_draft"
_SAVE = "portable_connector_save_revision"
_VALIDATE = "portable_connector_validate_revision"
_SUBMIT = "portable_connector_submit_revision"
_LIST = "portable_connector_list_drafts"
_READ = "portable_connector_read_draft"
_PREPARE_SETUP = "connector_prepare_setup"
_SETUP_STATUS = "connector_get_setup_status"
_SETUP_TOOLS = {_PREPARE_SETUP, _SETUP_STATUS}
_LOCAL_OAUTH_TOKEN = "test-issued-local-oauth-token"
_NAMES = {_CREATE, _SAVE, _VALIDATE, _SUBMIT, _LIST, _READ}
_AUTHORING_GUIDE = "umbod://admin/portable-connectors/authoring"
_ISSUER = "https://private-identity.example"
_AUTHOR = "private-author-subject"
_CLIENT_ID = "private-agent-client"
_PRIVATE_SOURCE = "private-source-marker"
_PROXY_PATH = "/mcp/proxies/portable-draft-scope-test"
_FIXTURE_DIRECTORY = Path(__file__).resolve().parents[1] / "infrastructure/portable_connectors/fixtures"
_FIXTURE = _FIXTURE_DIRECTORY / "issue_tracker.py"
_SUBMISSION_FIXTURE = _FIXTURE_DIRECTORY / "configuration_probe.py"


@dataclass(frozen=True)
class _Harness:
    app: Starlette
    settings: SystemSettingsService
    logs: InMemoryMcpToolInvocationLogSink
    database: Database
    failures: CapturingApplicationFailures

    async def managed_records(self) -> list[ManagedConnectorRow]:
        async with self.database.read_session() as session:
            return list(await session.find_many(MANAGED_CONNECTOR_TABLE, Query(NoFilter(), AllFields(), Unordered())))

    async def authoring_state(self) -> tuple[list[DraftRow], list[RevisionRow], list[ManagedConnectorRow]]:
        async with self.database.read_session() as session:
            drafts = list(await session.find_many(DRAFT_TABLE, Query(NoFilter(), AllFields(), Unordered())))
            revisions = list(await session.find_many(REVISION_TABLE, Query(NoFilter(), AllFields(), Unordered())))
        return drafts, revisions, await self.managed_records()

    async def set_enabled(self, enabled: bool) -> None:
        await self.settings.set_portable_connectors_enabled(
            "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=enabled),
        )

    def connect(self, token: str, path: str = "/mcp") -> Client:
        def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app), **kwargs)

        transport = StreamableHttpTransport(
            f"http://localhost{path}", headers={"Authorization": f"Bearer {token}"},
            httpx_client_factory=create_http_client,
        )
        return Client(transport, timeout=12, mode="legacy")


def _token_claims(issuer: str, subject: str, *, administrator: bool) -> dict[str, Any]:
    return {
        "client_id": _CLIENT_ID, "scopes": [], "iss": issuer, "sub": subject,
        "groups": ["umbod-admins"] if administrator else ["members"],
    }


class _GroupScopedTokenVerifier(StaticTokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await super().verify_token(token)
        if verified is None:
            return None
        scope = OneMcpGroup(kind="one", group_id="engineering") if token == "scoped_admin" else ALL_MCP_GROUPS
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=scope)


@asynccontextmanager
async def _harness(
    monkeypatch: pytest.MonkeyPatch, *,
    surface: Literal["administrator", "public", "proxy", "separate_public"] = "administrator",
    mode: Literal["direct", "deferred", "codemode"] = "direct",
    authentication: MCPAuthProvider | None = None,
    configured_settings: MCPAppSettings | None = None,
) -> AsyncIterator[_Harness]:
    persistence = await prepared_inmemory_runtime()
    settings = configured_settings or MCPAppSettings(
        mcp=MCPSettings(connector_tool_exposure_mode=mode, metrics_enabled=False, downstream_discovery_enabled=False, _env_file=None),
        mcp_administrator={"hosting": "separate" if surface in {"administrator", "separate_public"} else "shared"},
        _env_file=None,
    )
    logs = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
    provider = authentication if authentication is not None else _GroupScopedTokenVerifier(tokens={
        "admin": _token_claims(_ISSUER, _AUTHOR, administrator=True),
        "scoped_admin": _token_claims(_ISSUER, _AUTHOR, administrator=True),
        "member": _token_claims(_ISSUER, "member", administrator=False),
        "former_admin": _token_claims(_ISSUER, _AUTHOR, administrator=False),
        "other_subject": _token_claims(_ISSUER, "other-subject", administrator=True),
        "missing_issuer": {
            "client_id": _CLIENT_ID, "scopes": [], "sub": _AUTHOR, "groups": ["umbod-admins"],
        },
    })
    failures = CapturingApplicationFailures()
    telemetry = replace(create_configured_mcp_telemetry(settings), invocation_log_sink=logs, application_failures=failures)
    publishing = await create_connector_publishing_store(persistence.database)
    runtime = ConnectorRuntime(
        connector_registrations=[], connector_tool_mappings=[],
        connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
        connector_publishing_store=publishing,
    )
    try:
        if surface == "administrator":
            if configured_settings is None:
                def create_provider(_factory: MCPAuthProviderFactory, _settings: MCPAppSettings, _base_url: str) -> MCPAuthProvider:
                    return provider

                monkeypatch.setattr(MCPAuthProviderFactory, "create_for_base_url", create_provider)
            app = await build_administrator_app(settings, runtime, persistence, telemetry=telemetry)
        else:
            public_provider = (
                create_public_agent_auth(provider, create_agent_credential_verifier(persistence.database))
                if configured_settings is None else authentication or MCPAuthProviderFactory().create(settings)
            )
            assert public_provider is not None
            app = await _public_app(settings, runtime, persistence, public_provider, telemetry, with_proxy=surface == "proxy")
        service = create_system_settings_service_with_defaults(persistence.database, defaults=ConfiguredSystemSettingsDefaults(settings))
        async with app.router.lifespan_context(app):
            yield _Harness(app, service, logs, persistence.database, failures)
    finally:
        await persistence.shutdown()


@pytest.mark.parametrize("enabled", [False, True])
async def test_shared_and_dedicated_admin_discovery_contracts_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> None:
    async with _harness(monkeypatch) as dedicated, dedicated.connect("admin") as client:
        await dedicated.set_enabled(enabled)
        tools = {tool.name: tool for tool in await client.list_tools()}
        resources = {resource.uri: resource for resource in await client.list_resources()}
        templates = {template.uriTemplate: template for template in await client.list_resource_templates()}

    assert {"admin_discover", "admin_inspect", "admin_apply"} | _SETUP_TOOLS <= tools.keys()
    assert _NAMES.intersection(tools) == (_NAMES if enabled else set())
    async with _harness(monkeypatch, surface="separate_public") as public, public.connect("admin") as client:
        await public.set_enabled(enabled)
        public_tools = {tool.name for tool in await client.list_tools()}
        public_resources = {resource.uri for resource in await client.list_resources()}
        public_templates = {template.uriTemplate for template in await client.list_resource_templates()}

    async with _harness(monkeypatch, surface="public") as shared, shared.connect("admin") as client:
        await shared.set_enabled(enabled)
        shared_tools = {tool.name: tool for tool in await client.list_tools()}
        shared_resources = {resource.uri: resource for resource in await client.list_resources()}
        shared_templates = {template.uriTemplate: template for template in await client.list_resource_templates()}

    assert tools == {name: tool for name, tool in shared_tools.items() if name not in public_tools}
    assert resources == {uri: resource for uri, resource in shared_resources.items() if uri not in public_resources}
    assert templates == {uri: template for uri, template in shared_templates.items() if uri not in public_templates}

    async with _packaged_setup_harness(monkeypatch, tmp_path) as (local, client, _):
        await local.set_enabled(enabled)
        local_tools = {tool.name: tool for tool in await client.list_tools() if tool.name in tools}
        assert local_tools == tools


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_setup_state_is_shared_across_administrators(
    monkeypatch: pytest.MonkeyPatch, surface: Literal["administrator", "public"],
) -> None:
    async with _harness(monkeypatch, surface=surface) as harness:
        async with harness.connect("admin") as creator:
            prepared = _payload(await creator.call_tool(_PREPARE_SETUP, {"request": _downstream_arguments()}))
        query = {"request": {"operation": "read_setup", "setup_id": prepared["result"]["setup_id"]}}
        async with harness.connect("other_subject") as administrator:
            read = _payload(await administrator.call_tool(_SETUP_STATUS, query))
            assert read["result"] == prepared["result"]
        async with harness.connect("member") as member:
            assert _SETUP_TOOLS.isdisjoint(tool.name for tool in await member.list_tools())
            assert (await member.call_tool(_SETUP_STATUS, query, raise_on_error=False)).is_error


async def _public_app(
    settings: MCPAppSettings, runtime: ConnectorRuntime, persistence: PersistenceRuntime,
    provider: AuthProvider, telemetry: McpTelemetryDependencies, *, with_proxy: bool,
) -> Starlette:
    if with_proxy:
        await ConnectorDefinitionStoreService(persistence.database, CONNECTOR_DEFINITION_TABLE).save(
            SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
                connector_id="scope-test", display_name="Scope test", tool_name_prefix="scope_test",
                endpoint_url="https://scope.example.test/mcp", public_path=_PROXY_PATH,
            )),
        )
        await (await create_connector_publishing_store(persistence.database)).publish_connector("scope-test")
    config = PublicAppConfig(
        settings=settings, connector_runtime=runtime, source_stores=ConnectorRuntimeSourceStores(),
        configured_source_strategy=StoreBackedConnectorRuntimeStateSourceStrategy(), stateless_http=False,
        api_base_url=None, persistence_runtime=persistence, auth_provider=provider, telemetry=telemetry,
    )
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    context = await create_runtime_context(
        config, downstream_client_factory=await create_configured_downstream_client_factory(settings, persistence.database, ciphers=ciphers),
        openapi_adapters=create_configured_openapi_runtime_adapters(settings),
        ciphers=ciphers,
    )
    return await build_starlette_app(context)


def _payload(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error
    assert result.structured_content is not None
    return result.structured_content


def _failure(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error and result.structured_content is None
    assert result.meta is not None
    return result.meta["computerlove.tech/umbod"]["guidance"]


def _authoring_calls(source: str, draft_id: str, revision_id: str) -> dict[str, dict[str, str]]:
    revision = {"draft_id": draft_id, "revision_id": revision_id}
    return {
        _LIST: {},
        _READ: {"draft_id": draft_id},
        _CREATE: {"source": source},
        _SAVE: {"draft_id": draft_id, "expected_revision_id": revision_id, "source": source},
        _VALIDATE: revision,
        _SUBMIT: revision,
    }


@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_shared_mcp_exposes_all_admin_tools_as_direct_tools(
    mode: Literal["direct", "deferred", "codemode"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch, surface="public", mode=mode) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        tools = {tool.name for tool in await client.list_tools()}
        assert _NAMES | _SETUP_TOOLS | {"admin_discover", "admin_inspect", "admin_apply"} <= tools
        if mode != "direct":
            search = await client.call_tool("search_tools", {"query": "portable connector create draft"})
            assert all(name not in repr(search.content) for name in _NAMES)


async def test_public_mcp_does_not_expose_admin_tools_when_hosted_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch, surface="separate_public") as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        tools = {tool.name for tool in await client.list_tools()}
        assert not (_NAMES | _SETUP_TOOLS | {"admin_discover", "admin_inspect", "admin_apply"}) & tools
        assert (await client.call_tool(_CREATE, {"source": "1"}, raise_on_error=False)).is_error
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("simulated_admin", [False, True])
async def test_local_dev_http_profile_and_mcp_draft_author_agree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, simulated_admin: bool,
) -> None:
    token = jwt.encode({
        "sub": "compose-author", "email": "raw@example.com", "groups": ["umbod-admins", "engineering"],
    }, "", algorithm="none")
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.setenv("UMBOD_AUTH", "dev")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "inmemory")
    monkeypatch.setenv("UMBOD_MCP_TEST_BEARER_TOKEN", token)
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN", str(simulated_admin))
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_NAME", "Configured Name")
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_EMAIL", "configured@example.com")
    settings = load_app_config_without_env_file()
    settings.rest.metrics_enabled = False
    settings.mcp.metrics_enabled = False
    app = create_app(settings, [])
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as rest:
        profile = await rest.get("/api/me/profile", headers={"Authorization": f"Bearer {token}"})
    assert profile.status_code == 200
    assert profile.json()["user"] == {
        "id": "compose-author", "email": "configured@example.com", "name": "Configured Name", "picture": None,
    }
    assert profile.json()["capabilities"]["administration"] is simulated_admin

    shared = settings.model_copy(update={
        "mcp_administrator": settings.mcp_administrator.model_copy(update={"hosting": "shared"}),
    })
    async with _harness(monkeypatch, surface="public", configured_settings=shared) as public, public.connect(token) as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert ("admin_discover" in tools) is simulated_admin
        assert _CREATE not in tools
        await public.set_enabled(True)
        assert (_CREATE in {tool.name for tool in await client.list_tools()}) is simulated_admin

    async with _harness(monkeypatch, configured_settings=settings) as administrator, administrator.connect(token) as client:
        await administrator.set_enabled(True)
        assert (_CREATE in {tool.name for tool in await client.list_tools()}) is simulated_admin
        result = await client.call_tool(_CREATE, {"source": "local source"}, raise_on_error=False)
        if simulated_admin:
            head = _payload(await client.call_tool(_READ, {"draft_id": _payload(result)["draft_id"]}))
            assert head["head_authored_by"] == {"issuer": LOCAL_DEVELOPMENT_ISSUER, "subject": profile.json()["user"]["id"]}
        else:
            assert result.is_error
            assert await administrator.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_disabled_setting_hides_and_denies_all_authoring_tools(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as client:
        await harness.set_enabled(False)
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        for name, arguments in _authoring_calls("1", str(uuid4()), str(uuid4())).items():
            assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error, name
        assert not any(event.kind is ApplicationFailureKind.PORTABLE_DRAFT_SETTINGS for event in harness.failures.events)
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_administrator_discovers_and_reads_portable_authoring_guide(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        resources = await client.list_resources()
        guide = next(resource for resource in resources if str(resource.uri) == _AUTHORING_GUIDE)
        assert guide.mime_type == "text/markdown"
        create = next(tool for tool in await client.list_tools() if tool.name == _CREATE)
        assert str(guide.uri) in (create.description or "")
        content, = await client.read_resource(str(guide.uri))
        assert isinstance(content, TextResourceContents)
        assert content.mime_type == "text/markdown"
        assert "umbod_sdk.connectors" in content.text
        assert all(f"`{name}`" in content.text for name in _NAMES)

        await harness.set_enabled(False)
        assert all(str(resource.uri) != _AUTHORING_GUIDE for resource in await client.list_resources())
        with pytest.raises(MCPError, match="not found"):
            await client.read_resource(_AUTHORING_GUIDE)


@pytest.mark.parametrize(("surface", "token"), [
    ("public", "member"), ("public", "missing_issuer"), ("separate_public", "admin"),
    ("administrator", "member"), ("administrator", "missing_issuer"),
])
async def test_authoring_guide_is_unavailable_outside_verified_administrator_access(
    surface: Literal["public", "administrator", "separate_public"], token: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch, surface=surface) as harness, harness.connect(token) as client:
        await harness.set_enabled(True)
        assert all(str(resource.uri) != _AUTHORING_GUIDE for resource in await client.list_resources())
        with pytest.raises(MCPError, match="not found"):
            await client.read_resource(_AUTHORING_GUIDE)


async def test_same_administrator_session_observes_portable_drafts_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        session_id = client.transport.get_session_id()
        assert session_id is not None
        baseline = {tool.name for tool in await client.list_tools()}
        assert not _NAMES.intersection(baseline)
        assert "admin_discover" in baseline

        await harness.set_enabled(True)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert tools.keys() == baseline | _NAMES
        required_fields = {
            _CREATE: {"source"}, _SAVE: {"source", "draft_id", "expected_revision_id"},
            _VALIDATE: {"draft_id", "revision_id"}, _SUBMIT: {"draft_id", "revision_id"},
        }
        for name, fields in required_fields.items():
            schema = tools[name].input_schema
            assert set(schema["required"]) == fields == schema["properties"].keys()
            assert not schema["additionalProperties"]
            for field in fields - {"source"}:
                assert schema["properties"][field]["format"] == "uuid"
        assert tools[_CREATE].input_schema["properties"]["source"]["maxLength"] == 65536
        assert "UTF-8" in (tools[_CREATE].description or "")
        assert "expected_revision_id" in (tools[_SAVE].description or "")
        source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
        receipt = _payload(await client.call_tool(_CREATE, {"source": source}))
        state = await harness.authoring_state()

        await harness.set_enabled(False)
        assert {tool.name for tool in await client.list_tools()} == baseline
        for name, arguments in _authoring_calls(source, receipt["draft_id"], receipt["revision_id"]).items():
            guidance = _failure(await client.call_tool(name, arguments, raise_on_error=False))
            assert guidance["error"]["code"] == "portable_drafts_disabled", name
        assert await harness.authoring_state() == state
        assert client.transport.get_session_id() == session_id


async def test_administrator_mcp_rejects_unauthenticated_authoring_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch) as harness, httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=harness.app), base_url="http://localhost",
        headers={"Accept": "application/json, text/event-stream"},
    ) as client:
        await harness.set_enabled(True)
        messages = [
            {"method": "tools/list", "params": {}},
            *(
                {"method": "tools/call", "params": {"name": name, "arguments": arguments}}
                for name, arguments in _authoring_calls("1", str(uuid4()), str(uuid4())).items()
            ),
        ]
        for request in messages:
            response = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, **request})
            assert response.status_code == 401
            assert all(name not in response.text for name in _NAMES)
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
@pytest.mark.parametrize("token", ["member", "former_admin", "missing_issuer", "scoped_admin"])
async def test_administrator_mcp_denies_authoring_without_instance_wide_verified_admin_access(
    surface: Literal["administrator", "public"], token: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with _harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as owner, harness.connect(token) as client:
        await harness.set_enabled(True)
        receipt = _payload(await owner.call_tool(_CREATE, {"source": source}))
        state = await harness.authoring_state()
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        unknown_name = "unknown_authoring_tool"
        unknown = await client.call_tool(unknown_name, {}, raise_on_error=False)
        assert unknown.is_error and unknown.structured_content is None
        assert isinstance(unknown.content[0], TextContent)
        for name, arguments in _authoring_calls(source, receipt["draft_id"], receipt["revision_id"]).items():
            denied = await client.call_tool(name, arguments, raise_on_error=False)
            assert denied.is_error and denied.structured_content is None
            assert isinstance(denied.content[0], TextContent)
            assert denied.content[0].text == unknown.content[0].text.replace(unknown_name, name)
        assert await harness.authoring_state() == state


async def test_shared_mcp_hides_draft_authoring_from_authenticated_agent_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch, surface="public") as harness:
        await harness.set_enabled(True)
        await create_group_management(harness.database).register_group(RegisterGroup(group_id="umbod-admins"))
        credentials = create_agent_credential_service(harness.database, AdministratorAccess("umbod-admins"))
        issued = await credentials.create(
            AdministratorPrincipal(memberships=("umbod-admins",)),
            CreateAgent(display_name="Automation", group_id="umbod-admins", expires_at=datetime.now(UTC) + timedelta(hours=1)),
        )
        async with harness.connect(issued.token.get_secret_value()) as client:
            assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
            assert all(str(resource.uri) != _AUTHORING_GUIDE for resource in await client.list_resources())
            assert (await client.call_tool(_CREATE, {"source": "1"}, raise_on_error=False)).is_error
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_exact_revision_validation_is_offline_and_does_not_expose_source_or_actor(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _FIXTURE.read_text(encoding="utf-8")
    async with _harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        private = f"# {_PRIVATE_SOURCE}\r\nimport requests\r\n"
        original = _payload(await client.call_tool(_CREATE, {"source": private}))
        assert original["source_sha256"] == sha256(private.encode()).hexdigest()
        command = {"source": source, "draft_id": original["draft_id"], "expected_revision_id": original["revision_id"]}
        corrected = _payload(await client.call_tool(_SAVE, command))
        state = await harness.authoring_state()
        stale = await client.call_tool(_SAVE, command, raise_on_error=False)
        guidance = _failure(stale)
        assert guidance["error"]["code"] == "draft_head_changed"
        assert guidance["error"]["message"] == (
            "The expected revision is no longer current. Read the latest head with portable_connector_read_draft "
            "and reconcile your changes before saving; do not blindly retry."
        )
        assert guidance["operation_state"] == "not_started"
        assert guidance["recovery"]["retry"] == "after_correction"
        assert await harness.authoring_state() == state

        original_result = await client.call_tool(_VALIDATE, {"draft_id": original["draft_id"], "revision_id": original["revision_id"]})
        invalid = _payload(original_result)
        assert invalid["revision_id"] == original["revision_id"]
        assert invalid["status"] == "invalid"
        assert invalid["diagnostics"][0]["code"] == "import_unavailable"
        assert invalid["diagnostics"][0]["line"] == 2
        assert "HttpContext" in repr(original_result.content)
        assert _PRIVATE_SOURCE not in repr(original_result)

        validated = _payload(await client.call_tool(_VALIDATE, {"draft_id": corrected["draft_id"], "revision_id": corrected["revision_id"]}))
        assert validated["revision_id"] == corrected["revision_id"]
        assert validated["status"] == "valid"
        assert validated["checks"] == {"load": "passed", "manifest": "passed", "handler_imports": "passed", "handler_execution": "not_checked"}
        assert all("issue_tracker" not in tool.name for tool in await client.list_tools())

        private_records = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in _NAMES]
        assert len(private_records) == 5
        for forbidden in (_ISSUER, _AUTHOR, _CLIENT_ID, client.transport.get_session_id(), _PRIVATE_SOURCE, original["draft_id"], original["revision_id"], corrected["revision_id"]):
            assert forbidden not in repr(private_records)


@pytest.mark.parametrize("token", ["admin", "other_subject"])
async def test_administrator_cannot_discover_or_author_pre_change_private_drafts(
    token: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with _harness(monkeypatch) as harness, harness.connect(token) as admin:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await admin.list_tools()}
        draft_id, revision_id = str(uuid4()), str(uuid4())
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(DRAFT_TABLE, InsertCommand(row=DraftRow(
                draft_id=draft_id, issuer=_ISSUER, subject=_AUTHOR, head_revision_id=revision_id,
            )))
            await session.insert(REVISION_TABLE, InsertCommand(row=RevisionRow(
                draft_id=draft_id, revision_id=revision_id, source=source, source_sha256=sha256(source.encode()).hexdigest(),
            )))
        state = await harness.authoring_state()
        legacy_calls = _authoring_calls(source, draft_id, revision_id)
        missing_calls = _authoring_calls(source, str(uuid4()), revision_id)
        assert _payload(await admin.call_tool(_LIST, {})) == {"drafts": [], "next_after_draft_id": None}
        for name in (_READ, _SAVE, _VALIDATE, _SUBMIT):
            inaccessible = _failure(await admin.call_tool(name, legacy_calls[name], raise_on_error=False))
            missing = _failure(await admin.call_tool(name, missing_calls[name], raise_on_error=False))
            assert inaccessible == missing
            assert inaccessible["error"]["code"] == "draft_revision_not_found", name
        assert await harness.authoring_state() == state


async def test_second_administrator_discovers_revises_and_submits_shared_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    replacement = f"{source}\n# {_PRIVATE_SOURCE}\n\n"
    async with _harness(monkeypatch) as harness, harness.connect("admin") as creator, harness.connect("other_subject") as editor:
        await harness.set_enabled(True)
        receipt = _payload(await creator.call_tool(_CREATE, {"source": source}))
        page = _payload(await editor.call_tool(_LIST, {"limit": 1}))
        assert page["next_after_draft_id"] is None
        [listed] = page["drafts"]
        assert listed == {
            "draft_id": receipt["draft_id"], "visibility": "shared", "head_revision_id": receipt["revision_id"],
            "source_sha256": receipt["source_sha256"], "created_by": {"issuer": _ISSUER, "subject": _AUTHOR},
            "head_authored_by": {"issuer": _ISSUER, "subject": _AUTHOR}, "validation": None,
        }
        draft = {"draft_id": listed["draft_id"]}
        assert _payload(await editor.call_tool(_READ, draft)) == {**listed, "source": source}

        revised = _payload(await editor.call_tool(_SAVE, {
            **draft, "expected_revision_id": listed["head_revision_id"], "source": replacement,
        }))
        revision = {**draft, "revision_id": revised["revision_id"]}
        validated = _payload(await editor.call_tool(_VALIDATE, revision))
        assert validated["status"] == "valid"
        assert _payload(await creator.call_tool(_READ, draft)) == {
            **listed, "head_revision_id": revised["revision_id"], "source_sha256": sha256(replacement.encode()).hexdigest(),
            "head_authored_by": {"issuer": _ISSUER, "subject": "other-subject"}, "source": replacement,
            "validation": {"status": validated["status"], "profile_id": validated["profile_id"]},
        }
        submitted = _payload(await editor.call_tool(_SUBMIT, revision))
        assert submitted["status"] == "inactive"
        assert _payload(await creator.call_tool(_SUBMIT, revision)) == submitted
        discovery_logs = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in {_LIST, _READ}]
        assert len(discovery_logs) == 3
        for value in (_ISSUER, _AUTHOR, "other-subject", _PRIVATE_SOURCE, receipt["draft_id"], receipt["revision_id"]):
            assert value not in repr(discovery_logs)


async def test_draft_list_continues_after_the_returned_draft_id(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        draft_ids = sorted([
            _payload(await client.call_tool(_CREATE, {"source": source}))["draft_id"]
            for source in ("first", "second")
        ])
        first = _payload(await client.call_tool(_LIST, {"limit": 1}))
        assert [row["draft_id"] for row in first["drafts"]] == draft_ids[:1]
        assert first["next_after_draft_id"] == draft_ids[0]
        last = _payload(await client.call_tool(_LIST, {"limit": 1, "after_draft_id": first["next_after_draft_id"]}))
        assert [row["draft_id"] for row in last["drafts"]] == draft_ids[1:]
        assert last["next_after_draft_id"] is None


@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": "25"}, {"after_draft_id": "not-a-uuid"}])
async def test_draft_list_rejects_invalid_page_arguments(
    arguments: dict[str, int | str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        result = await client.call_tool(_LIST, arguments, raise_on_error=False)
        assert _failure(result)["error"]["code"] == "invalid_arguments"


async def test_google_verified_subject_can_author_without_an_issuer_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GoogleProvider(
        client_id=_CLIENT_ID, client_secret="unused", base_url="http://localhost",
        jwt_signing_key="portable-drafts-test-signing-key",
    )
    verify = AsyncMock(return_value=AccessToken(
        token="admin", client_id=_CLIENT_ID, scopes=provider.required_scopes,
        claims={"sub": _AUTHOR, "groups": ["umbod-admins"]},
    ))
    monkeypatch.setattr(provider, "verify_token", verify)
    async with _harness(monkeypatch, authentication=provider) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await client.list_tools()}
        receipt = _payload(await client.call_tool(_CREATE, {"source": "1"}))
        assert receipt["draft_id"]
        assert verify.await_count > 0


@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        ({"source": "   "}, "invalid_draft_source"),
        ({"source": "🙂" * 16385}, "invalid_draft_source"),
        ({"source": "0", _PRIVATE_SOURCE: _PRIVATE_SOURCE}, "invalid_arguments"),
    ],
)
async def test_create_rejects_bad_arguments_without_echoing_values(
    arguments: dict[str, str], expected_code: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        result = await client.call_tool(_CREATE, arguments, raise_on_error=False)
        assert _failure(result)["error"]["code"] == expected_code
        assert _PRIVATE_SOURCE not in repr(result)


async def test_draft_tools_are_not_exposed_on_a_connector_scoped_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch, surface="proxy") as harness, harness.connect("admin") as public:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await public.list_tools()}
        assert any(str(resource.uri) == _AUTHORING_GUIDE for resource in await public.list_resources())
        async with harness.connect("admin", _PROXY_PATH) as client:
            assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
            assert all(str(resource.uri) != _AUTHORING_GUIDE for resource in await client.list_resources())
            with pytest.raises(MCPError, match="not found"):
                await client.read_resource(_AUTHORING_GUIDE)
            for name, arguments in _authoring_calls("1", str(uuid4()), str(uuid4())).items():
                assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error, name
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize(
    ("error", "code", "state"),
    [
        (PersistenceBusyError, "draft_read_unavailable", "not_started"),
        (RuntimeError, "tool_operation_failed", "unknown"),
    ],
)
async def test_create_storage_errors_distinguish_unavailability_from_an_unexpected_failure(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception], code: str, state: str,
) -> None:
    @asynccontextmanager
    async def unavailable(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        raise error(_PRIVATE_SOURCE)
        yield

    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        with monkeypatch.context() as patch:
            patch.setattr(harness.database, "session", unavailable)
            result = await client.call_tool(_CREATE, {"source": _PRIVATE_SOURCE}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == code
        assert guidance["operation_state"] == state
        assert _PRIVATE_SOURCE not in repr(result)
        if state == "not_started":
            assert "No write was attempted" in repr(result.content)
        assert await harness.authoring_state() == ([], [], [])


async def test_validation_storage_preflight_failure_reports_no_write_attempted(monkeypatch: pytest.MonkeyPatch) -> None:
    async def cannot_record(
        _store: DatabaseDraftStore, _author: AdministratorDraftAuthor, _draft_id: UUID, _revision_id: UUID,
        _validation: DraftValidationSummary,
    ) -> None:
        raise DraftReadUnavailable(_PRIVATE_SOURCE)

    monkeypatch.setattr(DatabaseDraftStore, "record_validation", cannot_record)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = _payload(await client.call_tool(_CREATE, {"source": "1"}))
        revision = {"draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"]}
        result = await client.call_tool(_VALIDATE, revision, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "draft_validation_unavailable"
        assert guidance["operation_state"] == "not_started"
        assert "No write was attempted" in repr(result.content)
        assert _PRIVATE_SOURCE not in repr(result)


async def test_uncertain_draft_write_requires_inspection_and_hides_storage_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def write_unconfirmed(
        _store: DatabaseDraftStore, _author: AdministratorDraftAuthor, _revision: DraftRevision,
    ) -> None:
        raise DraftWriteUnconfirmed(_PRIVATE_SOURCE)

    monkeypatch.setattr(DatabaseDraftStore, "create", write_unconfirmed)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        result = await client.call_tool(_CREATE, {"source": _PRIVATE_SOURCE}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["operation_state"] == "unknown"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert "Do not retry blindly" in repr(result.content)
        assert _PRIVATE_SOURCE not in repr(result)


async def test_validator_startup_failure_reports_that_validation_did_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def validation_unavailable(*, max_processes: int, deadline_seconds: float) -> AsyncIterator[Never]:
        raise OSError(_PRIVATE_SOURCE)
        yield

    monkeypatch.setattr("umbod.mcp.administrator.composition.open_portable_draft_validator", validation_unavailable)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = _payload(await client.call_tool(_CREATE, {"source": "1"}))
        result = await client.call_tool(_VALIDATE, {"draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"]}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "draft_validation_unavailable"
        assert guidance["operation_state"] == "not_started"
        assert _PRIVATE_SOURCE not in repr(result)
        [event] = [
            event for event in harness.failures.events
            if event.kind is ApplicationFailureKind.PORTABLE_DRAFT_VALIDATION_STARTUP
        ]
        assert dict(event.attributes)["exception.type"] == "OSError"
        assert _PRIVATE_SOURCE not in event.model_dump_json()


async def test_validator_outage_is_a_tool_error_not_a_source_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    async def validate_unavailable(_validator: PortableDraftValidation, _revision: DraftRevision) -> DraftValidationReport:
        raise DraftValidationUnavailable(_PRIVATE_SOURCE)

    monkeypatch.setattr(PortableDraftValidation, "validate_saved_revision", validate_unavailable)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = _payload(await client.call_tool(_CREATE, {"source": _PRIVATE_SOURCE}))
        result = await client.call_tool(_VALIDATE, {"draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"]}, raise_on_error=False)
        assert _failure(result)["error"]["code"] == "draft_validation_unavailable"
        assert _PRIVATE_SOURCE not in repr(result)


async def test_administrator_submits_exact_revision_without_publishing(monkeypatch: pytest.MonkeyPatch) -> None:
    source = f"{_SUBMISSION_FIXTURE.read_text(encoding='utf-8')}\n# {_PRIVATE_SOURCE}"
    async with _harness(monkeypatch) as harness, harness.connect("admin") as admin:
        session_id = admin.transport.get_session_id()
        assert not connector_tool_name_available("portable_connector", "submit_revision", additional_reserved_names=frozenset())
        assert not connector_tool_name_available("another_connector", _SUBMIT, additional_reserved_names=frozenset())
        await harness.set_enabled(True)

        saved = _payload(await admin.call_tool(_CREATE, {"source": source}))
        revision = {"draft_id": saved["draft_id"], "revision_id": saved["revision_id"]}
        assert _payload(await admin.call_tool(_VALIDATE, revision))["status"] == "valid"
        assert await harness.managed_records() == []
        head = _payload(await admin.call_tool(_SAVE, {
            "draft_id": saved["draft_id"], "expected_revision_id": saved["revision_id"],
            "source": source.replace("Workspace", "Changed workspace"),
        }))
        bad_input = await admin.call_tool(_SUBMIT, {**revision, "report": _PRIVATE_SOURCE}, raise_on_error=False)
        assert _failure(bad_input)["error"]["code"] == "invalid_arguments"
        assert _PRIVATE_SOURCE not in repr(bad_input)

        submitted = _payload(await admin.call_tool(_SUBMIT, revision))
        assert submitted == {"connector_id": submitted["connector_id"], "revision_id": saved["revision_id"], "status": "inactive"}
        assert UUID(submitted["connector_id"]).version == 4
        assert submitted["connector_id"] not in revision.values()
        assert _payload(await admin.call_tool(_SUBMIT, revision)) == submitted
        records = await harness.managed_records()
        assert len(records) == 1
        row = records[0]
        assert row.display_name == "Configuration probe"
        assert row.revision_id == saved["revision_id"]
        assert row.source_sha256 == saved["source_sha256"]
        assert loads(row.configuration_schema_json)["properties"]["workspace"]["title"] == "Workspace"
        assert not {"source", "subject", "issuer", "manifest"}.intersection(row.model_dump())
        conflict = await admin.call_tool(_SUBMIT, {**revision, "revision_id": head["revision_id"]}, raise_on_error=False)
        guidance = _failure(conflict)
        assert guidance["error"]["code"] == "portable_submission_conflict"
        assert guidance["error"]["message"] == (
            "This draft already has a different submitted revision. Only the original submitted revision can be resubmitted."
        )
        assert guidance["operation_state"] == "not_started"
        assert guidance["recovery"]["retry"] == "after_correction"
        publishing = await create_connector_publishing_store(harness.database)
        assert not await publishing.is_published(portable_permission_id(UUID(submitted["connector_id"])))

        private_logs = [
            record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") == _SUBMIT
        ]
        assert private_logs
        for forbidden in (*revision.values(), _ISSUER, _AUTHOR, _CLIENT_ID, session_id, _PRIVATE_SOURCE):
            assert forbidden not in repr(private_logs)


async def test_submitting_a_portable_http_revision_keeps_it_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",',
        'configuration={"type": "object", "additionalProperties": False,',
    )
    async with _harness(monkeypatch) as harness, harness.connect("admin") as admin:
        await harness.set_enabled(True)
        saved = _payload(await admin.call_tool(_CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submitted = _payload(await admin.call_tool(_SUBMIT, revision))

        assert submitted["revision_id"] == saved["revision_id"]
        assert submitted["status"] == "inactive"
        assert _payload(await admin.call_tool(_SUBMIT, revision)) == submitted
        published = await create_connector_publishing_store(harness.database)
        assert not await published.is_published(portable_permission_id(UUID(submitted["connector_id"])))


async def test_saving_and_validating_a_new_revision_does_not_change_the_published_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client, harness.connect("other_subject") as editor:
        await harness.set_enabled(True)
        saved = _payload(await client.call_tool(_CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submitted = _payload(await client.call_tool(_SUBMIT, revision))
        connector_id = UUID(submitted["connector_id"])
        publication_id = portable_permission_id(connector_id)
        publishing = await create_connector_publishing_store(harness.database)
        await publishing.publish_connector(publication_id)
        reader = DatabasePinnedPortableSourceReader(harness.database)
        published = await reader.read_pinned_source(connector_id)
        listed = {tool.name for tool in await client.list_tools()}

        updated = _payload(await editor.call_tool(_SAVE, {
            "draft_id": saved["draft_id"], "expected_revision_id": saved["revision_id"],
            "source": source.replace("Workspace", "Updated workspace"),
        }))
        edited_revision = {"draft_id": updated["draft_id"], "revision_id": updated["revision_id"]}
        validation = _payload(await editor.call_tool(_VALIDATE, edited_revision))
        conflict = _failure(await editor.call_tool(_SUBMIT, edited_revision, raise_on_error=False))

        assert conflict["error"]["code"] == "portable_submission_conflict"
        assert validation["status"] == "valid"
        assert updated["source_sha256"] != published.source_sha256
        assert await publishing.is_published(publication_id)
        assert await reader.read_pinned_source(connector_id) == published
        assert {tool.name for tool in await client.list_tools()} == listed


@pytest.mark.parametrize(
    ("old", "new", "expected_code"),
    [
        ('"workspace"', '"secret_token"', "portable_submission_unsupported_configuration"),
        ('"workspace"', '"constructor"', "portable_submission_unsupported_configuration"),
        ('"workspace"', '"requestSubmit"', "portable_submission_unsupported_configuration"),
        ('"workspace"', '"checkValidity"', "portable_submission_unsupported_configuration"),
        ('"workspace"', '"reportValidity"', "portable_submission_unsupported_configuration"),
        ('"type": "string", "title": "Workspace"', '"type": "object", "title": "Workspace"', "portable_submission_unsupported_configuration"),
        ('"minLength": 1', '"minLength": 10000', "portable_submission_unsupported_configuration"),
        ('"title": "Workspace"', '"title": "Database password"', "portable_submission_unsupported_configuration"),
        ('"title": "Workspace"', '"$ref": "#"', "portable_submission_unsupported_configuration"),
        ('"title": "Workspace"', '"default": "private-source-marker"', "portable_submission_unsupported_configuration"),
        ('"additionalProperties": False', '"additionalProperties": True', "portable_submission_unsupported_configuration"),
        ('from umbod_sdk.connectors import ConfigurationCheckResult, Connector', 'def broken(:',
         "portable_submission_invalid_revision"),
    ],
)
async def test_submit_refuses_ineligible_revision_without_writing(
    old: str, new: str, expected_code: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8").replace(old, new)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        stored = _payload(await client.call_tool(_CREATE, {"source": source}))
        result = await client.call_tool(_SUBMIT, {
            "draft_id": stored["draft_id"], "revision_id": stored["revision_id"],
        }, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == expected_code
        assert guidance["operation_state"] == "not_started"
        assert _PRIVATE_SOURCE not in repr(result)
        assert await harness.managed_records() == []


async def test_unreadable_settings_hide_and_deny_cached_authoring_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await client.list_tools()}
        source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
        stored = _payload(await client.call_tool(_CREATE, {"source": source}))
        state = await harness.authoring_state()

        async def unavailable(_store: DatabaseSystemSettingsStore) -> Never:
            raise SettingsStorageUnavailable() from RuntimeError(_PRIVATE_SOURCE)

        monkeypatch.setattr(DatabaseSystemSettingsStore, "read", unavailable)
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        [event] = [event for event in harness.failures.events if event.kind is ApplicationFailureKind.PORTABLE_DRAFT_SETTINGS]
        attributes = dict(event.attributes)
        assert attributes["reason"] == "settings_unavailable"
        assert attributes["exception.type"] == "SettingsStorageUnavailable"
        assert "RuntimeError: [message omitted]" in str(attributes["exception.stacktrace"])
        assert _PRIVATE_SOURCE not in event.model_dump_json()
        for name, arguments in _authoring_calls(source, stored["draft_id"], stored["revision_id"]).items():
            result = await client.call_tool(name, arguments, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "portable_drafts_disabled", name
            assert _PRIVATE_SOURCE not in repr(result)
        assert await harness.authoring_state() == state


@pytest.mark.parametrize("is_valid", [True, False], ids=["receipt", "invalid-revision"])
async def test_overlapping_submissions_of_same_revision_share_one_outcome(
    monkeypatch: pytest.MonkeyPatch, is_valid: bool,
) -> None:
    validating = Event()
    release_validation = Event()
    second_read = Event()
    read_count = 0
    validation_count = 0
    validate = PortableDraftValidation.validate_saved_revision
    read = DatabaseDraftStore.read

    async def pause_validation(validator: PortableDraftValidation, revision: DraftRevision) -> DraftValidationReport:
        nonlocal validation_count
        validation_count += 1
        validating.set()
        await release_validation.wait()
        return await validate(validator, revision)

    async def track_read(
        store: DatabaseDraftStore, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID,
    ) -> DraftRevision:
        nonlocal read_count
        revision = await read(store, author, draft_id, revision_id)
        read_count += 1
        if read_count == 2:
            second_read.set()
        return revision

    monkeypatch.setattr(PortableDraftValidation, "validate_saved_revision", pause_validation)
    monkeypatch.setattr(DatabaseDraftStore, "read", track_read)
    async with _harness(monkeypatch) as harness, harness.connect("admin") as first, harness.connect("other_subject") as second:
        await harness.set_enabled(True)
        source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8") if is_valid else "def broken(:\n"
        stored = _payload(await first.call_tool(_CREATE, {"source": source}))
        revision = {key: stored[key] for key in ("draft_id", "revision_id")}
        async with TaskGroup() as calls:
            first_call = calls.create_task(first.call_tool(_SUBMIT, revision, raise_on_error=False))
            try:
                await wait_for(validating.wait(), timeout=5)
                second_call = calls.create_task(second.call_tool(_SUBMIT, revision, raise_on_error=False))
                await wait_for(second_read.wait(), timeout=5)
                completed, _ = await wait({second_call}, timeout=0.2)
                assert not completed
            finally:
                release_validation.set()
        assert validation_count == 1
        if is_valid:
            assert _payload(first_call.result()) == _payload(second_call.result())
            assert len(await harness.managed_records()) == 1
        else:
            for call in (first_call, second_call):
                guidance = _failure(call.result())
                assert guidance["error"]["code"] == "portable_submission_invalid_revision"
                assert guidance["error"]["message"] == (
                    "The saved revision did not pass offline validation. "
                    "Validate it for correction guidance before saving and submitting a new revision."
                )
                assert guidance["operation_state"] == "not_started"
                assert guidance["recovery"]["retry"] == "after_correction"
            assert await harness.managed_records() == []


async def test_submit_uncertain_write_reports_safe_inspection_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    async def unconfirmed(
        _store: DatabaseManagedConnectorStore, _submission: PortableConnectorSubmission,
    ) -> ManagedSubmissionWriteResult:
        raise ManagedSubmissionWriteUnconfirmed(_PRIVATE_SOURCE)

    monkeypatch.setattr(DatabaseManagedConnectorStore, "submit", unconfirmed)
    source = _SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with _harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        stored = _payload(await client.call_tool(_CREATE, {"source": source}))
        result = await client.call_tool(_SUBMIT, {
            "draft_id": stored["draft_id"], "revision_id": stored["revision_id"],
        }, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "portable_submission_write_unconfirmed"
        assert guidance["operation_state"] == "unknown"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert _PRIVATE_SOURCE not in repr(result)


@asynccontextmanager
async def _packaged_setup_harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> AsyncIterator[tuple[_Harness, Client, MCPAppSettings]]:
    settings = configure_local_runtime(tmp_path, 3197, 4371, False, log_level="INFO")
    provider = MCPAuthProviderFactory().create(settings)
    assert isinstance(provider, SingleTestUserOAuthProvider)
    provider.access_tokens[_LOCAL_OAUTH_TOKEN] = AccessToken(token=_LOCAL_OAUTH_TOKEN, client_id=_CLIENT_ID, scopes=[])
    async with _harness(
        monkeypatch, surface="public", configured_settings=settings, authentication=provider,
    ) as harness, harness.connect(_LOCAL_OAUTH_TOKEN) as client:
        await harness.set_enabled(True)
        yield harness, client, settings


def _prepare_arguments(connector_id: str, revision_id: str) -> dict[str, str]:
    return {
        "operation": "prepare_portable_http",
        "connector_id": connector_id, "expected_active_revision_id": revision_id, "target_id": "tracker",
        "origin": "HTTPS://API.example.test/", "authentication_type": "bearer", "idempotency_key": str(uuid4()),
    }


def _downstream_arguments() -> dict[str, str]:
    return {
        "operation": "prepare_downstream_mcp", "endpoint_url": "https://api.example.test/mcp",
        "display_name": "Issue tracker", "idempotency_key": str(uuid4()),
        "capability_description": "Search issue titles", "tool_name_prefix": "work_items",
        "public_path": "/mcp/proxies/issues",
    }


async def test_packaged_setup_discovers_closed_contracts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _NAMES | _SETUP_TOOLS <= tools.keys()
        prepare = tools[_PREPARE_SETUP]
        status = tools[_SETUP_STATUS]
        prepare_validator = Draft202012Validator(prepare.input_schema, format_checker=FormatChecker())
        status_validator = Draft202012Validator(status.input_schema, format_checker=FormatChecker())
        arguments = _prepare_arguments(str(uuid4()), str(uuid4()))
        assert prepare.input_schema["required"] == status.input_schema["required"] == ["request"]
        operations = {
            branch["properties"]["operation"]["const"]: branch
            for branch in prepare.input_schema["properties"]["request"]["oneOf"]
        }
        assert set(operations) == {"prepare_portable_http", "prepare_downstream_mcp"}
        downstream = operations["prepare_downstream_mcp"]
        assert set(downstream["required"]) == set(downstream["properties"]) == set(_downstream_arguments())
        assert downstream["properties"]["endpoint_url"]["type"] == "string"
        assert downstream["properties"]["display_name"]["maxLength"] == 128
        assert downstream["properties"]["idempotency_key"]["format"] == "uuid"
        assert "prepare_downstream_mcp" in prepare.description and "shared or personal" in prepare.description
        assert prepare_validator.is_valid({"request": _downstream_arguments()})
        branches = status.input_schema["properties"]["request"]["oneOf"]
        assert {branch["properties"]["operation"]["const"] for branch in branches} == {"read_setup", "recover_setup"}
        assert prepare.annotations.read_only_hint is False and status.annotations.read_only_hint is True
        assert "prepare_portable_http" in prepare.description
        assert "read_setup" in status.description and "recover_setup" in status.description
        assert prepare_validator.is_valid({"request": arguments})
        assert not prepare_validator.is_valid(arguments)
        assert not prepare_validator.is_valid({"request": arguments, "extra": True})
        assert not prepare_validator.is_valid({"request": {**arguments, "operation": "prepare_openapi"}})
        assert not prepare_validator.is_valid({"request": {**arguments, "bearer_token": _PRIVATE_SOURCE}})
        assert not prepare_validator.is_valid({"request": {**arguments, "authentication_type": "oauth"}})
        assert not prepare_validator.is_valid({"request": {**arguments, "target_id": "../tracker"}})
        assert not prepare_validator.is_valid({"request": {**arguments, "origin": "https://api.example.test:8443/path"}})
        assert "Never ask for a token in chat" in (prepare.description or "")
        assert "exactly one" in (status.description or "")
        key_query = {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}}
        id_query = {"request": {"operation": "read_setup", "setup_id": str(uuid4())}}
        assert status_validator.is_valid(key_query)
        assert status_validator.is_valid(id_query)
        for rejected in (
            {}, {"request": {}}, {"request": {"operation": _PRIVATE_SOURCE}}, {"request": {"setup_id": str(uuid4())}},
            {"request": {**key_query["request"], **id_query["request"]}},
            {"request": {**id_query["request"], "user_id": _PRIVATE_SOURCE}},
            {"request": {"operation": "recover_setup", "setup_id": str(uuid4())}},
        ):
            assert not status_validator.is_valid(rejected)
            result = await client.call_tool(_SETUP_STATUS, rejected, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _PRIVATE_SOURCE not in repr(result)


@pytest.mark.parametrize("tool", sorted(_SETUP_TOOLS))
async def test_packaged_setup_rejects_non_string_operations_privately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool: str,
) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        for operation in ([_PRIVATE_SOURCE], {"name": _PRIVATE_SOURCE}):
            result = await client.call_tool(tool, {"request": {"operation": operation}}, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _failure(result)["operation_state"] == "not_started"
            assert _PRIVATE_SOURCE not in repr(result)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


async def test_packaged_setup_rejects_and_does_not_echo_input(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        arguments = _prepare_arguments(str(uuid4()), str(uuid4()))
        for invalid in (
            {**arguments, "bearer_token": _PRIVATE_SOURCE, _PRIVATE_SOURCE: "value"},
            {**arguments, "origin": f"https://{_PRIVATE_SOURCE}@example.test:5432/path?query#fragment"},
        ):
            result = await client.call_tool(_PREPARE_SETUP, {"request": invalid}, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert "not_started" == _failure(result)["operation_state"]
            assert _PRIVATE_SOURCE not in repr(result)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


async def test_packaged_setup_links_to_workspace_and_ready_does_not_expose_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    source = _FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",',
        'configuration={"type": "object", "additionalProperties": False,',
    )
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        saved = _payload(await client.call_tool(_CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submission = await client.call_tool(_SUBMIT, revision)
        submitted = _payload(submission)
        assert submitted["active_revision_id"] == submitted["revision_id"] == saved["revision_id"]
        assert submitted["eligible_target_ids"] == ["tracker"]
        text = next(block.text for block in submission.content if isinstance(block, TextContent))
        assert f"Managed connector_id: {submitted['connector_id']}" in text
        assert f"Current active_revision_id: {submitted['active_revision_id']}" in text
        assert "Eligible target IDs: tracker" in text

        arguments = _prepare_arguments(submitted["connector_id"], submitted["active_revision_id"])
        arguments["configuration"] = {"project": "suggested-project"}
        prepared = await client.call_tool(_PREPARE_SETUP, {"request": arguments})
        assert _payload(prepared)["operation"] == "prepare_portable_http"
        pending = _payload(prepared)["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"] == f"http://127.0.0.1:3197/setup/{pending['setup_id']}"
        assert pending["review_url"] in repr(prepared.content)
        assert "do not poll continuously" in repr(prepared.content)
        retrieved = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}})
        assert _payload(retrieved) == {"operation": "recover_setup", "result": pending}
        repeat = await client.call_tool(_PREPARE_SETUP, {"request": {**arguments, "origin": "https://api.example.test"}})
        assert _payload(repeat) == _payload(prepared)

        await harness.set_enabled(False)
        other_kind = {**_downstream_arguments(), "idempotency_key": arguments["idempotency_key"]}
        conflict = await client.call_tool(_PREPARE_SETUP, {"request": other_kind}, raise_on_error=False)
        assert _failure(conflict)["error"]["code"] == "connector_setup_idempotency_conflict"
        for tool, request in (
            (_PREPARE_SETUP, arguments),
            (_SETUP_STATUS, {"operation": "read_setup", "setup_id": pending["setup_id"]}),
            (_SETUP_STATUS, {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}),
        ):
            denied = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            assert _failure(denied)["error"]["code"] == "connector_setup_not_found"
            assert pending["review_url"] not in repr(denied)
        await harness.set_enabled(True)

        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        bindings = DatabasePortableHttpAuthenticationStore(harness.database, ciphers.portable_http, bearer_encryption_available=True)
        setup = HttpSetupService(harness.database, bindings, clock=utc_now)
        assert not (await bindings.read(UUID(submitted["connector_id"]))).configured
        corrected_origin = "https://corrected.example.test"
        assert "suggested-project" not in repr(prepared)
        assert "suggested-project" not in repr(harness.logs.invocation_records())

        async def check_runtime(connector_id: UUID, values: dict[str, str]) -> bool:
            return str(connector_id) == submitted["connector_id"] and values == {"project": "corrected-project"}

        await setup.approve(UUID(pending["setup_id"]), BearerPortableHttp(
            origin=corrected_origin, authentication_type="bearer", bearer_token=_PRIVATE_SOURCE,
        ), {"project": "corrected-project"}, check_runtime)
        ready = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert _payload(ready)["operation"] == "read_setup"
        assert _payload(ready)["result"] == {key: value for key, value in pending.items() if key != "review_url"} | {"status": "ready"}
        assert "published or tested" in repr(ready.content)
        assert corrected_origin not in repr(ready)
        assert "corrected-project" not in repr(ready)
        assert _PRIVATE_SOURCE not in repr(ready)

        reread_submission = _payload(await client.call_tool(_SUBMIT, revision))
        assert reread_submission["eligible_target_ids"] == []
        await bindings.delete(PortableHttpAuthenticationKey(
            connector_id=UUID(submitted["connector_id"]), expected_active_revision_id=UUID(submitted["active_revision_id"]),
            target_id="tracker",
        ))
        attention = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert _payload(attention)["result"]["status"] == "needs_attention"
        assert _payload(attention)["result"]["reason"] == "binding_changed"
        assert "Never overwrite an existing binding" in repr(attention.content)
        assert corrected_origin not in repr(attention)
        private_logs = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in _SETUP_TOOLS]
        assert private_logs
        for forbidden in (pending["review_url"], pending["setup_id"], arguments["origin"], arguments["idempotency_key"], _CLIENT_ID, _PRIVATE_SOURCE):
            assert forbidden not in repr(private_logs)


async def test_packaged_setup_unreadable_switch_is_not_a_missing_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async def unavailable(_store: DatabaseSystemSettingsStore) -> Never:
        raise SettingsStorageUnavailable()

    async with _packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        monkeypatch.setattr(DatabaseSystemSettingsStore, "read", unavailable)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _SETUP_TOOLS <= tools.keys()
        assert "prepare_portable_http" not in repr(tools[_PREPARE_SETUP])
        prepared = await client.call_tool(_PREPARE_SETUP, {"request": _downstream_arguments()})
        read = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "read_setup", "setup_id": _payload(prepared)["result"]["setup_id"]}})
        assert _payload(read)["result"] == _payload(prepared)["result"]
        result = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}, raise_on_error=False)
        assert _failure(result)["error"]["code"] == "connector_setup_unavailable"


async def test_packaged_setup_hides_portable_operations_and_returns_same_denial_as_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        key_query = {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}
        missing = _failure(await client.call_tool(_SETUP_STATUS, key_query, raise_on_error=False))
        assert missing["error"]["code"] == "connector_setup_not_found"

        async with harness.connect(settings.mcp.test_bearer_token) as bundled:
            assert _SETUP_TOOLS.isdisjoint(tool.name for tool in await bundled.list_tools())
            assert _failure(await bundled.call_tool(_SETUP_STATUS, key_query, raise_on_error=False)) == missing
            denied = await bundled.call_tool(_PREPARE_SETUP, {"request": _downstream_arguments()}, raise_on_error=False)
            assert _failure(denied) == missing

        await harness.set_enabled(False)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _SETUP_TOOLS <= tools.keys()
        assert _NAMES.isdisjoint(tools)
        assert "prepare_portable_http" not in repr(tools[_PREPARE_SETUP])
        assert "ready" not in repr(tools[_SETUP_STATUS].output_schema)
        schema = tools[_PREPARE_SETUP].input_schema
        assert schema["properties"]["request"]["properties"]["operation"]["const"] == "prepare_downstream_mcp"
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        assert validator.is_valid({"request": _downstream_arguments()})
        assert not validator.is_valid({"request": _prepare_arguments(str(uuid4()), str(uuid4()))})
        assert _failure(await client.call_tool(_SETUP_STATUS, key_query, raise_on_error=False)) == missing


@pytest.mark.parametrize("foreign_token", ["scoped_local_admin", "different_local_subject"])
async def test_packaged_setup_rejects_scoped_or_different_administrator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, foreign_token: str,
) -> None:
    original = SingleTestUserOAuthProvider.verify_token

    async def verify(provider: SingleTestUserOAuthProvider, bearer: str) -> AccessToken:
        lookup = _LOCAL_OAUTH_TOKEN if bearer == foreign_token else bearer
        verified = await original(provider, lookup)
        assert verified is not None
        if bearer != foreign_token:
            return verified
        verified = verified.model_copy(update={"token": bearer})
        if bearer == "different_local_subject":
            return verified.model_copy(update={"claims": {**verified.claims, "sub": "other-local-user"}})
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=OneMcpGroup(kind="one", group_id="engineering"))

    monkeypatch.setattr(SingleTestUserOAuthProvider, "verify_token", verify)
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        key_query = {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}
        missing = _failure(await client.call_tool(_SETUP_STATUS, key_query, raise_on_error=False))
        async with harness.connect(foreign_token) as denied:
            assert _SETUP_TOOLS.isdisjoint(tool.name for tool in await denied.list_tools())
            assert _failure(await denied.call_tool(_SETUP_STATUS, key_query, raise_on_error=False)) == missing


async def test_downstream_handoff_recovers_without_portable_authoring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await harness.set_enabled(False)
        arguments = _downstream_arguments()
        prepared = await client.call_tool(_PREPARE_SETUP, {"request": arguments})
        pending = _payload(prepared)["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"] == f"http://127.0.0.1:3197/setup/mcp/{pending['setup_id']}"
        assert pending["review_url"] in repr(prepared.content)
        assert "do not poll continuously" in repr(prepared.content)
        repeat = await client.call_tool(_PREPARE_SETUP, {"request": arguments})
        assert _payload(repeat) == _payload(prepared)
        changed = await client.call_tool(_PREPARE_SETUP, {"request": {**arguments, "display_name": "Other"}}, raise_on_error=False)
        assert _failure(changed)["error"]["code"] == "connector_setup_idempotency_conflict"
        for query in (
            {"operation": "read_setup", "setup_id": pending["setup_id"]},
            {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]},
        ):
            read = await client.call_tool(_SETUP_STATUS, {"request": query})
            assert _payload(read) == {"operation": query["operation"], "result": pending}
        logs = repr(harness.logs.invocation_records())
        for private in (
            arguments["endpoint_url"], arguments["display_name"], arguments["idempotency_key"], pending["setup_id"],
            arguments["capability_description"], arguments["tool_name_prefix"], arguments["public_path"],
        ):
            assert private not in logs
            assert private not in repr(changed)


async def test_downstream_setup_rejects_auth_and_secrets_privately(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        tools = {tool.name: tool for tool in await client.list_tools()}
        validator = Draft202012Validator(tools[_PREPARE_SETUP].input_schema, format_checker=FormatChecker())
        for fields in (
            {"authentication_type": "none"}, {"authorization_mode": "shared"}, {"bearer_token": _PRIVATE_SOURCE},
            {"endpoint_url": f"https://example.test/mcp?token={_PRIVATE_SOURCE}"}, {"display_name": ""},
            {"capability_description": ""}, {"capability_description": "x" * 301},
            {"tool_name_prefix": "not valid"}, {"public_path": "https://example.test/other"},
            {"public_path": "/mcp/proxies/oauth"}, {"public_path": "/mcp/proxies/-invalid"},
        ):
            arguments = {"request": {**_downstream_arguments(), **fields}}
            assert not validator.is_valid(arguments)
            result = await client.call_tool(_PREPARE_SETUP, arguments, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _failure(result)["operation_state"] == "not_started"
            assert _PRIVATE_SOURCE not in repr(result)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


@pytest.mark.parametrize("mode", ["shared", "personal"])
async def test_downstream_status_reports_only_registration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: Literal["shared", "personal"],
) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await harness.set_enabled(False)
        tools = {tool.name: tool for tool in await client.list_tools()}
        arguments = {"request": _downstream_arguments()}
        pending = _payload(await client.call_tool(_PREPARE_SETUP, arguments))["result"]
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(session, UUID(pending["setup_id"]), "tracker", mode)
        read = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert Draft202012Validator(tools[_SETUP_STATUS].output_schema).is_valid(_payload(read))
        result = _payload(read)["result"]
        assert result["status"] == "registered"
        assert result["connector_id"] == "tracker" and result["authorization_mode"] == mode
        assert "review_url" not in result
        assert "does not confirm OAuth completion, account connection, discovery or publication" in repr(read.content)
        assert _payload(await client.call_tool(_PREPARE_SETUP, arguments))["result"] == result


async def test_deleted_downstream_setup_does_not_offer_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        arguments = _downstream_arguments()
        pending = _payload(await client.call_tool(_PREPARE_SETUP, {"request": arguments}))["result"]
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(session, UUID(pending["setup_id"]), "tracker", "shared")
            await close_deleted_setups_in_session(session, "tracker")
        read = await client.call_tool(_SETUP_STATUS, {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}})
        result = _payload(read)["result"]
        assert result["status"] == "needs_attention" and result["reason"] == "deleted"
        assert "review_url" not in result
        assert result["next_action"] in repr(read.content)


async def test_packaged_setup_uncertain_prepare_requires_status_read_before_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async def unconfirmed(_setup: HttpSetupService, _command: PrepareHttpSetup) -> SetupResult:
        return SetupFailure("write_unconfirmed")

    monkeypatch.setattr(HttpSetupService, "prepare", unconfirmed)
    async with _packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        result = await client.call_tool(_PREPARE_SETUP, {"request": _prepare_arguments(str(uuid4()), str(uuid4()))}, raise_on_error=False)
    failure = _failure(result)
    assert failure["operation_state"] == "unknown"
    assert failure["recovery"]["retry"] == "inspect_before_retry"
    assert "using the original idempotency_key first" in repr(result.content)
    assert "less than 15 minutes" in repr(result.content)
    assert "Never retry while the read outcome is unknown" in repr(result.content)
