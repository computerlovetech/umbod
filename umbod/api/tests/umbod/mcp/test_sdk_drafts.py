from asyncio import Event, TaskGroup, wait, wait_for
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.resources import files
from json import loads
from pathlib import Path
from typing import Any, Literal, Never
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
import jwt
import pytest
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryUnavailable, SavedConfiguration
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from tests.support.sdk_configuration import allow_commit, put_binding, save_settings
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider
from jsonschema import Draft202012Validator, FormatChecker
from mcp.shared.exceptions import MCPError
from mcp.types import Resource, TextContent, TextResourceContents

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.generators import fail_before_yield
from umbod.config.connector_encryption import ConnectorCiphers
from tests.support.configuration import in_memory_app_settings
from tests.support.local_mcp_oauth import local_session
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.action_reviews import ReviewActor, ReviewDecision, create_action_reviews
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.callers import LOCAL_SIMULATION_ISSUER
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition, OAuthConnectorDefinition, StaticBearerConnectorDefinition
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupService, PendingDownstreamSetup, close_deleted_setups_in_session, register_setup_in_session,
)
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition
from umbod.core.connectors.sdk.draft_validation import DraftValidationReport, DraftValidationUnavailable, SdkDraftValidation
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftReadUnavailable, DraftReceipt, DraftRevision, DraftValidationSummary, DraftWriteUnconfirmed,
)
from umbod.core.connectors.sdk.drafts.schema import DRAFT_TABLE, REVISION_TABLE, DraftRow, RevisionRow
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore, ManagedSubmissionWriteUnconfirmed
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.models import SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedSubmissionWriteResult
from umbod.core.connectors.sdk.managed.http_authentication import BearerSdkHttp, SdkHttpAuthenticationKey
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.core.connectors.sdk.managed.schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID, MANAGED_CAPABILITY_DESCRIPTION_TABLE,
)
from umbod.core.connectors.sdk.setup import create_sdk_setup, http_approvals, SdkSetupService, PrepareSetup, Ready, SetupFailure, SetupResult, utc_now
from umbod.core.diagnostics import ApplicationFailureKind
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from tests.support.sdk_revision_application import mark_configuration_ready
from umbod.core.connectors.sdk.managed.revision_application import PreparedRevisionSwitch, RevisionApplyError, RevisionApplyErrorCode
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionApplicationStore
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id
from umbod.core.persistence import (
    Database, DatabaseSession, DeleteQuery, Equals, InsertCommand, PersistenceBusyError, PersistenceRuntime, TransactionMode,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.core.tool_exposure import Exposure, ExposureMode, ProviderExposure, ProviderExposureMap
from umbod.core.system_settings.store import DatabaseSystemSettingsStore
from umbod.mcp.agent_behaviour.reservations import connector_tool_name_available
from umbod.mcp.auth.group_scope import OneMcpGroup
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.rest.main import create_app
from tests.umbod.mcp.sdk_draft_support import (
    CREATE,
    SUBMIT,
    APPLY,
    LOCAL_OAUTH_TOKEN,
    ISSUER,
    AUTHOR,
    CLIENT_ID,
    PROXY_PATH,
    ISSUE_TRACKER_FIXTURE,
    SUBMISSION_FIXTURE,
    DraftHarness,
    draft_harness,
    install_issue_tracker,
    tool_payload,
    packaged_setup_harness,
    prepare_arguments,
    setup_request,
)

pytestmark = pytest.mark.asyncio

_SAVE = "sdk_connector_save_revision"
_VALIDATE = "sdk_connector_validate_revision"
_LIST = "sdk_connector_list_drafts"
_READ = "sdk_connector_read_draft"
_INSPECT = "admin_inspect"
_ADMIN_TOOLS = {"admin_discover", _INSPECT, APPLY}
_SETUP_INSPECTIONS = {"inspect_new", "read_setup", "recover_setup"}
_NAMES = {CREATE, _SAVE, _VALIDATE, SUBMIT, _LIST, _READ}
_AUTHORING_BASE = "umbod://admin/sdk-connectors"
_AUTHORING_GUIDE = f"{_AUTHORING_BASE}/authoring"
_SDK_REFERENCES = {
    "sdk": "sdk-connector.md",
    "http": "sdk-http.md",
    "errors": "sdk-errors.md",
    "testing": "sdk-testing.md",
    "examples": "sdk-examples.md",
}
_AUTHORING_RESOURCES = {_AUTHORING_GUIDE} | {f"{_AUTHORING_BASE}/{topic}" for topic in _SDK_REFERENCES}
_PRIVATE_SOURCE = "private-source-marker"
@pytest.mark.parametrize("enabled", [False, True])
async def test_shared_and_dedicated_admin_discovery_contracts_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> None:
    async with draft_harness(monkeypatch) as dedicated, dedicated.connect("admin") as client:
        await dedicated.set_enabled(enabled)
        tools = {tool.name: tool for tool in await client.list_tools()}
        resources = {resource.uri: resource for resource in await client.list_resources()}
        templates = {template.uriTemplate: template for template in await client.list_resource_templates()}
        if enabled:
            await _assert_authoring_guide_until_disabled(dedicated, client, resources.values(), tools[CREATE].description)

    assert tools.keys() == (_ADMIN_TOOLS | _NAMES if enabled else _ADMIN_TOOLS)
    async with draft_harness(monkeypatch, surface="separate_public") as public, public.connect("admin") as client:
        await public.set_enabled(enabled)
        public_tools = {tool.name for tool in await client.list_tools()}
        public_resources = {resource.uri for resource in await client.list_resources()}
        public_templates = {template.uriTemplate for template in await client.list_resource_templates()}
        if enabled:
            assert not _AUTHORING_RESOURCES.intersection(str(uri) for uri in public_resources)
            await _assert_authoring_guide_reads_denied(client)

    async with draft_harness(monkeypatch, surface="public") as shared, shared.connect("admin") as client:
        await shared.set_enabled(enabled)
        shared_tools = {tool.name: tool for tool in await client.list_tools()}
        shared_resources = {resource.uri: resource for resource in await client.list_resources()}
        shared_templates = {template.uriTemplate: template for template in await client.list_resource_templates()}
        if enabled:
            await _assert_authoring_guide_until_disabled(shared, client, shared_resources.values(), shared_tools[CREATE].description)

    assert tools == {name: tool for name, tool in shared_tools.items() if name not in public_tools}
    assert resources == {uri: resource for uri, resource in shared_resources.items() if uri not in public_resources}
    assert templates == {uri: template for uri, template in shared_templates.items() if uri not in public_templates}

    async with packaged_setup_harness(monkeypatch, tmp_path, enabled=enabled) as (_, client, _):
        local_tools = {tool.name: tool for tool in await client.list_tools() if tool.name in tools}
        assert local_tools == tools


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_setup_state_is_shared_across_administrators(
    monkeypatch: pytest.MonkeyPatch, surface: Literal["administrator", "public"],
) -> None:
    async with draft_harness(monkeypatch, surface=surface) as harness:
        async with harness.connect("admin") as creator:
            prepared = tool_payload(await creator.call_tool(APPLY, setup_request(_downstream_arguments())))
        query = {"request": {"operation": "read_setup", "setup_id": prepared["result"]["result"]["setup_id"]}}
        async with harness.connect("other_subject") as administrator:
            read = tool_payload(await administrator.call_tool(_INSPECT, query))
            assert read["result"]["result"] == prepared["result"]["result"]
        async with harness.connect("member") as member:
            assert _ADMIN_TOOLS.isdisjoint(tool.name for tool in await member.list_tools())
            assert (await member.call_tool(_INSPECT, query, raise_on_error=False)).is_error


def _failure(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error and result.structured_content is None
    assert result.meta is not None
    return result.meta["computerlove.tech/umbod"]["guidance"]


def _authoring_calls(source: str, draft_id: str, revision_id: str) -> dict[str, dict[str, str]]:
    revision = {"draft_id": draft_id, "revision_id": revision_id}
    return {
        _LIST: {},
        _READ: {"draft_id": draft_id},
        CREATE: {"source": source},
        _SAVE: {"draft_id": draft_id, "expected_revision_id": revision_id, "source": source},
        _VALIDATE: revision,
        SUBMIT: revision,
    }


@pytest.mark.parametrize("surface", ["administrator", "public"])
@pytest.mark.parametrize("mode, executor", [("deferred", "execute_tool"), ("code_mode", "execute_code")])
async def test_deployment_mode_routes_admin_tools_and_drafts(
    mode: ExposureMode, executor: str, surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with draft_harness(monkeypatch, surface=surface, mode=mode) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        tools = {tool.name for tool in await client.list_tools()}
        assert not tools.intersection(_NAMES | _ADMIN_TOOLS)
        assert tools == {"search_tools", executor}
        for name in (CREATE, APPLY):
            assert (await _gateway_matches(client, name))[name]["executors"] == [executor]


_ADMIN_GATEWAY: ProviderExposureMap = {
    "internal:administrator": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")}),
    "internal:sdk-authoring": ProviderExposure(groups={"umbod-admins": Exposure(mode="code_mode")}),
}


async def _gateway_matches(client: Client, query: str) -> dict[str, dict[str, Any]]:
    result = await client.call_tool("search_tools", {"query": query, "limit": 50})
    return {match["tool_name"]: match for match in tool_payload(result)["matches"]}


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_administrator_gateway_adapts_schemas_and_rechecks_draft_availability(
    monkeypatch: pytest.MonkeyPatch, surface: Literal["administrator", "public"],
) -> None:
    async with draft_harness(monkeypatch, surface=surface, mode=_ADMIN_GATEWAY) as harness, harness.connect("admin") as client:
        await harness.set_enabled(False)
        direct = {tool.name for tool in await client.list_tools()}
        assert not direct.intersection(_ADMIN_TOOLS | _NAMES)
        assert {"search_tools", "execute_tool"} <= direct
        assert "execute_code" not in direct
        disabled = await _gateway_matches(client, APPLY)
        assert not _NAMES.intersection(await _gateway_matches(client, "sdk_connector"))
        apply = disabled[APPLY]
        assert apply["connector_id"] == "internal:administrator"
        assert apply["executors"] == ["execute_tool"]
        assert "delete_group" not in repr(apply)
        assert "delete_connector" not in repr(apply)
        assert "delete_namespace" not in repr(apply)
        assert "delete_sdk_target_binding" not in repr(apply)
        assert "apply_sdk_revision" not in repr(apply)
        blocked = await client.call_tool("execute_tool", {
            "tool_name": APPLY, "arguments": {"request": {
                "operation": "delete_connector", "connector": {"connector_kind": "downstream_mcp", "connector_id": "reports"},
            }},
        }, raise_on_error=False)
        assert blocked.is_error
        indirect = await client.call_tool("execute_tool", {
            "tool_name": APPLY, "arguments": {"request": {
                "operation": "update_connector_configuration",
                "connector": {"connector_kind": "sdk", "connector_id": f"sdk:{uuid4()}"},
                "delete_sdk_target_binding": {
                    "expected_active_revision_id": str(uuid4()), "expected_binding_version": str(uuid4()),
                    "target": {"kind": "http", "target_id": "api"},
                },
            }},
        }, raise_on_error=False)
        assert indirect.is_error
        denied = await client.call_tool("execute_tool", {
            "tool_name": APPLY, "arguments": {"request": {
                "operation": "delete_group", "group_id": "ops", "expected_revision": 1,
            }},
        }, raise_on_error=False)
        assert denied.is_error
        assert "set_connector_publication" in _request_operations(apply["input_schema"])
        assert {"refresh_connector_discovery", "check_connector_setup"} <= set(_request_operations(apply["input_schema"]))
        inspection = (await _gateway_matches(client, _INSPECT))[_INSPECT]
        assert {"check_connector_connectivity", "read_connector_authentication_status", "read_interaction"} <= set(
            _request_operations(inspection["input_schema"])
        )
        assert "update_group" in _request_operations(apply["input_schema"])
        assert _configuration_kinds(apply["input_schema"]) == ["downstream_mcp", "downstream_mcp"]

        await harness.set_enabled(True)
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        enabled = await _gateway_matches(client, APPLY)
        assert "apply_sdk_revision" in _request_operations(enabled[APPLY]["input_schema"])
        assert "set_connector_publication" in _request_operations(enabled[APPLY]["input_schema"])
        assert _configuration_kinds(enabled[APPLY]["input_schema"]) == ["downstream_mcp", "downstream_mcp", "sdk"]
        drafts = await _gateway_matches(client, "sdk_connector")
        assert _NAMES <= drafts.keys()
        assert "connector_setup_action" not in drafts
        for name in _NAMES:
            assert drafts[name]["connector_id"] == "internal:sdk-authoring"
            assert drafts[name]["executors"] == ["execute_code"]
        result = await client.call_tool("execute_tool", {
            "tool_name": "admin_discover", "arguments": {"request": {"operation": "list_groups"}},
        })
        assert not result.is_error
        wrong_route = await client.call_tool("execute_tool", {"tool_name": _LIST, "arguments": {}}, raise_on_error=False)
        assert wrong_route.is_error
        code = {"code": f"{_LIST}()"}
        assert tool_payload(await client.call_tool("execute_code", code))["outcome"] == "success"
        records = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") == _LIST]
        assert len(records) == 1
        for private in (ISSUER, AUTHOR, CLIENT_ID, client.transport.get_session_id()):
            assert private not in repr(records)
        await harness.set_enabled(False)
        assert not _NAMES.intersection(await _gateway_matches(client, "sdk_connector"))
        assert (await client.call_tool("execute_code", code, raise_on_error=False)).is_error


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_administrator_gateway_denies_unprivileged_and_scoped_callers(
    monkeypatch: pytest.MonkeyPatch, surface: Literal["administrator", "public"],
) -> None:
    async with draft_harness(monkeypatch, surface=surface, mode=_ADMIN_GATEWAY) as harness:
        await harness.set_enabled(True)
        async with harness.connect("member") as member:
            assert {"search_tools", "execute_tool", "execute_code"}.isdisjoint(tool.name for tool in await member.list_tools())
            denied = await member.call_tool("execute_tool", {
                "tool_name": "admin_discover", "arguments": {"request": {"operation": "list_groups"}},
            }, raise_on_error=False)
            assert denied.is_error
        async with harness.connect("scoped_admin") as scoped:
            assert {"search_tools", "execute_tool", "execute_code"}.isdisjoint(tool.name for tool in await scoped.list_tools())
            code = await scoped.call_tool("execute_code", {"code": f"{_LIST}()"}, raise_on_error=False)
            assert code.is_error


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_administrator_gateway_keeps_setup_proposals_and_caller_private(
    monkeypatch: pytest.MonkeyPatch, surface: Literal["administrator", "public"],
) -> None:
    async with draft_harness(monkeypatch, surface=surface, mode=_ADMIN_GATEWAY) as harness, harness.connect("admin") as admin:
        proposal = _downstream_arguments()
        request = {"tool_name": APPLY, "arguments": setup_request(proposal)}
        prepared = tool_payload(await admin.call_tool("execute_tool", request))
        setup_id = prepared["result"]["result"]["setup_id"]
        invalid = setup_request({**proposal, "unexpected": _PRIVATE_SOURCE})
        denied = await admin.call_tool("execute_tool", {"tool_name": APPLY, "arguments": invalid}, raise_on_error=False)
        assert denied.is_error
        configure = setup_request(prepare_arguments(sdk_permission_id(uuid4()), str(uuid4())))
        rejected = await admin.call_tool("execute_tool", {"tool_name": APPLY, "arguments": configure}, raise_on_error=False)
        assert rejected.is_error
        records = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") == APPLY]
        assert len(records) == 3
        for private in (
            ISSUER, AUTHOR, CLIENT_ID, admin.transport.get_session_id(), setup_id, _PRIVATE_SOURCE,
            proposal["idempotency_key"], *proposal["configuration"].values(),
        ):
            assert private not in repr(records)


async def test_draft_gateway_execution_preserves_private_observation_and_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policies = {"internal:sdk-authoring": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")})}
    async with draft_harness(monkeypatch, surface="public", mode=policies) as harness, harness.connect("admin") as admin:
        await harness.set_enabled(True)
        direct = {tool.name for tool in await admin.list_tools()}
        assert _ADMIN_TOOLS <= direct
        assert _NAMES.isdisjoint(direct)
        assert _ADMIN_TOOLS.isdisjoint(await _gateway_matches(admin, "admin"))
        request = {"tool_name": CREATE, "arguments": {"source": _PRIVATE_SOURCE}}
        assert (await admin.call_tool(CREATE, request["arguments"], raise_on_error=False)).is_error
        created = tool_payload(await admin.call_tool("execute_tool", request))
        state = await harness.authoring_state()
        assert len(state[0]) == 1
        async with harness.connect("member") as member:
            assert (await member.call_tool("execute_tool", request, raise_on_error=False)).is_error
        await harness.set_enabled(False)
        assert (await admin.call_tool("execute_tool", request, raise_on_error=False)).is_error
        assert await harness.authoring_state() == state
        records = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") == CREATE]
        assert len(records) == 1
        for private in (ISSUER, AUTHOR, CLIENT_ID, _PRIVATE_SOURCE, created["draft_id"]):
            assert private not in repr(records)


async def test_public_mcp_does_not_expose_admin_tools_when_hosted_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    async with (
        draft_harness(monkeypatch, surface="separate_public", mode=_ADMIN_GATEWAY) as harness,
        harness.connect("admin") as client,
    ):
        await harness.set_enabled(True)
        tools = {tool.name for tool in await client.list_tools()}
        assert not (_NAMES | _ADMIN_TOOLS | {"search_tools", "execute_tool", "execute_code"}) & tools
        assert (await client.call_tool(CREATE, {"source": "1"}, raise_on_error=False)).is_error
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
@pytest.mark.parametrize("simulated_admin", [False, True])
async def test_local_simulation_http_profile_and_mcp_draft_author_agree(
    monkeypatch: pytest.MonkeyPatch, simulated_admin: bool, surface: Literal["administrator", "public"],
) -> None:
    token = jwt.encode({
        "sub": "compose-author", "email": "raw@example.com", "groups": ["umbod-admins", "engineering"],
    }, "", algorithm="none")
    monkeypatch.setenv("UMBOD_PROFILE", "local")
    monkeypatch.delenv("UMBOD_AUTH", raising=False)
    monkeypatch.setenv("UMBOD_MCP_TEST_BEARER_TOKEN", token)
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN", str(simulated_admin))
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_NAME", "Configured Name")
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_EMAIL", "configured@example.com")
    settings = in_memory_app_settings()
    settings.rest.metrics_enabled = False
    settings.mcp.metrics_enabled = False
    app = create_app(settings)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as rest:
        profile = await rest.get("/api/me/profile", headers={"Authorization": f"Bearer {token}"})
    assert profile.status_code == 200
    assert profile.json()["user"] == {
        "id": "compose-author", "email": "configured@example.com", "name": "Configured Name", "picture": None,
    }
    assert profile.json()["capabilities"]["administration"] is simulated_admin

    if surface == "public":
        settings.mcp_administrator.hosting = "shared"
    origin = settings.endpoints.mcp_base_url if surface == "public" else settings.mcp_administrator.base_url
    async with (
        draft_harness(monkeypatch, surface=surface, configured_settings=settings) as administrator,
        administrator.connect(await local_session(administrator.app, origin)) as client,
    ):
        async with administrator.connect(token) as raw:
            tools = {tool.name for tool in await raw.list_tools()}
            assert ("admin_discover" in tools) is simulated_admin
            await _assert_authoring_denied(raw, {CREATE: {"source": "local source"}})
        assert (CREATE in {tool.name for tool in await client.list_tools()}) is simulated_admin
        result = await client.call_tool(CREATE, {"source": "local source"}, raise_on_error=False)
        if simulated_admin:
            head = tool_payload(await client.call_tool(_READ, {"draft_id": tool_payload(result)["draft_id"]}))
            assert head["head_authored_by"] == {"issuer": LOCAL_SIMULATION_ISSUER, "subject": profile.json()["user"]["id"]}
        else:
            assert result.is_error
            assert await administrator.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_disabled_setting_hides_and_denies_all_authoring_tools(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with draft_harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as client:
        await harness.set_enabled(False)
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        for name, arguments in _authoring_calls("1", str(uuid4()), str(uuid4())).items():
            assert (await client.call_tool(name, arguments, raise_on_error=False)).is_error, name
        assert not any(event.kind is ApplicationFailureKind.SDK_DRAFT_SETTINGS for event in harness.failures.events)
        assert await harness.authoring_state() == ([], [], [])


async def _assert_authoring_guide_until_disabled(
    harness: DraftHarness, client: Client, resources: Iterable[Resource], create_description: str | None,
) -> None:
    guide = next(resource for resource in resources if str(resource.uri) == _AUTHORING_GUIDE)
    assert guide.mime_type == "text/markdown"
    assert str(guide.uri) in (create_description or "")
    content, = await client.read_resource(str(guide.uri))
    assert isinstance(content, TextResourceContents)
    assert content.mime_type == "text/markdown"
    assert "umbod_sdk.connectors" in content.text
    assert all(f"`{name}`" in content.text for name in _NAMES)
    directory = files("umbod_sdk").joinpath("skills", "draft-agent-connector", "references")
    for topic, filename in _SDK_REFERENCES.items():
        uri = f"{_AUTHORING_BASE}/{topic}"
        assert uri in content.text
        resource = next(entry for entry in resources if str(entry.uri) == uri)
        assert resource.mime_type == "text/markdown" and resource.description
        page, = await client.read_resource(uri)
        assert isinstance(page, TextResourceContents) and page.mime_type == "text/markdown"
        assert ".md)" not in page.text
        markdown = page.text
        for key, target in _SDK_REFERENCES.items():
            markdown = markdown.replace(f"]({_AUTHORING_BASE}/{key})", f"]({target})")
        assert markdown == directory.joinpath(filename).read_text(encoding="utf-8")

    await harness.set_enabled(False)
    await _assert_authoring_guide_unavailable(client)


async def _assert_authoring_guide_unavailable(client: Client) -> None:
    assert not _AUTHORING_RESOURCES.intersection(str(resource.uri) for resource in await client.list_resources())
    await _assert_authoring_guide_reads_denied(client)


async def _assert_authoring_guide_reads_denied(client: Client) -> None:
    for uri in _AUTHORING_RESOURCES:
        with pytest.raises(MCPError, match="not found"):
            await client.read_resource(uri)


async def test_same_administrator_session_observes_sdk_drafts_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(False)
        session_id = client.transport.get_session_id()
        assert session_id is not None
        baseline = {tool.name for tool in await client.list_tools()}
        assert not _NAMES.intersection(baseline)
        assert "admin_discover" in baseline

        await harness.set_enabled(True)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert tools.keys() == baseline | _NAMES
        required_fields = {
            CREATE: {"source"}, _SAVE: {"source", "draft_id", "expected_revision_id"},
            _VALIDATE: {"draft_id", "revision_id"}, SUBMIT: {"draft_id", "revision_id"},
        }
        for name, fields in required_fields.items():
            schema = tools[name].input_schema
            assert set(schema["required"]) == fields
            optional = {"files"} if name in {CREATE, _SAVE} else set()
            assert schema["properties"].keys() == fields | optional
            if optional:
                file_map = schema["properties"]["files"]
                assert file_map["type"] == "object"
                assert file_map["maxProperties"] == 15
                assert file_map["additionalProperties"]["type"] == "string"
            assert not schema["additionalProperties"]
            for field in fields - {"source"}:
                assert schema["properties"][field]["format"] == "uuid"
        assert tools[CREATE].input_schema["properties"]["source"]["maxLength"] == 65536
        assert "UTF-8" in (tools[CREATE].description or "")
        assert "expected_revision_id" in (tools[_SAVE].description or "")
        source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
        receipt = tool_payload(await client.call_tool(CREATE, {"source": source}))
        state = await harness.authoring_state()

        await harness.set_enabled(False)
        assert {tool.name for tool in await client.list_tools()} == baseline
        for name, arguments in _authoring_calls(source, receipt["draft_id"], receipt["revision_id"]).items():
            guidance = _failure(await client.call_tool(name, arguments, raise_on_error=False))
            assert guidance["error"]["code"] == "sdk_drafts_disabled", name
        assert await harness.authoring_state() == state
        assert client.transport.get_session_id() == session_id


async def test_administrator_mcp_rejects_unauthenticated_authoring_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, httpx2.AsyncClient(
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
async def test_administrator_mcp_denies_authoring_without_instance_wide_verified_admin_access(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as owner:
        await harness.set_enabled(True)
        receipt = tool_payload(await owner.call_tool(CREATE, {"source": source}))
        state = await harness.authoring_state()
        for token in ("member", "former_admin", "missing_issuer", "scoped_admin"):
            with subtests.test(token=token):
                async with harness.connect(token) as client:
                    if token in ("member", "missing_issuer"):
                        await _assert_authoring_guide_unavailable(client)
                    await _assert_authoring_denied(client, _authoring_calls(source, receipt["draft_id"], receipt["revision_id"]))
                assert await harness.authoring_state() == state


async def _assert_authoring_denied(client: Client, calls: dict[str, dict[str, str]]) -> None:
    assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
    unknown_name = "unknown_authoring_tool"
    unknown = await client.call_tool(unknown_name, {}, raise_on_error=False)
    assert unknown.is_error and unknown.structured_content is None
    assert isinstance(unknown.content[0], TextContent)
    for name, arguments in calls.items():
        denied = await client.call_tool(name, arguments, raise_on_error=False)
        assert denied.is_error and denied.structured_content is None
        assert isinstance(denied.content[0], TextContent)
        assert denied.content[0].text == unknown.content[0].text.replace(unknown_name, name)


async def test_shared_mcp_hides_draft_authoring_from_authenticated_agent_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch, surface="public") as harness:
        await harness.set_enabled(True)
        membership = await register_group_instance(harness.database, "umbod-admins")
        credentials = create_agent_credential_service(harness.database, AdministratorAccess("umbod-admins"), registry=DEFAULT_TARGET_REGISTRY)
        principal = AdministratorPrincipal(memberships=("umbod-admins",))
        issued = await credentials.create(
            principal,
            CreateAgent(
                display_name="Automation",
                memberships=(membership,),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            ),
        )
        async with harness.connect(issued.token.get_secret_value()) as client:
            assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
            assert all(str(resource.uri) != _AUTHORING_GUIDE for resource in await client.list_resources())
            assert (await client.call_tool(CREATE, {"source": "1"}, raise_on_error=False)).is_error
        assert await harness.authoring_state() == ([], [], [])


@pytest.mark.parametrize("surface", ["administrator", "public"])
async def test_exact_revision_validation_is_offline_and_does_not_expose_source_or_actor(
    surface: Literal["administrator", "public"], monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch, surface=surface) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        private = f"# {_PRIVATE_SOURCE}\r\nimport requests\r\n"
        original = tool_payload(await client.call_tool(CREATE, {"source": private}))
        assert original["source_sha256"] == sha256(private.encode()).hexdigest()
        command = {"source": source, "draft_id": original["draft_id"], "expected_revision_id": original["revision_id"]}
        corrected = tool_payload(await client.call_tool(_SAVE, command))
        state = await harness.authoring_state()
        stale = await client.call_tool(_SAVE, command, raise_on_error=False)
        guidance = _failure(stale)
        assert guidance["error"]["code"] == "draft_head_changed"
        assert guidance["error"]["message"] == (
            "The expected revision is no longer current. Read the latest head with sdk_connector_read_draft "
            "and reconcile your changes before saving; do not blindly retry."
        )
        assert guidance["operation_state"] == "not_started"
        assert guidance["recovery"]["retry"] == "after_correction"
        assert await harness.authoring_state() == state

        original_result = await client.call_tool(_VALIDATE, {"draft_id": original["draft_id"], "revision_id": original["revision_id"]})
        invalid = tool_payload(original_result)
        assert invalid["revision_id"] == original["revision_id"]
        assert invalid["status"] == "invalid"
        assert invalid["diagnostics"][0]["code"] == "import_unavailable"
        assert invalid["diagnostics"][0]["line"] == 2
        assert "HttpContext" in repr(original_result.content)
        assert _PRIVATE_SOURCE not in repr(original_result)

        validated = tool_payload(await client.call_tool(_VALIDATE, {"draft_id": corrected["draft_id"], "revision_id": corrected["revision_id"]}))
        assert validated["revision_id"] == corrected["revision_id"]
        assert validated["status"] == "valid"
        assert validated["checks"] == {"load": "passed", "manifest": "passed", "handler_imports": "passed", "handler_execution": "not_checked"}
        assert all("issue_tracker" not in tool.name for tool in await client.list_tools())

        private_records = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in _NAMES]
        assert len(private_records) == 5
        for forbidden in (ISSUER, AUTHOR, CLIENT_ID, client.transport.get_session_id(), _PRIVATE_SOURCE, original["draft_id"], original["revision_id"], corrected["revision_id"]):
            assert forbidden not in repr(private_records)


@pytest.mark.parametrize("token", ["admin", "other_subject"])
async def test_administrator_cannot_discover_or_author_pre_change_private_drafts(
    token: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect(token) as admin:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await admin.list_tools()}
        draft_id, revision_id = str(uuid4()), str(uuid4())
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(DRAFT_TABLE, InsertCommand(row=DraftRow(
                draft_id=draft_id, issuer=ISSUER, subject=AUTHOR, head_revision_id=revision_id,
            )))
            await session.insert(REVISION_TABLE, InsertCommand(row=RevisionRow(
                draft_id=draft_id, revision_id=revision_id, source=source, source_sha256=sha256(source.encode()).hexdigest(),
            )))
        state = await harness.authoring_state()
        legacy_calls = _authoring_calls(source, draft_id, revision_id)
        missing_calls = _authoring_calls(source, str(uuid4()), revision_id)
        assert tool_payload(await admin.call_tool(_LIST, {})) == {"drafts": [], "next_after_draft_id": None}
        for name in (_READ, _SAVE, _VALIDATE, SUBMIT):
            inaccessible = _failure(await admin.call_tool(name, legacy_calls[name], raise_on_error=False))
            missing = _failure(await admin.call_tool(name, missing_calls[name], raise_on_error=False))
            assert inaccessible == missing
            assert inaccessible["error"]["code"] == "draft_revision_not_found", name
        assert await harness.authoring_state() == state


async def test_second_administrator_discovers_revises_and_submits_shared_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    replacement = f"{source}\n# {_PRIVATE_SOURCE}\n\n"
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as creator, harness.connect("other_subject") as editor:
        await harness.set_enabled(True)
        receipt = tool_payload(await creator.call_tool(CREATE, {"source": source}))
        page = tool_payload(await editor.call_tool(_LIST, {"limit": 1}))
        assert page["next_after_draft_id"] is None
        [listed] = page["drafts"]
        assert listed == {
            "draft_id": receipt["draft_id"], "visibility": "shared", "head_revision_id": receipt["revision_id"],
            "source_sha256": receipt["source_sha256"], "created_by": {"issuer": ISSUER, "subject": AUTHOR},
            "head_authored_by": {"issuer": ISSUER, "subject": AUTHOR}, "validation": None,
        }
        draft = {"draft_id": listed["draft_id"]}
        assert tool_payload(await editor.call_tool(_READ, draft)) == {**listed, "source": source}

        revised = tool_payload(await editor.call_tool(_SAVE, {
            **draft, "expected_revision_id": listed["head_revision_id"], "source": replacement,
        }))
        revision = {**draft, "revision_id": revised["revision_id"]}
        validated = tool_payload(await editor.call_tool(_VALIDATE, revision))
        assert validated["status"] == "valid"
        assert tool_payload(await creator.call_tool(_READ, draft)) == {
            **listed, "head_revision_id": revised["revision_id"], "source_sha256": sha256(replacement.encode()).hexdigest(),
            "head_authored_by": {"issuer": ISSUER, "subject": "other-subject"}, "source": replacement,
            "validation": {"status": validated["status"], "profile_id": validated["profile_id"]},
        }
        submitted = tool_payload(await editor.call_tool(SUBMIT, revision))
        assert submitted["status"] == "inactive"
        assert tool_payload(await creator.call_tool(SUBMIT, revision)) == submitted
        discovery_logs = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in {_LIST, _READ}]
        assert len(discovery_logs) == 3
        for value in (ISSUER, AUTHOR, "other-subject", _PRIVATE_SOURCE, receipt["draft_id"], receipt["revision_id"]):
            assert value not in repr(discovery_logs)


async def test_draft_list_continues_after_the_returned_draft_id(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        draft_ids = sorted([
            tool_payload(await client.call_tool(CREATE, {"source": source}))["draft_id"]
            for source in ("first", "second")
        ])
        first = tool_payload(await client.call_tool(_LIST, {"limit": 1}))
        assert [row["draft_id"] for row in first["drafts"]] == draft_ids[:1]
        assert first["next_after_draft_id"] == draft_ids[0]
        last = tool_payload(await client.call_tool(_LIST, {"limit": 1, "after_draft_id": first["next_after_draft_id"]}))
        assert [row["draft_id"] for row in last["drafts"]] == draft_ids[1:]
        assert last["next_after_draft_id"] is None


async def test_draft_list_rejects_invalid_page_arguments(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        for arguments in ({"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": "25"}, {"after_draft_id": "not-a-uuid"}):
            with subtests.test(arguments=arguments):
                result = await client.call_tool(_LIST, arguments, raise_on_error=False)
                assert _failure(result)["error"]["code"] == "invalid_arguments"
                assert await harness.authoring_state() == ([], [], [])


async def test_google_verified_subject_can_author_without_an_issuer_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GoogleProvider(
        client_id=CLIENT_ID, client_secret="unused", base_url="http://localhost",
        jwt_signing_key="sdk-drafts-test-signing-key",
    )
    verify = AsyncMock(return_value=AccessToken(
        token="admin", client_id=CLIENT_ID, scopes=provider.required_scopes,
        claims={"sub": AUTHOR, "groups": ["umbod-admins"]},
    ))
    monkeypatch.setattr(provider, "verify_token", verify)
    async with draft_harness(monkeypatch, authentication=provider) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await client.list_tools()}
        receipt = tool_payload(await client.call_tool(CREATE, {"source": "1"}))
        assert receipt["draft_id"]
        assert verify.await_count > 0


async def test_create_rejects_bad_arguments_without_echoing_values(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        for case, arguments, expected_code in (
            ("blank", {"source": "   "}, "invalid_draft_source"),
            ("oversized", {"source": "🙂" * 16385}, "invalid_draft_source"),
            ("unknown-field", {"source": "0", _PRIVATE_SOURCE: _PRIVATE_SOURCE}, "invalid_arguments"),
        ):
            with subtests.test(case=case):
                result = await client.call_tool(CREATE, arguments, raise_on_error=False)
                assert _failure(result)["error"]["code"] == expected_code
                assert _PRIVATE_SOURCE not in repr(result)
                assert await harness.authoring_state() == ([], [], [])


async def test_administrator_and_draft_tools_are_not_exposed_on_a_connector_scoped_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch, surface="proxy") as harness, harness.connect("admin") as public:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await public.list_tools()}
        assert any(str(resource.uri) == _AUTHORING_GUIDE for resource in await public.list_resources())
        async with harness.connect("admin", PROXY_PATH) as client:
            assert (_NAMES | _ADMIN_TOOLS).isdisjoint(tool.name for tool in await client.list_tools())
            for name, request in (
                ("admin_discover", {"operation": "list_groups"}),
                (_INSPECT, {"operation": "read_internal_tool_exposure", "provider": "filesystem"}),
                (APPLY, {"operation": "create_group", "group_id": "proxy-group"}),
            ):
                assert (await client.call_tool(name, {"request": request}, raise_on_error=False)).is_error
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
        yield fail_before_yield(error(_PRIVATE_SOURCE))

    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        with monkeypatch.context() as patch:
            patch.setattr(harness.database, "session", unavailable)
            result = await client.call_tool(CREATE, {"source": _PRIVATE_SOURCE}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == code
        assert guidance["operation_state"] == state
        assert _PRIVATE_SOURCE not in repr(result)
        if state == "not_started":
            assert "No write was attempted" in repr(result.content)
        assert await harness.authoring_state() == ([], [], [])


async def test_validation_storage_preflight_failure_reports_no_write_attempted(monkeypatch: pytest.MonkeyPatch) -> None:
    async def cannot_record(
        _store: DatabaseDraftStore, _author: AdministratorDraftAuthor, _receipt: DraftReceipt, _validation: DraftValidationSummary,
    ) -> None:
        raise DraftReadUnavailable(_PRIVATE_SOURCE)

    monkeypatch.setattr(DatabaseDraftStore, "record_validation", cannot_record)
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = tool_payload(await client.call_tool(CREATE, {"source": "1"}))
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
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        result = await client.call_tool(CREATE, {"source": _PRIVATE_SOURCE}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["operation_state"] == "unknown"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert "Do not retry blindly" in repr(result.content)
        assert _PRIVATE_SOURCE not in repr(result)


async def test_validator_startup_failure_reports_that_validation_did_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def validation_unavailable(*, max_processes: int, deadline_seconds: float) -> AsyncIterator[Never]:
        yield fail_before_yield(OSError(_PRIVATE_SOURCE))

    monkeypatch.setattr("umbod.mcp.administrator.composition.open_sdk_draft_validator", validation_unavailable)
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = tool_payload(await client.call_tool(CREATE, {"source": "1"}))
        result = await client.call_tool(_VALIDATE, {"draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"]}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "draft_validation_unavailable"
        assert guidance["operation_state"] == "not_started"
        assert _PRIVATE_SOURCE not in repr(result)
        [event] = [
            event for event in harness.failures.events
            if event.kind is ApplicationFailureKind.SDK_DRAFT_VALIDATION_STARTUP
        ]
        assert dict(event.attributes)["exception.type"] == "OSError"
        assert _PRIVATE_SOURCE not in event.model_dump_json()


async def test_validator_outage_is_a_tool_error_not_a_source_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    async def validate_unavailable(_validator: SdkDraftValidation, _revision: DraftRevision) -> DraftValidationReport:
        raise DraftValidationUnavailable(_PRIVATE_SOURCE)

    monkeypatch.setattr(SdkDraftValidation, "validate_saved_revision", validate_unavailable)
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        receipt = tool_payload(await client.call_tool(CREATE, {"source": _PRIVATE_SOURCE}))
        result = await client.call_tool(_VALIDATE, {"draft_id": receipt["draft_id"], "revision_id": receipt["revision_id"]}, raise_on_error=False)
        assert _failure(result)["error"]["code"] == "draft_validation_unavailable"
        assert _PRIVATE_SOURCE not in repr(result)


async def test_delete_sdk_connector_preserves_draft_and_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts: list[str] = []

    async def elicit(message: str, *args: object) -> dict[str, bool]:
        prompts.append(message)
        return {"value": True}

    async with draft_harness(monkeypatch) as harness, Client(
        harness.connect("admin").transport, elicitation_handler=elicit, timeout=10,
    ) as admin:
        await harness.set_enabled(True)
        saved = tool_payload(await admin.call_tool(CREATE, {"source": SUBMISSION_FIXTURE.read_text(encoding="utf-8")}))
        revision = {"draft_id": saved["draft_id"], "revision_id": saved["revision_id"]}
        await admin.call_tool(_VALIDATE, revision)
        submitted = tool_payload(await admin.call_tool(SUBMIT, revision))
        connector = {"connector_kind": "sdk", "connector_id": submitted["connector_id"]}
        drafts, revisions, managed = await harness.authoring_state()
        assert len(managed) == 1
        response = await admin.call_tool(APPLY, {"request": {"operation": "delete_connector", "connector": connector}})
        assert response.structured_content == {"result": {
            "operation": "delete_connector", "result": {"connector": connector, "deleted": True},
        }}
        assert len(prompts) == 1 and submitted["connector_id"] in prompts[0] and "HTTP bindings" in prompts[0]
        assert await harness.authoring_state() == (drafts, revisions, [])


async def test_administrator_submits_exact_revision_without_publishing(monkeypatch: pytest.MonkeyPatch) -> None:
    source = f"{SUBMISSION_FIXTURE.read_text(encoding='utf-8')}\n# {_PRIVATE_SOURCE}"
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as admin:
        session_id = admin.transport.get_session_id()
        assert not connector_tool_name_available("sdk_connector", "submit_revision", additional_reserved_names=frozenset())
        assert not connector_tool_name_available("another_connector", SUBMIT, additional_reserved_names=frozenset())
        await harness.set_enabled(True)

        saved = tool_payload(await admin.call_tool(CREATE, {"source": source}))
        revision = {"draft_id": saved["draft_id"], "revision_id": saved["revision_id"]}
        assert tool_payload(await admin.call_tool(_VALIDATE, revision))["status"] == "valid"
        assert await harness.managed_records() == []
        head = tool_payload(await admin.call_tool(_SAVE, {
            "draft_id": saved["draft_id"], "expected_revision_id": saved["revision_id"],
            "source": source.replace("Workspace", "Changed workspace"),
        }))
        bad_input = await admin.call_tool(SUBMIT, {**revision, "report": _PRIVATE_SOURCE}, raise_on_error=False)
        assert _failure(bad_input)["error"]["code"] == "invalid_arguments"
        assert _PRIVATE_SOURCE not in repr(bad_input)

        submitted = tool_payload(await admin.call_tool(SUBMIT, revision))
        assert submitted == {"connector_id": submitted["connector_id"], "revision_id": saved["revision_id"], "status": "inactive"}
        connector_id = managed_id_from_permission_id(submitted["connector_id"])
        assert connector_id.version == 4
        assert str(connector_id) not in revision.values()
        assert tool_payload(await admin.call_tool(SUBMIT, revision)) == submitted
        records = await harness.managed_records()
        assert len(records) == 1
        row = records[0]
        assert row.connector_id == str(connector_id)
        assert row.display_name == "Configuration probe"
        assert row.revision_id == saved["revision_id"]
        assert row.source_sha256 == saved["source_sha256"]
        assert loads(row.configuration_schema_json)["properties"]["workspace"]["title"] == "Workspace"
        assert not {"source", "subject", "issuer", "manifest"}.intersection(row.model_dump())
        conflict = await admin.call_tool(SUBMIT, {**revision, "revision_id": head["revision_id"]}, raise_on_error=False)
        guidance = _failure(conflict)
        assert guidance["error"]["code"] == "sdk_submission_conflict"
        assert guidance["error"]["message"] == (
            "This draft already has a different submitted revision. Only the original submitted revision can be resubmitted."
        )
        assert guidance["operation_state"] == "not_started"
        assert guidance["recovery"]["retry"] == "after_correction"
        publishing = await create_connector_publishing_store(harness.database)
        assert not await publishing.is_published(submitted["connector_id"])

        private_logs = [
            record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") == SUBMIT
        ]
        assert private_logs
        for forbidden in (*revision.values(), ISSUER, AUTHOR, CLIENT_ID, session_id, _PRIVATE_SOURCE):
            assert forbidden not in repr(private_logs)


async def test_submitting_a_sdk_http_revision_keeps_it_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",',
        'configuration={"type": "object", "additionalProperties": False,',
    )
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as admin:
        await harness.set_enabled(True)
        saved = tool_payload(await admin.call_tool(CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submitted = tool_payload(await admin.call_tool(SUBMIT, revision))

        assert submitted["revision_id"] == saved["revision_id"]
        assert submitted["status"] == "inactive"
        assert tool_payload(await admin.call_tool(SUBMIT, revision)) == submitted
        published = await create_connector_publishing_store(harness.database)
        assert not await published.is_published(submitted["connector_id"])


@dataclass(frozen=True)
class _SdkSubmission:
    draft_id: str
    revision_id: str
    connector_id: str
    source: str

    @property
    def connector(self) -> dict[str, str]:
        return {"connector_kind": "sdk", "connector_id": self.connector_id}

    async def save_revision(self, client: Client, source: str) -> str:
        saved = tool_payload(await client.call_tool(_SAVE, {
            "draft_id": self.draft_id, "expected_revision_id": self.revision_id, "source": source,
        }))
        return saved["revision_id"]


async def _submit_sdk(client: Client, source: str) -> _SdkSubmission:
    created = tool_payload(await client.call_tool(CREATE, {"source": source}))
    draft_id, revision_id = created["draft_id"], created["revision_id"]
    submitted = tool_payload(await client.call_tool(SUBMIT, {"draft_id": draft_id, "revision_id": revision_id}))
    return _SdkSubmission(draft_id, revision_id, submitted["connector_id"], source)


async def _publish_sdk(database: Database, submission: _SdkSubmission) -> None:
    publishing = await create_connector_publishing_store(database)
    managed_id = managed_id_from_permission_id(submission.connector_id)
    await save_settings(database, managed_id, {"workspace": "private-value", "mode": "preview"})
    await mark_configuration_ready(database, managed_id)
    await publishing.publish_connector(submission.connector_id)


async def _published_revision_pair(
    harness: DraftHarness, client: Client, source: str, candidate: str,
) -> dict[str, Any]:
    submission = await _submit_sdk(client, source)
    connector = submission.connector
    query = {"request": {"operation": "read_sdk_revision_status", "connector": connector}}
    candidate_id = await submission.save_revision(client, candidate)
    assert tool_payload(await client.call_tool(_INSPECT, query))["result"]["result"]["candidate_revision_id"] == "no_candidate"
    await _publish_sdk(harness.database, submission)
    status = tool_payload(await client.call_tool(_INSPECT, query))["result"]["result"]
    assert status["active_revision_id"] == submission.revision_id
    assert status["candidate_revision_id"] == candidate_id
    compare = {
        "operation": "inspect_sdk_revision", "connector": connector,
        "expected_active_revision_id": status["active_revision_id"], "candidate_revision_id": status["candidate_revision_id"],
    }
    return compare


@dataclass(frozen=True)
class _SdkConfiguration:
    client: Client
    submission: _SdkSubmission
    events: DatabaseEventStream
    database: Database

    @property
    def connector(self) -> dict[str, str]:
        return self.submission.connector

    async def inspect(self) -> dict[str, Any]:
        result = await self.client.call_tool(_INSPECT, {"request": {
            "operation": "read_connector_configuration", "connector": self.connector,
        }})
        return tool_payload(result)["result"]["result"]

    async def apply(self, desired: dict[str, Any]) -> CallToolResult:
        return await self.client.call_tool(APPLY, {"request": {
            "operation": "update_connector_configuration", "connector": self.connector, "desired_state": desired,
        }}, raise_on_error=False)

    async def patch(self, *operations: dict[str, Any]) -> dict[str, Any]:
        return tool_payload(await self.apply({"operations": list(operations)}))["result"]["result"]


@asynccontextmanager
async def _sdk_configuration(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_SdkConfiguration]:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        await register_group_instance(harness.database, "team")
        submission = await _submit_sdk(client, source)
        await _publish_sdk(harness.database, submission)
        yield _SdkConfiguration(client, submission, DatabaseEventStream(harness.database), harness.database)


_ENABLE = {
    "operation": "set_capability_activation", "capability_kind": "tool",
    "capability_key": "probe", "activation_status": "enabled",
}
_ASK = {
    "operation": "set_capability_invocation_policy", "capability_kind": "tool",
    "capability_key": "probe", "mode": "ask", "expected_revision": 0,
}
_OVERRIDE = {"operation": "set_capability_description", "description": "Review probes", "expected_revision": 0}
_RESTORE = {"operation": "use_system_capability_description", "expected_revision": 1}
_EXPOSED = {"mode": "direct", "groups": {"team": {"mode": "deferred"}}}


def _group_patch(group: dict[str, Any], **changes: object) -> dict[str, Any]:
    return {
        "operation": "patch_group_grant", "group_id": group["group_id"], "instance_id": group["instance_id"],
        "patch": {"operation": "patch_connectors", **changes},
    }


def _exposure(state: dict[str, Any], revision: int, mode: str) -> dict[str, Any]:
    group, = state["group_permissions"]
    return _group_patch(group, exposures=[{
        "connector_id": state["connector"]["connector_id"], "expected_revision": revision, "mode": mode,
    }])


async def test_admin_mcp_enables_only_the_exact_prompt_and_template(monkeypatch: pytest.MonkeyPatch) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8") + """

@connector.prompt(name="probe", description="View probe.", input_schema={
    "type": "object", "properties": {}, "additionalProperties": False,
})
async def describe_probe(*, configuration: dict[str, str], context: HttpContext) -> str:
    return "Probe"

@connector.resource("docs://library/{book}", name="detail", description="Book details.", input_schema={
    "type": "object", "properties": {"book": {"type": "string"}}, "required": ["book"], "additionalProperties": False,
})
async def detail(*, configuration: dict[str, str], context: HttpContext, book: str) -> str:
    return book
"""
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        submission = await _submit_sdk(client, source)
        config = _SdkConfiguration(client, submission, DatabaseEventStream(harness.database), harness.database)
        template = "docs://library/{book}"
        result = await config.patch(
            {**_ENABLE, "capability_kind": "prompt"},
            {**_ENABLE, "capability_kind": "resource_template", "capability_key": template},
            _ASK,
        )
        assert result["capabilities"] == (await config.inspect())["capabilities"]
        tool, prompt, resource = result["capabilities"]
        assert tool["activation_status"] == "disabled"
        assert tool["invocation_policy"] == {"mode": "ask", "revision": 1}
        assert (prompt["capability_kind"], prompt["capability_key"], prompt["activation_status"]) == ("prompt", "probe", "enabled")
        assert (resource["capability_kind"], resource["capability_key"], resource["activation_status"]) == (
            "resource_template", template, "enabled",
        )
        assert prompt.get("invocation_policy") is None and resource.get("invocation_policy") is None


async def test_sdk_empty_updates_only_read_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        events = await config.events.list_after(0, 100)
        before = await config.inspect()
        assert before["connector"] == config.connector
        assert before["publication_state"] == "published"
        assert before["ready"] and before["can_enable"] and before["can_publish"]
        assert before["diagnostic"] == "ready"
        assert before["bindings_ready"] and before["targets"] == []
        assert before["capability_description"] == {"state": "system", "revision": 0}
        assert before["capabilities"] == [{
            "capability_kind": "tool", "capability_key": "probe", "activation_status": "disabled",
            "invocation_policy": {"mode": "direct", "revision": 0},
        }]
        assert "private-value" not in repr(before)
        inspection_fields = {"setup", "targets", "bindings_ready", "active_revision_id"}
        expected = {key: value for key, value in before.items() if key not in inspection_fields}
        for desired in ({}, {"operations": []}):
            assert tool_payload(await config.apply(desired))["result"]["result"] == expected
            assert await config.inspect() == before
            assert await config.events.list_after(0, 100) == events


async def test_sdk_policy_does_not_activate_tool_and_description_can_be_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        before = await config.inspect()
        updated = await config.patch(_ASK)
        assert updated["capabilities"] == [{
            **before["capabilities"][0], "activation_status": "disabled", "invocation_policy": {"mode": "ask", "revision": 1},
        }]
        assert await config.inspect() == {**before, **updated}
        overridden = await config.patch(_OVERRIDE)
        assert overridden["capability_description"] == {"state": "overridden", "description": "Review probes", "revision": 1}
        publication = await config.client.call_tool(APPLY, {"request": {
            "operation": "set_connector_publication", "connector": config.connector, "publication_state": "unpublished",
        }})
        assert tool_payload(publication)["result"]["result"] == {**overridden, "publication_state": "unpublished"}
        unpublished = await config.inspect()
        restored = await config.patch(_RESTORE, {**_ASK, "mode": "direct", "expected_revision": 1})
        assert restored["capability_description"] == {"state": "system", "revision": 2}
        assert restored["capabilities"] == [{
            **before["capabilities"][0], "invocation_policy": {"mode": "direct", "revision": 2},
        }]
        assert await config.inspect() == {**unpublished, **restored}


async def test_sdk_mixed_patch_reports_changes_and_stale_edit_recovery(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        submission = config.submission
        candidate = submission.source.replace('name="probe"', 'name="other"')
        assert candidate != submission.source
        head_id = await submission.save_revision(config.client, candidate)
        assert head_id != submission.revision_id
        before = await config.inspect()
        assert before["active_revision_id"] == submission.revision_id
        tool, = before["capabilities"]
        assert (tool["capability_kind"], tool["capability_key"]) == ("tool", "probe")
        prior_events = await config.events.list_after(0, 100)
        changed = await config.patch(_ENABLE, _ASK, _OVERRIDE, _exposure(before, 0, "deferred"))
        assert changed["capabilities"] == [{
            **before["capabilities"][0], "activation_status": "enabled", "invocation_policy": {"mode": "ask", "revision": 1},
        }]
        assert changed["capability_description"] == {"state": "overridden", "description": "Review probes", "revision": 1}
        assert changed["exposure"] == {"revision": 1, "policy": _EXPOSED}
        current = await config.inspect()
        assert current == {**before, **changed}
        assert current["publication_state"] == "published"
        assert current["active_revision_id"] == submission.revision_id
        events = await config.events.list_after(0, 100)
        assert sorted(entry.event.event_type for entry in events[len(prior_events):]) == [
            "connector.capability_activation.changed",
            "connector.capability_description_override.changed",
            "connector.invocation_policy.changed",
            "mcp.provider_exposure.changed",
        ]
        reverse = [
            {**_ENABLE, "activation_status": "disabled"}, {**_ASK, "mode": "direct", "expected_revision": 1},
            _RESTORE, _exposure(before, 1, "inherit"),
        ]
        for index, code in ((1, "revision_conflict"), (3, "tool_exposure_revision_conflict")):
            with subtests.test(stale=reverse[index]["operation"]):
                operations = reverse.copy()
                operations[index] = _ASK | {"mode": "direct"} if index == 1 else _exposure(before, 0, "inherit")
                guidance = _failure(await config.apply({"operations": operations}))
                assert guidance["error"]["code"] == code
                assert guidance["recovery"]["retry"] == "inspect_before_retry"
                assert await config.inspect() == current
                assert await config.events.list_after(0, 100) == events


async def test_sdk_group_changes_share_one_commit_and_report_exact_assignments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        await register_group_instance(config.database, "writers")
        before = await config.inspect()
        grants = []
        for group in before["group_permissions"]:
            read = await config.client.call_tool(_INSPECT, {"request": {
                "operation": "read_group_grants", "group_id": group["group_id"],
            }})
            assert tool_payload(read)["result"]["result"]["instance_id"] == group["instance_id"]
            capability, = group["capabilities"]
            assert capability == {"capability_kind": "tool", "capability_key": "probe", "status": "disabled"}
            grants.append({**group, "capabilities": [{**capability, "status": "enabled"}]})
        assert [grant["group_id"] for grant in grants] == ["team", "writers"]
        connector_id = config.connector["connector_id"]
        capability_change = {
            "connector_id": connector_id, "capability_kind": "tool", "capability_key": "probe", "permission_status": "enabled",
        }
        modes = {"team": "deferred", "writers": "code_mode"}

        def patches(revision: int) -> list[dict[str, Any]]:
            return [
                _group_patch(grant, capabilities=[capability_change], exposures=[{
                    "connector_id": connector_id, "expected_revision": revision, "mode": modes[grant["group_id"]],
                }])
                for grant in grants
            ]

        first, second = patches(0)
        operations = [_ENABLE, _ASK, _OVERRIDE, first, second]
        tool = next(tool for tool in await config.client.list_tools() if tool.name == APPLY)
        request = {"operation": "update_connector_configuration", "connector": config.connector}
        validator = Draft202012Validator(tool.input_schema)
        assert validator.is_valid({"request": {**request, "desired_state": {"operations": operations}}})
        for invalid in (
            {**first, "connector_status": "enabled"}, _group_patch(first, capabilities=[]),
            {key: value for key, value in first.items() if key != "instance_id"},
            {"operation": "update_group_permissions", **grants[0]},
            {"operation": "set_tool_exposure", "expected_revision": 0, "policy": _EXPOSED},
        ):
            assert not validator.is_valid({"request": {**request, "desired_state": {"operations": [invalid]}}})
        previous = await config.events.list_after(0, 100)
        changed = await config.patch(*operations)
        assert changed["group_permissions"] == grants
        assert changed["exposure"]["policy"] == {"mode": "direct", "groups": {key: {"mode": mode} for key, mode in modes.items()}}
        assert changed["capabilities"][0]["activation_status"] == "enabled"
        assert changed["capabilities"][0]["invocation_policy"] == {"mode": "ask", "revision": 1}
        assert changed["exposure"]["revision"] == changed["capability_description"]["revision"] == 1
        assert await config.inspect() == {**before, **changed}
        events = await config.events.list_after(0, 100)
        assert sorted(entry.event.event_type for entry in events[len(previous):]) == [
            "connector.capability_activation.changed", "connector.capability_description_override.changed",
            "connector.invocation_policy.changed", "mcp.group_permission.changed", "mcp.group_permission.changed",
            "mcp.provider_exposure.changed",
        ]
        assert await config.patch(*patches(1)) == changed
        assert await config.events.list_after(0, 100) == events


async def test_sdk_batches_distinguish_invalid_arguments_from_missing_targets(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        before = await config.inspect()
        events = await config.events.list_after(0, 100)
        group, = before["group_permissions"]
        connector_id = config.connector["connector_id"]
        grant = {"connector_id": connector_id, "capability_kind": "tool", "capability_key": "probe", "permission_status": "enabled"}
        patch = _group_patch(group, capabilities=[grant])
        for operations, code in (
            ([_ASK, _ENABLE, patch, {**patch, "group_id": "missing"}], "group_instance_changed"),
            ([_ENABLE, {**_ENABLE, "capability_key": "unknown"}], "capability_not_found"),
            ([_OVERRIDE, _ENABLE, _ENABLE], "invalid_arguments"),
            ([_ASK, {**_OVERRIDE, "description": "   "}], "invalid_arguments"),
            ([_ASK, {**patch, "connector_status": "enabled"}], "invalid_arguments"),
            ([_ASK, _group_patch(group, connectors=[{"connector_id": connector_id, "permission_status": "enabled"}])], "invalid_arguments"),
            ([_ASK, _group_patch(group, capabilities=[{**grant, "connector_id": connector_id.removeprefix("sdk:")}])], "invalid_arguments"),
        ):
            with subtests.test(operations=operations):
                guidance = _failure(await config.apply({"operations": operations}))
                assert guidance["error"]["code"] == code
        assert await config.inspect() == before
        assert await config.events.list_after(0, 100) == events


async def test_unsupported_sdk_runtime_allows_idempotent_disable_without_losing_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        await config.patch(_ENABLE, _ASK)
        last = (await config.events.list_after(0, 100))[-1].sequence
        monkeypatch.setattr("umbod.hosting.servers.administrator.supports_sdk_capabilities", lambda _mode: False)
        for operation in (_ENABLE, {**_ASK, "mode": "direct", "expected_revision": 1}):
            guidance = _failure(await config.apply({"operations": [operation]}))
            assert guidance["error"]["code"] == "sdk_runtime_conflict"
            assert "unsupported_deployment" in guidance["error"]["message"]
        exposure_only = await config.patch(_exposure(await config.inspect(), 0, "deferred"))
        assert exposure_only["exposure"] == {"revision": 1, "policy": _EXPOSED}
        assert exposure_only["capabilities"][0]["activation_status"] == "enabled"
        for _ in range(2):
            result = await config.patch({**_ENABLE, "activation_status": "disabled"})
            assert result["diagnostic"] == "unsupported_deployment"
            tool, = result["capabilities"]
            assert tool["activation_status"] == "disabled"
            assert tool["invocation_policy"] == {"mode": "ask", "revision": 1}
        event, = await config.events.list_after_types(last, 10, ("connector.capability_activation.changed",))
        assert event.event.metadata["capability_key"] == "probe"


@pytest.mark.parametrize("overridden", [False, True])
async def test_missing_authored_description_allows_inspection_exposure_and_atomic_disable(
    monkeypatch: pytest.MonkeyPatch, overridden: bool,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        enabled = await config.patch(_ENABLE, _OVERRIDE) if overridden else await config.patch(_ENABLE)
        identifier = managed_id_from_permission_id(config.connector["connector_id"])
        async with config.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(
                MANAGED_CAPABILITY_DESCRIPTION_TABLE,
                DeleteQuery(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, str(identifier))),
            )
        with pytest.raises(ManagedCatalogUnavailable):
            await save_settings(config.database, identifier, {"workspace": "unverified", "mode": "preview"})
        before = await config.inspect()
        assert before["diagnostic"] == "unsupported_inventory"
        assert before["setup"] == "not_available"
        assert not before["bindings_ready"] and before["targets"] == []
        assert not before["can_enable"] and not before["can_publish"]
        assert before["capability_description"] == enabled["capability_description"]
        assert before["capabilities"][0]["activation_status"] == "enabled"

        exposed = await config.patch(_exposure(before, 0, "deferred"))
        assert exposed["exposure"] == {"revision": 1, "policy": _EXPOSED}
        assert exposed["capability_description"] == before["capability_description"]
        current = await config.inspect()
        assert current == {**before, **exposed}

        disable = {**_ENABLE, "activation_status": "disabled"}
        events = await config.events.list_after(0, 100)
        stale = _exposure(before, 0, "inherit")
        failure = _failure(await config.apply({"operations": [disable, stale]}))
        assert failure["error"]["code"] == "tool_exposure_revision_conflict"
        assert await config.inspect() == current
        assert await config.events.list_after(0, 100) == events

        disabled = await config.patch(disable)
        assert disabled["capabilities"][0]["activation_status"] == "disabled"
        assert disabled["capability_description"] == before["capability_description"]
        assert disabled["diagnostic"] == "unsupported_inventory"
        assert await config.inspect() == {**current, **disabled}


async def test_sdk_inventory_diagnostics_and_safe_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _sdk_configuration(monkeypatch) as config:
        inventory = AsyncMock(return_value=ManagedInventoryUnavailable.NOT_SAVED)
        monkeypatch.setattr(DatabaseManagedConnectorCatalogStore, "read_inventory", inventory)
        report = await config.inspect()
        assert report["diagnostic"] == "unsupported_inventory"
        assert not report["can_enable"] and not report["can_publish"]
        assert report["capabilities"] == []
        assert report["capability_description"] == {"state": "system", "revision": 0}
        inventory.side_effect = ManagedCatalogUnavailable(_PRIVATE_SOURCE)
        failure = await config.apply({"operations": [{**_ENABLE, "activation_status": "disabled"}]})
        assert _PRIVATE_SOURCE not in repr(failure)
        guidance = _failure(failure)
        assert guidance["error"]["code"] == "sdk_runtime_unavailable"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"


@pytest.mark.parametrize("outcome", ["valid", "invalid", "http"])
async def test_apply_sdk_revision_checks_runtime_and_http_dependencies(monkeypatch: pytest.MonkeyPatch, outcome: str) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    candidate = source.replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        f'return ConfigurationCheckResult(valid={outcome != "invalid"})',
    )
    if outcome == "http":
        candidate = candidate.replace("http_targets={}", 'http_targets={"api": "Manage items"}')
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        pair = await _published_revision_pair(harness, client, source, candidate)
        request = {**pair, "operation": "apply_sdk_revision"}
        query = {"request": {"operation": "read_sdk_revision_status", "connector": pair["connector"]}}
        for field in ("http_authentication", "review_id", "approved"):
            forged = await client.call_tool(APPLY, {"request": {**request, field: True}}, raise_on_error=False)
            assert forged.is_error
        result = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
        assert "private-value" not in repr(result)
        assert "Configuration check must not run" not in repr(result)
        status = tool_payload(await client.call_tool(_INSPECT, query))["result"]["result"]
        assert status["published"]
        if outcome == "valid":
            assert tool_payload(result)["result"]["result"] == {
                "connector": pair["connector"], "active_revision_id": pair["candidate_revision_id"],
                "previous_active_revision_id": pair["expected_active_revision_id"],
            }
            assert status["active_revision_id"] == pair["candidate_revision_id"]
            replay = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
            assert _failure(replay)["error"]["code"] == "sdk_active_revision_changed"
        else:
            assert status["active_revision_id"] == pair["expected_active_revision_id"]
            if outcome == "invalid":
                assert _failure(result)["error"]["code"] == "sdk_candidate_configuration_rejected"
            else:
                handoff = tool_payload(result)["result"]["result"]
                assert handoff["status"] == "review_required"
                assert "read_sdk_revision_status" in handoff["next_action"]
                assert handoff["review_url"] in repr(result.content)


@pytest.mark.parametrize("decision", ["approve", "deny", "replace"])
async def test_sdk_binding_administration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, decision: str) -> None:
    prompts: list[str] = []
    candidate = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    source = candidate.replace("http_targets={}", 'http_targets={"api": "Manage items", "other": "Other"}')
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        pair = await _published_revision_pair(harness, client, source, candidate)
        connector = pair["connector"]
        managed = managed_id_from_permission_id(connector["connector_id"])
        revision = pair["expected_active_revision_id"]
        key = SdkHttpAuthenticationKey(managed, UUID(revision), "api")
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        store = DatabaseSdkHttpAuthenticationStore(harness.database, ciphers.sdk_http, bearer_encryption_available=True)
        credential = BearerSdkHttp(origin="https://private.example", authentication_type="bearer", bearer_token=_PRIVATE_SOURCE)
        await put_binding(harness.database, store, key, credential)
        await put_binding(harness.database, store, SdkHttpAuthenticationKey(managed, UUID(revision), "other"), credential)
        await harness.set_enabled(False)
        inspection = {"request": {"operation": "read_connector_configuration", "connector": connector}}
        report = tool_payload(await client.call_tool(_INSPECT, inspection))["result"]["result"]
        assert report["bindings_ready"] and report["active_revision_id"] == revision
        target = {"kind": "http", "target_id": "api"}
        version = str((await store.read(managed)).configured["api"].version)
        assert report["targets"][0] == {"target": target, "binding": {
            "status": "available", "version": version, "metadata": {"authentication_type": "bearer"},
        }}
        removal = {"target": target, "expected_binding_version": version, "expected_active_revision_id": revision}
        request = {
            "operation": "update_connector_configuration", "connector": connector, "delete_sdk_target_binding": removal,
        }

        async def elicit(message: str, *args: object) -> dict[str, bool]:
            prompts.append(message)
            if decision == "replace":
                await put_binding(harness.database, store, key, credential)
            return {"value": decision != "deny"}

        async with Client(harness.connect(LOCAL_OAUTH_TOKEN).transport, elicitation_handler=elicit, timeout=10) as admin:
            for patch in (
                {"expected_binding_version": str(uuid4())}, {"expected_active_revision_id": str(uuid4())},
                {"target": {**target, "kind": "lookup"}}, {"target": {**target, "target_id": "other"}},
            ):
                stale_request = {**request, "delete_sdk_target_binding": {**removal, **patch}}
                stale = await admin.call_tool(APPLY, {"request": stale_request}, raise_on_error=False)
                assert _failure(stale)["error"]["code"] == "sdk_binding_changed"
            assert not prompts
            response = await admin.call_tool(APPLY, {"request": request}, raise_on_error=False)
        assert len(prompts) == 1 and all(value in prompts[0] for value in (version, revision, connector["connector_id"], '"api"'))
        after = tool_payload(await client.call_tool(_INSPECT, inspection))["result"]["result"]
        assert after["targets"][1] == report["targets"][1]
        assert all(secret not in repr((report, after, prompts, response)) for secret in (_PRIVATE_SOURCE, "private.example"))
        if decision == "approve":
            assert tool_payload(response)["result"]["operation"] == "update_connector_configuration"
            assert tool_payload(response)["result"]["result"] == {"connector": connector, "target": target, "deleted": True}
            assert not after["bindings_ready"] and after["targets"][0]["binding"] == {"status": "missing"}
            assert after["publication_state"] == "published" and not after["ready"]
            assert after["diagnostic"] == "missing_http_authentication"
        elif decision == "replace":
            assert _failure(response)["error"]["code"] == "sdk_binding_changed"
            assert after["targets"][0]["binding"]["version"] != version
        else:
            assert response.is_error and after == report


@pytest.mark.parametrize("action", ["retain", "remove", "blocked"])
async def test_http_revision_requires_review_without_touching_existing_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str,
) -> None:
    candidate = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    source = candidate.replace("http_targets={}", 'http_targets={"api": "Manage items"}')
    if action == "retain":
        candidate = source.replace('raise RuntimeError("Tool must not run for the inactive fixture")', 'return {"changed": "true"}')
    if action == "blocked":
        candidate = source.replace('name="probe"', 'name="other"')
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        pair = await _published_revision_pair(harness, client, source, candidate)
        managed = managed_id_from_permission_id(pair["connector"]["connector_id"])
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        bindings = DatabaseSdkHttpAuthenticationStore(harness.database, ciphers.sdk_http, bearer_encryption_available=True)
        key = SdkHttpAuthenticationKey(managed, UUID(pair["expected_active_revision_id"]), "api")
        await put_binding(harness.database, bindings, key, BearerSdkHttp(
            origin="https://example.test", authentication_type="bearer", bearer_token=_PRIVATE_SOURCE,
        ))
        await mark_configuration_ready(harness.database, managed)
        before = await bindings.read(managed)
        request = {**pair, "operation": "apply_sdk_revision"}
        result = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
        inspection = tool_payload(await client.call_tool(_INSPECT, {"request": pair}))["result"]["result"]
        if action == "blocked":
            assert inspection["disposition"] == "blocked" and inspection["blockers"]
            assert _failure(result)["error"]["code"] == "sdk_revision_blocked"
            assert "review_url" not in repr(result)
        else:
            assert inspection["disposition"] == "browser_review"
            assert inspection["http_targets"] == [{"target_id": "api", "action": action}]
            handoff = tool_payload(result)["result"]["result"]
            assert handoff["status"] == "review_required"
            url = urlsplit(handoff["review_url"])
            assert (url.scheme, url.netloc, url.path) == ("http", "127.0.0.1:3197", "/admin/sdk-connectors")
            query = parse_qs(url.query, strict_parsing=True)
            fingerprint, = query.pop("review_id")
            assert len(bytes.fromhex(fingerprint)) == 32
            assert query == {
                "connector": [str(managed)], "expected_active_revision_id": [pair["expected_active_revision_id"]],
                "candidate_revision_id": [pair["candidate_revision_id"]],
            }
        assert "https://example.test" not in repr((result, inspection))
        assert _PRIVATE_SOURCE not in repr((result, inspection))
        assert (await bindings.read(managed)) == before
        assert (await bindings.bearer_token_for(key, before.configured["api"].version)).get_secret_value() == _PRIVATE_SOURCE
        if action == "retain":
            await client.call_tool(_SAVE, {
                "draft_id": str(before.pin.revision.draft_id), "expected_revision_id": pair["candidate_revision_id"], "source": source,
            })
            stale = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
            assert _failure(stale)["error"]["code"] == "sdk_revision_apply_state_changed"
            assert "review_url" not in repr(stale)


async def test_revision_switch_unconfirmed_requires_status_readback(monkeypatch: pytest.MonkeyPatch) -> None:
    async def uncertain(
        _store: DatabaseRevisionApplicationStore[ApplySdkRevision, RevisionDependencies],
        revision: PreparedRevisionSwitch[ApplySdkRevision, RevisionDependencies],
    ) -> None:
        raise RevisionApplyError(RevisionApplyErrorCode.WRITE_UNCONFIRMED)

    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    candidate = source.replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        "return ConfigurationCheckResult(valid=True)",
    )
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        pair = await _published_revision_pair(harness, client, source, candidate)
        monkeypatch.setattr(DatabaseRevisionApplicationStore, "switch", uncertain)
        request = {**pair, "operation": "apply_sdk_revision"}
        result = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "sdk_revision_apply_write_unconfirmed"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert "read_sdk_revision_status" in repr(guidance)


async def test_sdk_revision_review_is_offline_and_rechecks_authoring(monkeypatch: pytest.MonkeyPatch) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        compare = await _published_revision_pair(harness, client, source, source.replace("Workspace", _PRIVATE_SOURCE))
        query = {"request": {"operation": "read_sdk_revision_status", "connector": compare["connector"]}}
        result = await client.call_tool(_INSPECT, {"request": compare})
        review = tool_payload(result)["result"]["result"]
        assert review["runtime_checks"] == "not_run"
        assert review["configuration_schema_changed"]
        assert _PRIVATE_SOURCE not in repr(result)
        assert "private-value" not in repr(result)
        stale = {**compare, "expected_active_revision_id": compare["candidate_revision_id"]}
        error = _failure(await client.call_tool(_INSPECT, {"request": stale}, raise_on_error=False))
        assert error["error"]["code"] == "sdk_active_revision_changed"
        await harness.set_enabled(False)
        inspection = next(tool for tool in await client.list_tools() if tool.name == _INSPECT)
        assert "inspect_sdk_revision" not in repr(inspection)
        assert "apply_sdk_revision" not in repr(next(tool for tool in await client.list_tools() if tool.name == APPLY))
        request = {**compare, "operation": "apply_sdk_revision"}
        rejected = await client.call_tool(APPLY, {"request": request}, raise_on_error=False)
        assert _failure(rejected)["error"]["code"] == "sdk_drafts_disabled"
        disabled = tool_payload(await client.call_tool(_INSPECT, query))["result"]["result"]
        assert not disabled["authoring_enabled"]
        assert disabled["active_revision_id"] == compare["expected_active_revision_id"]
        assert disabled["candidate_revision_id"] == "no_candidate"
        denied = await client.call_tool(_INSPECT, {"request": compare}, raise_on_error=False)
        assert _failure(denied)["error"]["code"] == "sdk_drafts_disabled"


async def test_saving_and_validating_a_new_revision_does_not_change_the_published_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client, harness.connect("other_subject") as editor:
        await harness.set_enabled(True)
        saved = tool_payload(await client.call_tool(CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submitted = tool_payload(await client.call_tool(SUBMIT, revision))
        publication_id = submitted["connector_id"]
        connector_id = managed_id_from_permission_id(publication_id)
        publishing = await create_connector_publishing_store(harness.database)
        await publishing.publish_connector(publication_id)
        reader = DatabasePinnedSdkSourceReader(harness.database)
        published = (await reader.read_pinned_bundle(connector_id)).source
        listed = {tool.name for tool in await client.list_tools()}

        updated = tool_payload(await editor.call_tool(_SAVE, {
            "draft_id": saved["draft_id"], "expected_revision_id": saved["revision_id"],
            "source": source.replace("Workspace", "Updated workspace"),
        }))
        edited_revision = {"draft_id": updated["draft_id"], "revision_id": updated["revision_id"]}
        validation = tool_payload(await editor.call_tool(_VALIDATE, edited_revision))
        conflict = _failure(await editor.call_tool(SUBMIT, edited_revision, raise_on_error=False))

        assert conflict["error"]["code"] == "sdk_submission_conflict"
        assert validation["status"] == "valid"
        assert updated["source_sha256"] != published.source_sha256
        assert await publishing.is_published(publication_id)
        assert (await reader.read_pinned_bundle(connector_id)).source == published
        assert {tool.name for tool in await client.list_tools()} == listed


@pytest.mark.parametrize(
    ("old", "new", "expected_code"),
    [
        ('"title": "Workspace"', '"default": "private-source-marker"', "sdk_submission_unsupported_configuration"),
        ('from umbod_sdk.connectors import ConfigurationCheckResult, Connector', 'def broken(:',
         "sdk_submission_invalid_revision"),
    ],
)
async def test_submit_refuses_ineligible_revision_without_writing(
    old: str, new: str, expected_code: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8").replace(old, new)
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        stored = tool_payload(await client.call_tool(CREATE, {"source": source}))
        result = await client.call_tool(SUBMIT, {
            "draft_id": stored["draft_id"], "revision_id": stored["revision_id"],
        }, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == expected_code
        assert guidance["operation_state"] == "not_started"
        assert _PRIVATE_SOURCE not in repr(result)
        assert await harness.managed_records() == []


async def test_unreadable_settings_hide_and_deny_cached_authoring_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        assert _NAMES <= {tool.name for tool in await client.list_tools()}
        source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
        stored = tool_payload(await client.call_tool(CREATE, {"source": source}))
        state = await harness.authoring_state()

        async def unavailable(_store: DatabaseSystemSettingsStore) -> Never:
            raise SettingsStorageUnavailable() from RuntimeError(_PRIVATE_SOURCE)

        monkeypatch.setattr(DatabaseSystemSettingsStore, "read", unavailable)
        assert not _NAMES.intersection(tool.name for tool in await client.list_tools())
        [event] = [event for event in harness.failures.events if event.kind is ApplicationFailureKind.SDK_DRAFT_SETTINGS]
        attributes = dict(event.attributes)
        assert attributes["reason"] == "settings_unavailable"
        assert attributes["exception.type"] == "SettingsStorageUnavailable"
        assert "RuntimeError: [message omitted]" in str(attributes["exception.stacktrace"])
        assert _PRIVATE_SOURCE not in event.model_dump_json()
        comparison = {"request": {
            "operation": "inspect_sdk_revision",
            "connector": {"connector_kind": "sdk", "connector_id": f"sdk:{uuid4()}"},
            "expected_active_revision_id": str(uuid4()), "candidate_revision_id": str(uuid4()),
        }}
        unavailable_result = await client.call_tool(_INSPECT, comparison, raise_on_error=False)
        assert _failure(unavailable_result)["error"]["code"] == "sdk_revision_unavailable"
        assert _PRIVATE_SOURCE not in repr(unavailable_result)
        for name, arguments in _authoring_calls(source, stored["draft_id"], stored["revision_id"]).items():
            result = await client.call_tool(name, arguments, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "sdk_drafts_disabled", name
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
    validate = SdkDraftValidation.validate_saved_revision
    read = DatabaseDraftStore.read

    async def pause_validation(validator: SdkDraftValidation, revision: DraftRevision) -> DraftValidationReport:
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

    monkeypatch.setattr(SdkDraftValidation, "validate_saved_revision", pause_validation)
    monkeypatch.setattr(DatabaseDraftStore, "read", track_read)
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as first, harness.connect("other_subject") as second:
        await harness.set_enabled(True)
        source = SUBMISSION_FIXTURE.read_text(encoding="utf-8") if is_valid else "def broken(:\n"
        stored = tool_payload(await first.call_tool(CREATE, {"source": source}))
        revision = {key: stored[key] for key in ("draft_id", "revision_id")}
        async with TaskGroup() as calls:
            first_call = calls.create_task(first.call_tool(SUBMIT, revision, raise_on_error=False))
            try:
                await wait_for(validating.wait(), timeout=5)
                second_call = calls.create_task(second.call_tool(SUBMIT, revision, raise_on_error=False))
                await wait_for(second_read.wait(), timeout=5)
                completed, _ = await wait({second_call}, timeout=0.2)
                assert not completed
            finally:
                release_validation.set()
        assert validation_count == 1
        if is_valid:
            assert tool_payload(first_call.result()) == tool_payload(second_call.result())
            assert len(await harness.managed_records()) == 1
        else:
            for call in (first_call, second_call):
                guidance = _failure(call.result())
                assert guidance["error"]["code"] == "sdk_submission_invalid_revision"
                assert guidance["error"]["message"] == (
                    "The saved revision did not pass offline validation. "
                    "Validate it for correction guidance before saving and submitting a new revision."
                )
                assert guidance["operation_state"] == "not_started"
                assert guidance["recovery"]["retry"] == "after_correction"
            assert await harness.managed_records() == []


async def test_submit_uncertain_write_reports_safe_inspection_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    async def unconfirmed(
        _store: DatabaseManagedConnectorStore, _submission: SdkConnectorSubmission,
    ) -> ManagedSubmissionWriteResult:
        raise ManagedSubmissionWriteUnconfirmed(_PRIVATE_SOURCE)

    monkeypatch.setattr(DatabaseManagedConnectorStore, "submit", unconfirmed)
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        stored = tool_payload(await client.call_tool(CREATE, {"source": source}))
        result = await client.call_tool(SUBMIT, {
            "draft_id": stored["draft_id"], "revision_id": stored["revision_id"],
        }, raise_on_error=False)
        guidance = _failure(result)
        assert guidance["error"]["code"] == "sdk_submission_write_unconfirmed"
        assert guidance["operation_state"] == "unknown"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert _PRIVATE_SOURCE not in repr(result)


def _downstream_arguments() -> dict[str, Any]:
    return {
        "operation": "create", "connector": {"connector_kind": "downstream_mcp"}, "idempotency_key": str(uuid4()),
        "configuration": {
            "endpoint_url": "https://api.example.test/mcp", "display_name": "Issue tracker",
            "capability_description": "Search issue titles", "tool_name_prefix": "work_items",
            "public_path": "/mcp/proxies/issues",
        },
    }


def _resolve_schema(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in node:
        return schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
    return node


def _request_operations(schema: dict[str, Any]) -> dict[str, Any]:
    request = _resolve_schema(schema, schema["properties"]["request"])
    assert "oneOf" in request
    branches = [_resolve_schema(schema, branch) for branch in request["oneOf"]]
    return {
        _resolve_schema(schema, branch.get("oneOf", [branch])[0])["properties"]["operation"]["const"]: branch
        for branch in branches
    }


def _proposal_operations(schema: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    requests = _request_operations(schema)
    prepare = requests["prepare_connector_setup"]
    assert set(prepare["required"]) == set(prepare["properties"]) == {"operation", "proposal"}
    create = _resolve_schema(schema, prepare["properties"]["proposal"])
    assert create["properties"]["operation"]["const"] == "create"
    updates = [_resolve_schema(schema, branch) for branch in requests["update_connector_configuration"]["oneOf"]]
    [configure] = [branch for branch in updates if "proposal" in branch["properties"]]
    proposal = _resolve_schema(schema, configure["properties"]["proposal"])
    branches = [_resolve_schema(schema, branch) for branch in proposal["anyOf"]]
    assert all(branch["properties"]["operation"]["const"] == "configure" for branch in branches)
    return {"create": [create], "configure": branches}


def _configuration_kinds(schema: dict[str, Any]) -> list[str]:
    return sorted(
        _resolve_schema(schema, branch["properties"]["connector"])["properties"]["connector_kind"]["const"]
        for branch in _proposal_operations(schema)["configure"]
    )


async def test_packaged_setup_discovers_closed_contracts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _NAMES | _ADMIN_TOOLS <= tools.keys()
        prepare = tools[APPLY]
        status = tools[_INSPECT]
        prepare_validator = Draft202012Validator(prepare.input_schema, format_checker=FormatChecker())
        status_validator = Draft202012Validator(status.input_schema, format_checker=FormatChecker())
        arguments = prepare_arguments(sdk_permission_id(uuid4()), str(uuid4()))
        assert prepare.input_schema["required"] == status.input_schema["required"] == ["request"]
        operations = _proposal_operations(prepare.input_schema)
        assert set(operations) == {"create", "configure"}
        [downstream] = operations["create"]
        assert set(downstream["required"]) == set(downstream["properties"]) == set(_downstream_arguments())
        configuration = _resolve_schema(prepare.input_schema, downstream["properties"]["configuration"])
        assert not configuration.get("required")
        assert set(configuration["properties"]) == set(_downstream_arguments()["configuration"]) | {"authentication", "personal_oauth"}
        assert configuration["properties"]["endpoint_url"]["type"] == "string"
        assert configuration["properties"]["display_name"]["maxLength"] == 128
        assert downstream["properties"]["idempotency_key"]["format"] == "uuid"
        updates = {
            _resolve_schema(prepare.input_schema, branch["properties"]["connector"])["properties"]["connector_kind"]["const"]: branch
            for branch in operations["configure"]
        }
        assert set(updates) == {"sdk", "downstream_mcp"}
        removed = {**arguments["connector"], "connector_kind": "native"}
        for tool, validator, request in (
            (prepare, prepare_validator, setup_request({**arguments, "connector": removed})),
            (status, status_validator, {"request": {"operation": "read_connector_configuration", "connector": removed}}),
        ):
            assert not validator.is_valid(request)
            rejected = await client.call_tool(tool.name, request, raise_on_error=False)
            assert _failure(rejected)["operation_state"] == "not_started"
        sdk = updates["sdk"]
        assert set(sdk["required"]) == set(sdk["properties"]) == set(arguments)
        assert sdk["properties"]["expected_revision"]["format"] == "uuid"
        assert "create" in prepare.description and "authorization_mode personal" in prepare.description
        assert prepare_validator.is_valid(setup_request(_downstream_arguments()))
        assert _SETUP_INSPECTIONS <= _request_operations(status.input_schema).keys()
        assert prepare.annotations is None
        assert status.annotations.read_only_hint is True
        assert "configure" in prepare.description
        assert "read_setup" in status.description and "recover_setup" in status.description
        assert prepare_validator.is_valid(setup_request(arguments))
        for operation, proposal in (
            ("prepare_connector_setup", arguments), ("update_connector_configuration", _downstream_arguments()),
        ):
            invalid = {"request": {"operation": operation, "proposal": proposal}}
            assert not prepare_validator.is_valid(invalid)
            assert (await client.call_tool(APPLY, invalid, raise_on_error=False)).is_error
        assert not prepare_validator.is_valid(arguments)
        assert not prepare_validator.is_valid({"request": arguments})
        assert not prepare_validator.is_valid({**setup_request(arguments), "extra": True})
        assert not prepare_validator.is_valid(setup_request({**arguments, "operation": "prepare_unknown"}))
        assert not prepare_validator.is_valid(setup_request({**arguments, "bearer_token": _PRIVATE_SOURCE}))
        configuration = arguments["configuration"]
        assert prepare_validator.is_valid(setup_request({**arguments, "configuration": {**configuration, "settings": {"project": "team"}}}))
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
            result = await client.call_tool(_INSPECT, rejected, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _PRIVATE_SOURCE not in repr(result)


async def test_packaged_setup_rejects_non_string_operations_privately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, subtests: pytest.Subtests,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        for tool in (APPLY, _INSPECT):
            for operation in ([_PRIVATE_SOURCE], {"name": _PRIVATE_SOURCE}):
                with subtests.test(tool=tool, kind=type(operation).__name__):
                    result = await client.call_tool(tool, {"request": {"operation": operation}}, raise_on_error=False)
                    assert _failure(result)["error"]["code"] == "invalid_arguments"
                    assert _failure(result)["operation_state"] == "not_started"
                    assert _PRIVATE_SOURCE not in repr(result)
                    assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


async def test_packaged_setup_rejects_and_does_not_echo_input(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        arguments = prepare_arguments(sdk_permission_id(uuid4()), str(uuid4()))
        prepare = next(tool for tool in await client.list_tools() if tool.name == APPLY)
        validator = Draft202012Validator(prepare.input_schema, format_checker=FormatChecker())
        target = arguments["configuration"]["http_targets"][0]
        invalid_targets = (
            [target] * 17, [{**target, "action": "remove"}],
            [{**target, "authentication_type": "oauth"}], [{**target, "target_id": "../tracker"}],
            [{**target, "origin": "https://api.example.test:8443/path"}],
            [{**target, "origin": f"https://{_PRIVATE_SOURCE}@example.test:5432/path?query#fragment"}],
            [{**target, "bearer_token": _PRIVATE_SOURCE}],
            *([{**target, "authentication_type": "oauth2", key: _PRIVATE_SOURCE}] for key in ("token_endpoint", "client_id", "client_secret", "scopes")),
        )
        for invalid in (
            prepare_arguments(str(uuid4()), str(uuid4())),
            {**arguments, "expected_revision": "not-a-uuid"},
            {**arguments, "connector": {"connector_kind": "downstream_mcp"}},
            {**arguments, "connector_id": arguments["connector"]["connector_id"]},
            {**arguments, "bearer_token": _PRIVATE_SOURCE, _PRIVATE_SOURCE: "value"},
            {**arguments, "configuration": {"settings": {"project": [_PRIVATE_SOURCE]}}},
            {**arguments, "configuration": {**arguments["configuration"], "project": "team"}},
            *({**arguments, "configuration": {"http_targets": targets}} for targets in invalid_targets),
        ):
            assert not validator.is_valid(setup_request(invalid))
            result = await client.call_tool(APPLY, setup_request(invalid), raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert "not_started" == _failure(result)["operation_state"]
            assert _PRIVATE_SOURCE not in repr(result)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


async def test_setup_inspection_reports_downstream_requirements_and_only_safe_saved_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await harness.set_enabled(False)
        descriptor = next(tool for tool in await client.list_tools() if tool.name == _INSPECT)
        validator = Draft202012Validator(descriptor.input_schema)
        assert validator.is_valid({"request": {
            "operation": "read_connector_configuration", "connector": {"connector_kind": "sdk", "connector_id": sdk_permission_id(uuid4())},
        }})
        new = {"request": {"operation": "inspect_new", "connector_kind": "downstream_mcp"}}
        assert validator.is_valid(new)
        requirements = tool_payload(await client.call_tool(_INSPECT, new))["result"]["result"]
        assert requirements["prepare_operation"] == "create"
        assert requirements["required_fields"] == []
        assert set(requirements["optional_fields"]) == set(_downstream_arguments()["configuration"]) | {"authentication", "personal_oauth"}
        assert requirements["browser_fields"] == ["credentials"]
        assert requirements["header_types"] == ["bearer", "basic", "custom"]
        assert requirements["oauth_modes"] == ["personal"]
        connector = {"connector_kind": "downstream_mcp", "connector_id": "scope-test"}
        existing = {"request": {"operation": "read_connector_configuration", "connector": connector}}
        assert (await client.call_tool(_INSPECT, existing, raise_on_error=False)).is_error
        await ConnectorDefinitionStoreService(harness.database, CONNECTOR_DEFINITION_TABLE).save(
            SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
                connector_id=connector["connector_id"], display_name="Scope test", tool_name_prefix="scope_test",
                endpoint_url="https://scope.example.test/mcp", public_path=PROXY_PATH,
            )),
        )
        result = tool_payload(await client.call_tool(_INSPECT, existing))
        assert Draft202012Validator(descriptor.output_schema).is_valid(result)
        assert result["result"]["result"]["setup"] == {
            "connector": connector, "authentication_type": "none", "authorization_mode": "shared",
            "revision": result["result"]["result"]["setup"]["revision"], "credential_configured": False,
            "credential_actions": ["preserve", "replace"], "header_type": "not_applicable",
        }


@asynccontextmanager
async def _installed_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> AsyncIterator[tuple[DraftHarness, Client, dict[str, str], ConnectorCiphers]]:
    persistence = await prepared_inmemory_runtime()

    async def installed_runtime() -> PersistenceRuntime:
        return persistence

    try:
        await install_issue_tracker(persistence.database)
    except BaseException:
        await persistence.shutdown()
        raise
    monkeypatch.setattr("tests.umbod.mcp.sdk_draft_support.prepared_inmemory_runtime", installed_runtime)
    async with packaged_setup_harness(monkeypatch, tmp_path, enabled=enabled) as (harness, client, settings):
        inventory = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
        entry, = tool_payload(inventory)["result"]["result"]
        assert entry["installation"]["distribution"] == "issue-tracker"
        assert entry["connector"]["connector_kind"] == "sdk"
        yield harness, client, entry["connector"], ConnectorCiphers.from_settings(settings.connector_security)


@pytest.mark.parametrize("enabled", [False, True])
async def test_installed_sdk_setup_handoff_and_recovery_keep_values_private(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> None:
    async with _installed_setup(monkeypatch, tmp_path, enabled) as (harness, client, reference, ciphers):
        tools = {tool.name: tool for tool in await client.list_tools()}
        inspect = {"request": {"operation": "read_connector_configuration", "connector": reference}}
        assert Draft202012Validator(tools[_INSPECT].input_schema).is_valid(inspect)
        inspected = tool_payload(await client.call_tool(_INSPECT, inspect))
        assert Draft202012Validator(tools[_INSPECT].output_schema).is_valid(inspected)
        metadata = inspected["result"]["result"]["setup"]
        assert metadata["connector"] == reference
        assert metadata["configuration_saved"] is False
        assert [field["name"] for field in metadata["fields"]] == ["project"]
        assert metadata["missing_required_settings"] == ["project"]
        assert metadata["eligible_target_ids"] == ["tracker"]
        arguments = prepare_arguments(reference["connector_id"], metadata["active_revision_id"])
        arguments["configuration"]["settings"] = {"project": "suggested-project"}
        proposal = setup_request(arguments)
        assert Draft202012Validator(tools[APPLY].input_schema).is_valid(proposal)
        prepared = await client.call_tool(APPLY, proposal)
        assert Draft202012Validator(tools[APPLY].output_schema).is_valid(tool_payload(prepared))
        pending = tool_payload(prepared)["result"]["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"] == f"http://127.0.0.1:3197/setup/{pending['setup_id']}"
        recover = {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}}
        recovered = await client.call_tool(_INSPECT, recover)
        assert tool_payload(recovered)["result"]["result"] == pending
        bindings = DatabaseSdkHttpAuthenticationStore(harness.database, ciphers.sdk_http, bearer_encryption_available=True)
        service = create_sdk_setup(harness.database, bindings, clock=utc_now)

        async def check_runtime(connector_id: UUID, revision_id: UUID, configuration: SavedConfiguration) -> ConnectorConfigurationCheckResult:
            return ConnectorConfigurationCheckResult(valid=(
                sdk_permission_id(connector_id) == reference["connector_id"]
                and str(revision_id) == metadata["active_revision_id"]
                and configuration.values == {"project": "approved-project"}
            ))

        saved = await service.approve(UUID(pending["setup_id"]), http_approvals({"tracker": BearerSdkHttp(
            origin="https://private.example.test", authentication_type="bearer", bearer_token=_PRIVATE_SOURCE,
        )}), {"project": "approved-project"}, check_runtime, guard=allow_commit)
        assert isinstance(saved, Ready)
        read = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert Draft202012Validator(tools[_INSPECT].output_schema).is_valid(tool_payload(read))
        assert tool_payload(read)["result"]["result"]["status"] == "ready"
        updated = await client.call_tool(_INSPECT, inspect)
        assert tool_payload(updated)["result"]["result"]["setup"]["configuration_saved"] is True
        for value in ("suggested-project", "approved-project", _PRIVATE_SOURCE, "https://private.example.test"):
            assert value not in repr((prepared, recovered, read, updated, harness.logs.invocation_records()))


async def test_installed_sdk_setup_allows_browser_entry_but_rejects_secrets_and_invalid_inputs_privately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with _installed_setup(monkeypatch, tmp_path, False) as (harness, client, connector, _):
        inspected = await client.call_tool(_INSPECT, {"request": {"operation": "read_connector_configuration", "connector": connector}})
        request = {
            "operation": "configure", "connector": connector, "expected_revision": tool_payload(inspected)["result"]["result"]["setup"]["active_revision_id"],
            "configuration": {"settings": {}}, "idempotency_key": str(uuid4()),
        }
        assert tool_payload(await client.call_tool(APPLY, setup_request(request)))["result"]["result"]["status"] == "waiting_for_user"
        for changes in (
            {"configuration": {"settings": {"bot_token": _PRIVATE_SOURCE}}},
            {"configuration": {"settings": {"project": 123}}},
            {"expected_revision": _PRIVATE_SOURCE}, {"expected_revision": str(uuid4())},
            {"connector": {**connector, "connector_kind": "downstream_mcp"}}, {"operation": "create"},
        ):
            arguments = setup_request({**request, **changes, "idempotency_key": str(uuid4())})
            rejected = await client.call_tool(APPLY, arguments, raise_on_error=False)
            assert _failure(rejected)["operation_state"] == "not_started"
            assert _PRIVATE_SOURCE not in repr(rejected)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


async def test_settings_only_setup_uses_inspected_revision_without_exposing_suggestions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        draft = tool_payload(await client.call_tool(CREATE, {"source": SUBMISSION_FIXTURE.read_text(encoding="utf-8")}))
        submitted = tool_payload(await client.call_tool(SUBMIT, {key: draft[key] for key in ("draft_id", "revision_id")}))
        reference = {"connector_kind": "sdk", "connector_id": submitted["connector_id"]}
        inspected = tool_payload(await client.call_tool(_INSPECT, {"request": {
            "operation": "read_connector_configuration", "connector": reference,
        }}))["result"]["result"]["setup"]
        assert set(inspected["missing_required_settings"]) == {"workspace", "mode"}
        assert inspected["eligible_target_ids"] == inspected["replaceable_target_ids"] == []
        proposal = await client.call_tool(APPLY, setup_request({
            "operation": "configure", "connector": inspected["connector"], "expected_revision": inspected["active_revision_id"],
            "configuration": {"settings": {"workspace": "review-only"}}, "idempotency_key": str(uuid4()),
        }))
        assert tool_payload(proposal)["result"]["result"]["status"] == "waiting_for_user"
        assert "review-only" not in repr(proposal)


async def test_packaged_setup_proposes_oauth2_from_declarations_without_accepting_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    target = {"description": "Read issues", "authentication": "oauth2", "scopes": ["issues:read"]}
    source = ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8").replace(
        '"Read and create project issues"', repr(target),
    ).replace('configuration={"type": "object",', 'configuration={"type": "object", "additionalProperties": False,')
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        saved = tool_payload(await client.call_tool(CREATE, {"source": source}))
        submitted = tool_payload(await client.call_tool(SUBMIT, {key: saved[key] for key in ("draft_id", "revision_id")}))
        arguments = prepare_arguments(submitted["connector_id"], submitted["active_revision_id"])
        inspected = tool_payload(await client.call_tool(_INSPECT, {"request": {
            "operation": "read_connector_configuration", "connector": arguments["connector"],
        }}))["result"]["result"]["setup"]
        assert inspected["http_targets"] == submitted["http_targets"] == [{**target, "target_id": "tracker", "token_headers": {}}]
        rejected = await client.call_tool(APPLY, setup_request(arguments), raise_on_error=False)
        assert _failure(rejected)["operation_state"] == "not_started"
        arguments["configuration"]["http_targets"][0]["authentication_type"] = "oauth2"
        prepared = await client.call_tool(APPLY, setup_request(arguments))
        assert tool_payload(prepared)["result"]["result"]["status"] == "waiting_for_user"


async def test_packaged_setup_links_to_workspace_and_ready_does_not_expose_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    source = ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",',
        'configuration={"type": "object", "additionalProperties": False,',
    )
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        saved = tool_payload(await client.call_tool(CREATE, {"source": source}))
        revision = {key: saved[key] for key in ("draft_id", "revision_id")}
        submission = await client.call_tool(SUBMIT, revision)
        submitted = tool_payload(submission)
        assert submitted["active_revision_id"] == submitted["revision_id"] == saved["revision_id"]
        assert submitted["eligible_target_ids"] == ["tracker"]
        text = next(block.text for block in submission.content if isinstance(block, TextContent))
        reference = {"connector_kind": "sdk", "connector_id": submitted["connector_id"]}
        inspect = {"request": {"operation": "read_connector_configuration", "connector": reference}}
        current = tool_payload(await client.call_tool(_INSPECT, inspect))["result"]["result"]["setup"]
        assert current["connector"] == reference
        assert current["active_revision_id"] == submitted["active_revision_id"]
        assert current["missing_target_ids"] == current["eligible_target_ids"] == ["tracker"]
        assert current["http_targets"] == submitted["http_targets"]
        assert current["http_targets"][0]["authentication"] == "unspecified"
        assert current["http_targets"][0]["scopes"] == []
        assert not current["configuration_saved"]
        assert [field["name"] for field in current["fields"]] == ["project"]
        assert f"Managed connector_id: {submitted['connector_id']}" in text
        assert f"Current active_revision_id: {submitted['active_revision_id']}" in text
        assert "Eligible target IDs: tracker" in text

        arguments = prepare_arguments(submitted["connector_id"], submitted["active_revision_id"])
        arguments["configuration"]["settings"] = {"project": "suggested-project"}
        prepared = await client.call_tool(APPLY, setup_request(arguments))
        assert tool_payload(prepared)["result"]["operation"] == "update_connector_configuration"
        pending = tool_payload(prepared)["result"]["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"] == f"http://127.0.0.1:3197/setup/{pending['setup_id']}"
        assert pending["review_url"] in repr(prepared.content)
        assert "do not poll continuously" in repr(prepared.content)
        retrieved = await client.call_tool(_INSPECT, {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}})
        assert tool_payload(retrieved)["result"] == {"operation": "recover_setup", "result": pending}
        target = arguments["configuration"]["http_targets"][0]
        normalized = {**arguments["configuration"], "http_targets": [{**target, "origin": "https://api.example.test"}]}
        repeat = await client.call_tool(APPLY, setup_request({**arguments, "configuration": normalized}))
        assert tool_payload(repeat) == tool_payload(prepared)

        await harness.set_enabled(False)
        other_kind = {**_downstream_arguments(), "idempotency_key": arguments["idempotency_key"]}
        conflict = await client.call_tool(APPLY, setup_request(other_kind), raise_on_error=False)
        assert _failure(conflict)["error"]["code"] == "connector_setup_idempotency_conflict"
        for tool, request in (
            (APPLY, setup_request(arguments)),
            (_INSPECT, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}}),
            (_INSPECT, {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}}),
        ):
            denied = await client.call_tool(tool, request, raise_on_error=False)
            assert _failure(denied)["error"]["code"] == "connector_setup_not_found"
            assert pending["review_url"] not in repr(denied)
        await harness.set_enabled(True)

        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        bindings = DatabaseSdkHttpAuthenticationStore(harness.database, ciphers.sdk_http, bearer_encryption_available=True)
        setup = create_sdk_setup(harness.database, bindings, clock=utc_now)
        managed_id = managed_id_from_permission_id(submitted["connector_id"])
        assert not (await bindings.read(managed_id)).configured
        corrected_origin = "https://corrected.example.test"
        assert "suggested-project" not in repr(prepared)
        assert "suggested-project" not in repr(harness.logs.invocation_records())

        async def check_runtime(connector_id: UUID, revision_id: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
            return ConnectorConfigurationCheckResult(valid=connector_id == managed_id and settings.values == {"project": "corrected-project"})

        await setup.approve(UUID(pending["setup_id"]), http_approvals({"tracker": BearerSdkHttp(
            origin=corrected_origin, authentication_type="bearer", bearer_token=_PRIVATE_SOURCE,
        )}), {"project": "corrected-project"}, check_runtime, guard=allow_commit)
        ready = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert tool_payload(ready)["result"]["operation"] == "read_setup"
        assert tool_payload(ready)["result"]["result"] == {key: value for key, value in pending.items() if key != "review_url"} | {"status": "ready"}
        assert "published or tested" in repr(ready.content)
        assert corrected_origin not in repr(ready)
        assert "corrected-project" not in repr(ready)
        assert _PRIVATE_SOURCE not in repr(ready)

        def reject_decryption(_cipher: AuthenticatedTextCipher, _ciphertext: str) -> str:
            pytest.fail("Submission must not decrypt credentials")

        with monkeypatch.context() as patch:
            patch.setattr(AuthenticatedTextCipher, "decrypt", reject_decryption)
            reread_submission = tool_payload(await client.call_tool(SUBMIT, revision))
        inspected = await client.call_tool(_INSPECT, inspect)
        saved_setup = tool_payload(inspected)["result"]["result"]["setup"]
        assert saved_setup["configuration_saved"]
        assert saved_setup["bound_target_ids"] == saved_setup["replaceable_target_ids"] == ["tracker"]
        assert saved_setup["missing_target_ids"] == saved_setup["eligible_target_ids"] == []
        assert all(value not in repr(inspected) for value in (corrected_origin, "corrected-project", _PRIVATE_SOURCE))
        await harness.set_enabled(False)
        assert tool_payload(await client.call_tool(_INSPECT, inspect))["result"]["result"]["setup"] == "not_available"
        await harness.set_enabled(True)
        assert reread_submission == {**submitted, "eligible_target_ids": []}
        monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: descriptor.marker)
        saved_target, = tool_payload(inspected)["result"]["result"]["targets"]
        removal = {"request": {
            "operation": "update_connector_configuration", "connector": reference,
            "delete_sdk_target_binding": {
                "target": saved_target["target"], "expected_active_revision_id": submitted["active_revision_id"],
                "expected_binding_version": saved_target["binding"]["version"],
            },
        }}
        handoff = tool_payload(await client.call_tool(APPLY, removal))["result"]
        assert handoff["operation"] == "update_connector_configuration"
        identifier = handoff["result"]["interaction_id"]
        assert handoff["result"]["review_url"] == f"http://127.0.0.1:3197/api/admin/action-reviews/{identifier}/review"
        assert tool_payload(await client.call_tool(APPLY, removal))["result"] == handoff
        await create_action_reviews(harness.database, registry=DEFAULT_TARGET_REGISTRY).decide_gui(
            UUID(identifier), ReviewActor(subject="reviewer", issuer="example"), ReviewDecision.APPROVE,
            operation="delete_sdk_target_binding",
        )
        attention = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert tool_payload(attention)["result"]["result"]["status"] == "needs_attention"
        assert tool_payload(attention)["result"]["result"]["reason"] == "binding_changed"
        assert "Never replace a binding without explicit user intent" in repr(attention.content)
        assert corrected_origin not in repr(attention)
        private_logs = [record for record in harness.logs.invocation_records() if record.attributes.get("mcp.tool.name") in {APPLY, _INSPECT}]
        assert private_logs
        for forbidden in (identifier, pending["review_url"], pending["setup_id"], target["origin"], arguments["idempotency_key"], CLIENT_ID, _PRIVATE_SOURCE):
            assert forbidden not in repr(private_logs)
        receipt = await client.call_tool(_INSPECT, {"request": {"operation": "read_interaction", "interaction_id": identifier}})
        review = tool_payload(receipt)["result"]["result"]
        assert review["operation"] == "delete_sdk_target_binding" and review["status"] == "completed"
        assert review["receipt"] == {"connector": reference, "target": saved_target["target"], "deleted": True}


async def test_packaged_setup_unreadable_switch_is_not_a_missing_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async def unavailable(_store: DatabaseSystemSettingsStore) -> Never:
        raise SettingsStorageUnavailable()

    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        monkeypatch.setattr(DatabaseSystemSettingsStore, "read", unavailable)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _ADMIN_TOOLS <= tools.keys()
        assert "http_targets" not in repr(tools[APPLY])
        prepared = await client.call_tool(APPLY, setup_request(_downstream_arguments()))
        read = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": tool_payload(prepared)["result"]["result"]["setup_id"]}})
        assert tool_payload(read)["result"]["result"] == tool_payload(prepared)["result"]["result"]
        result = await client.call_tool(_INSPECT, {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}, raise_on_error=False)
        assert _failure(result)["error"]["code"] == "connector_setup_unavailable"


async def _assert_admin_without_setup(client: Client) -> None:
    tools = {tool.name: tool for tool in await client.list_tools()}
    assert _ADMIN_TOOLS <= tools.keys()
    assert _NAMES.isdisjoint(tools)
    inspections = _request_operations(tools[_INSPECT].input_schema)
    changes = _request_operations(tools[APPLY].input_schema)
    assert "read_group_grants" in inspections and "read_group_permissions" not in inspections
    assert "patch_group_grant" in changes and "update_group_permissions" not in changes
    assert _SETUP_INSPECTIONS.isdisjoint(inspections)
    assert {"prepare_connector_setup", "check_connector_setup"}.isdisjoint(changes)
    assert "proposal" not in repr(changes["update_connector_configuration"])


async def test_packaged_setup_hides_sdk_operations_and_returns_same_denial_as_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, settings):
        key_query = {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}
        missing = _failure(await client.call_tool(_INSPECT, key_query, raise_on_error=False))
        assert missing["error"]["code"] == "connector_setup_not_found"

        async with harness.connect(settings.mcp.test_bearer_token) as bundled:
            await _assert_admin_without_setup(bundled)
            assert _failure(await bundled.call_tool(_INSPECT, key_query, raise_on_error=False)) == missing
            denied = await bundled.call_tool(APPLY, setup_request(_downstream_arguments()), raise_on_error=False)
            assert _failure(denied) == missing

        await harness.set_enabled(False)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert _ADMIN_TOOLS <= tools.keys()
        assert _NAMES.isdisjoint(tools)
        assert "http_targets" not in repr(tools[APPLY])
        output = Draft202012Validator(tools[_INSPECT].output_schema)
        setup = {"setup_id": str(uuid4()), "expires_at": "2030-01-01T00:00:00Z"}
        attention = {**setup, "status": "needs_attention", "next_action": "Inspect configuration."}
        for operation in ("read_setup", "recover_setup"):
            assert output.is_valid({"result": {"operation": operation, "result": {**setup, "status": "ready"}}})
            assert output.is_valid({"result": {"operation": operation, "result": {**attention, "reason": "expired"}}})
            assert not output.is_valid({"result": {"operation": operation, "result": {**attention, "reason": "binding_changed"}}})
        schema = tools[APPLY].input_schema
        assert set(_proposal_operations(schema)) == {"create", "configure"}
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        assert validator.is_valid(setup_request(_downstream_arguments()))
        assert not validator.is_valid(setup_request(prepare_arguments(sdk_permission_id(uuid4()), str(uuid4()))))
        assert _failure(await client.call_tool(_INSPECT, key_query, raise_on_error=False)) == missing


@pytest.mark.parametrize("foreign_token", ["scoped_local_admin", "different_local_subject", "different_local_issuer"])
async def test_packaged_setup_rejects_scoped_or_different_administrator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, foreign_token: str,
) -> None:
    original = SingleTestUserOAuthProvider.verify_token

    async def verify(provider: SingleTestUserOAuthProvider, bearer: str) -> AccessToken:
        lookup = LOCAL_OAUTH_TOKEN if bearer == foreign_token else bearer
        verified = await original(provider, lookup)
        assert verified is not None
        if bearer != foreign_token:
            return verified
        verified = verified.model_copy(update={"token": bearer})
        if bearer == "different_local_issuer":
            return verified.model_copy(update={"claims": {**verified.claims, "iss": "https://other.example"}})
        if bearer == "different_local_subject":
            return verified.model_copy(update={"claims": {**verified.claims, "sub": "other-local-user"}})
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=OneMcpGroup(kind="one", group_id="engineering"))

    monkeypatch.setattr(SingleTestUserOAuthProvider, "verify_token", verify)
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        key_query = {"request": {"operation": "recover_setup", "idempotency_key": str(uuid4())}}
        missing = _failure(await client.call_tool(_INSPECT, key_query, raise_on_error=False))
        async with harness.connect(foreign_token) as denied:
            if foreign_token == "scoped_local_admin":
                assert _ADMIN_TOOLS.isdisjoint(tool.name for tool in await denied.list_tools())
                assert (await denied.call_tool(_INSPECT, key_query, raise_on_error=False)).is_error
            else:
                await _assert_admin_without_setup(denied)
                assert _failure(await denied.call_tool(_INSPECT, key_query, raise_on_error=False)) == missing
            rejected = await denied.call_tool(APPLY, {"request": {
                "operation": "check_connector_setup", "expected_revision": "opaque",
                "connector": {"connector_kind": "downstream_mcp", "connector_id": "undisclosed"},
            }}, raise_on_error=False)
            assert rejected.is_error and "undisclosed" not in repr(rejected)


async def test_downstream_handoff_recovers_without_sdk_authoring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await harness.set_enabled(False)
        arguments = _downstream_arguments()
        prepared = await client.call_tool(APPLY, setup_request(arguments))
        assert tool_payload(prepared)["result"]["operation"] == "prepare_connector_setup"
        pending = tool_payload(prepared)["result"]["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"] == f"http://127.0.0.1:3197/setup/mcp/{pending['setup_id']}"
        assert pending["review_url"] in repr(prepared.content)
        assert "do not poll continuously" in repr(prepared.content)
        repeat = await client.call_tool(APPLY, setup_request(arguments))
        assert tool_payload(repeat) == tool_payload(prepared)
        renamed = {**arguments["configuration"], "display_name": "Other"}
        changed = await client.call_tool(APPLY, setup_request({**arguments, "configuration": renamed}), raise_on_error=False)
        assert _failure(changed)["error"]["code"] == "connector_setup_idempotency_conflict"
        for query in (
            {"operation": "read_setup", "setup_id": pending["setup_id"]},
            {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]},
        ):
            read = await client.call_tool(_INSPECT, {"request": query})
            assert tool_payload(read)["result"] == {"operation": query["operation"], "result": pending}
        logs = repr(harness.logs.invocation_records())
        for private in (*arguments["configuration"].values(), arguments["idempotency_key"], pending["setup_id"]):
            assert private not in logs
            assert private not in repr(changed)


@pytest.mark.parametrize("enabled", [False, True])
async def test_downstream_create_prefills_only_known_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path, enabled=enabled) as (harness, client, _):
        tool = next(tool for tool in await client.list_tools() if tool.name == APPLY)
        service = DownstreamSetupService(harness.database, clock=utc_now)
        for configuration in (
            {}, {"display_name": "Tracker"}, {"authentication": {"auth_type": "none"}},
            {"authentication": {"auth_type": "static_bearer", "header_type": "custom"}},
        ):
            arguments = setup_request({**_downstream_arguments(), "configuration": configuration})
            assert Draft202012Validator(tool.input_schema).is_valid(arguments)
            result = tool_payload(await client.call_tool(APPLY, arguments))
            assert Draft202012Validator(tool.output_schema).is_valid(result)
            review = await service.browser_review(UUID(result["result"]["result"]["setup_id"]))
            assert isinstance(review, PendingDownstreamSetup)
            assert review.endpoint_url == ""
            assert review.display_name == configuration.get("display_name", "")
            expected = configuration.get("authentication", {"auth_type": "unspecified"})
            assert expected.items() <= review.authentication.model_dump().items()


@pytest.mark.parametrize("enabled", [False, True])
async def test_downstream_configure_reviews_explicit_changes_and_closes_on_concurrent_edit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path, enabled=enabled) as (harness, client, _):
        tools = {tool.name: tool for tool in await client.list_tools()}
        definitions = ConnectorDefinitionStoreService(harness.database, CONNECTOR_DEFINITION_TABLE)
        definition = StaticBearerConnectorDefinition(
            connector_id="tracker", display_name="Private name", tool_name_prefix="private_prefix",
            endpoint_url="https://private.example.test/mcp", public_path=PROXY_PATH,
            header_type="custom", custom_header_name="X-Private-Header",
        )
        await definitions.save(SaveConnectorDefinition(definition=definition))
        reference = {"connector_kind": "downstream_mcp", "connector_id": "tracker"}
        inspected = await client.call_tool(_INSPECT, {"request": {"operation": "read_connector_configuration", "connector": reference}})
        assert "private" not in repr(inspected).lower()
        metadata = tool_payload(inspected)["result"]["result"]["setup"]
        assert metadata["header_type"] == "custom"
        assert metadata["credential_actions"] == ["preserve", "replace", "remove"]
        service = DownstreamSetupService(harness.database, clock=utc_now)
        base = {"operation": "configure", "connector": reference, "expected_revision": metadata["revision"]}
        for configuration in (
            {"display_name": "Renamed"},
            {"credential_action": "replace", "authentication": {"auth_type": "static_bearer", "header_type": "basic"}},
            {"credential_action": "remove", "authentication": {"auth_type": "none"}},
        ):
            arguments = setup_request({**base, "idempotency_key": str(uuid4()), "configuration": configuration})
            assert Draft202012Validator(tools[APPLY].input_schema).is_valid(arguments)
            prepared = tool_payload(await client.call_tool(APPLY, arguments))
            assert Draft202012Validator(tools[APPLY].output_schema).is_valid(prepared)
            setup_id = prepared["result"]["result"]["setup_id"]
            review = await service.browser_review(UUID(setup_id))
            assert isinstance(review, PendingDownstreamSetup)
            assert review.connector_id == "tracker" and review.endpoint_url == definition.endpoint_url
            assert review.credential_action == configuration.get("credential_action", "preserve")
        await definitions.save(SaveConnectorDefinition(definition=definition.model_copy(update={"display_name": "Changed"})))
        read = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": setup_id}})
        assert Draft202012Validator(tools[_INSPECT].output_schema).is_valid(tool_payload(read))
        assert tool_payload(read)["result"]["result"]["reason"] == "configuration_changed"
        assert "review_url" not in tool_payload(read)["result"]["result"]


@pytest.mark.parametrize("mode", ["shared", "personal"])
async def test_downstream_oauth_restricts_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: Literal["shared", "personal"],
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await ConnectorDefinitionStoreService(harness.database, CONNECTOR_DEFINITION_TABLE).save(
            SaveConnectorDefinition(definition=OAuthConnectorDefinition(
                connector_id="tracker", display_name="Tracker", tool_name_prefix="tracker", authorization_mode=mode,
                endpoint_url="https://tracker.example.test/mcp", public_path=PROXY_PATH,
            )),
        )
        reference = {"connector_kind": "downstream_mcp", "connector_id": "tracker"}
        inspected = tool_payload(await client.call_tool(_INSPECT, {"request": {
            "operation": "read_connector_configuration", "connector": reference,
        }}))["result"]["result"]["setup"]
        assert inspected["credential_actions"] == (["preserve"] if mode == "shared" else [])
        assert ("personal_oauth" in inspected) == (mode == "personal")
        for configuration in ({"display_name": "Renamed"}, {"credential_action": "remove", "authentication": {"auth_type": "none"}}):
            result = await client.call_tool(APPLY, setup_request({
                "operation": "configure", "connector": reference, "expected_revision": inspected["revision"],
                "idempotency_key": str(uuid4()), "configuration": configuration,
            }), raise_on_error=False)
            assert result.is_error == (mode == "personal" or "credential_action" in configuration)


async def test_downstream_configure_rejects_mismatched_actions_before_preparation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        base = {
            "operation": "configure", "connector": {"connector_kind": "downstream_mcp", "connector_id": "tracker"},
            "expected_revision": "a" * 64, "idempotency_key": str(uuid4()), "configuration": {},
        }
        static = {"auth_type": "static_bearer"}
        for overrides in (
            {"expected_revision": "A" * 64}, {"expected_revision": str(uuid4())},
            {"configuration": {"authentication": static}},
            {"configuration": {"credential_action": "preserve", "authentication": {"auth_type": "none"}}},
            {"configuration": {"credential_action": "remove", "authentication": static}},
            {"configuration": {"credential_action": "replace", "authentication": {**static, "header_type": "custom"}}},
            {"configuration": {"credential_action": "replace", "authentication": {**static, "token": _PRIVATE_SOURCE}}},
        ):
            result = await client.call_tool(APPLY, setup_request({**base, **overrides}), raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _PRIVATE_SOURCE not in repr(result)


async def test_downstream_setup_rejects_invalid_auth_and_secrets_privately(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        tools = {tool.name: tool for tool in await client.list_tools()}
        validator = Draft202012Validator(tools[APPLY].input_schema, format_checker=FormatChecker())
        for fields in (
            {"authentication_type": "none"}, {"authorization_mode": "shared"}, {"bearer_token": _PRIVATE_SOURCE},
            {"authentication": {"auth_type": "static_bearer", "token": _PRIVATE_SOURCE}},
            {"authentication": {"auth_type": "none", "authorization_mode": "personal"}},
            {"authentication": {"auth_type": "oauth", "authorization_mode": "shared"}},
            {"authentication": {"auth_type": "oauth"}}, {"credential_action": "remove"},
            {"endpoint_url": f"https://example.test/mcp?token={_PRIVATE_SOURCE}"}, {"display_name": ""},
            {"capability_description": ""}, {"capability_description": "x" * 301},
            {"tool_name_prefix": "not valid"}, {"public_path": "https://example.test/other"},
            {"public_path": "/mcp/proxies/oauth"}, {"public_path": "/mcp/proxies/-invalid"},
        ):
            request = _downstream_arguments()
            request["configuration"].update(fields)
            arguments = setup_request(request)
            assert not validator.is_valid(arguments)
            result = await client.call_tool(APPLY, arguments, raise_on_error=False)
            assert _failure(result)["error"]["code"] == "invalid_arguments"
            assert _failure(result)["operation_state"] == "not_started"
            assert _PRIVATE_SOURCE not in repr(result)
        assert _PRIVATE_SOURCE not in repr(harness.logs.invocation_records())


@pytest.mark.parametrize("mode", ["shared", "personal"])
async def test_generic_downstream_status_preserves_registration_without_live_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: Literal["shared", "personal"],
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        await harness.set_enabled(False)
        tools = {tool.name: tool for tool in await client.list_tools()}
        arguments = setup_request(_downstream_arguments())
        pending = tool_payload(await client.call_tool(APPLY, arguments))["result"]["result"]
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(
                session, UUID(pending["setup_id"]), "tracker", mode,
                installation_id=str(uuid4()) if mode == "personal" else "",
                saved_policy_revision="saved" if mode == "personal" else "",
            )
        read = await client.call_tool(_INSPECT, {"request": {"operation": "read_setup", "setup_id": pending["setup_id"]}})
        assert Draft202012Validator(tools[_INSPECT].output_schema).is_valid(tool_payload(read))
        result = tool_payload(read)["result"]["result"]
        assert result["status"] == "registered"
        assert result["connector_id"] == "tracker" and result["authorization_mode"] == mode
        if mode == "personal":
            assert result["personal_oauth"] == {"observation": "unavailable", "next_action": "inspect_again"}
            assert result["saved_policy_revision"] == "saved"
        assert "review_url" not in result
        assert "does not confirm OAuth completion, account connection, discovery or publication" in repr(read.content)
        assert tool_payload(await client.call_tool(APPLY, arguments))["result"]["result"] == result


async def test_deleted_downstream_setup_does_not_offer_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        arguments = _downstream_arguments()
        pending = tool_payload(await client.call_tool(APPLY, setup_request(arguments)))["result"]["result"]
        async with harness.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_setup_in_session(session, UUID(pending["setup_id"]), "tracker", "shared")
            await close_deleted_setups_in_session(session, "tracker")
        read = await client.call_tool(_INSPECT, {"request": {"operation": "recover_setup", "idempotency_key": arguments["idempotency_key"]}})
        result = tool_payload(read)["result"]["result"]
        assert result["status"] == "needs_attention" and result["reason"] == "deleted"
        assert "review_url" not in result
        assert result["next_action"] in repr(read.content)


async def test_packaged_setup_uncertain_prepare_requires_status_read_before_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async def unconfirmed(_setup: SdkSetupService, _command: PrepareSetup) -> SetupResult:
        return SetupFailure("write_unconfirmed")

    monkeypatch.setattr(SdkSetupService, "prepare", unconfirmed)
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        arguments = setup_request(prepare_arguments(sdk_permission_id(uuid4()), str(uuid4())))
        result = await client.call_tool(APPLY, arguments, raise_on_error=False)
    failure = _failure(result)
    assert failure["operation_state"] == "unknown"
    assert failure["recovery"]["retry"] == "inspect_before_retry"
    assert "using the original idempotency_key first" in repr(result.content)
    assert "less than 15 minutes" in repr(result.content)
    assert "Never retry while the read outcome is unknown" in repr(result.content)
