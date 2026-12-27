from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
import json
from typing import Any
from unittest.mock import AsyncMock

import httpx2
import jwt
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from jsonschema import Draft202012Validator
from mcp.types import Tool
from starlette.applications import Starlette

from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder, RecordingAuditSink, RecordingMetricsServerFactory
from tests.support.connector_plugins import TestConnectorPlugin
from tests.support.portable_revision_application import AUTHOR, BASELINE_SOURCE, RevisionApplyScenario, RevisionTestRuntime
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt
from umbod.config import AppConfig
from umbod.core.administrator.connector_configuration.service import AdministratorConnectorConfigurationService
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.mcp_registry import McpRegistry, RegistryEndpoint, RegistryPage, RegistrySearch, RegistryServer, RegistryUnavailable
from tests.support.explicit_group_grants import register_group_instance
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.logging import create_application_failure_signal
from umbod.core.tool_exposure import BuiltinProvider, Exposure, ProviderExposure
from umbod.hosting.servers.administrator import build_administrator_app, build_administrator_mcp
from umbod.mcp.portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES
from umbod.mcp.tools import ObservedFunctionTool
from umbod.mcp.logging import McpAuditRecorder
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.messaging import RuntimeProjectionHealth
from umbod.mcp.runtime_options import ConnectorRuntimeOptions, resolve_connector_runtime
from umbod.mcp.telemetry import McpTelemetryDependencies

ADMIN_TOOLS = {"admin_discover", "admin_inspect", "admin_apply"}
CONNECTOR = {"connector_kind": "native", "connector_id": "existing"}
INSPECT_MISSING = {
    "operation": "read_connector_configuration",
    "connector": {"connector_kind": "native", "connector_id": "missing"},
}
NAMESPACE_ID = "894ab745-8260-49c4-9e73-cb35dab8e639"


def update_connector(operations: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "operation": "update_connector_configuration",
        "connector": CONNECTOR,
        "desired_state": {"operations": operations},
    }


def policy_operation(kind: str) -> dict[str, Any]:
    return {
        "operation": "set_capability_invocation_policy", "capability_kind": kind,
        "capability_key": "lookup", "mode": "ask", "expected_revision": 0,
    }


def application_settings(*, administrator: bool = True, enabled: bool = True) -> AppConfig:
    token = jwt.encode(
        {'sub': 'caller', 'email': 'caller@example.test', 'groups': ['administrators'] if administrator else ['engineering']},
        key='', algorithm='none',
    )
    return AppConfig(
        connector_store={'type': 'inmemory'},
        mcp={'auth_mode': 'single_test_user', 'test_bearer_token': token, 'metrics_enabled': True},
        mcp_administrator={'hosting': 'separate', 'base_url': 'https://administrator.example.test'},
        endpoints={'mcp_base_url': 'http://public.example.test'},
        admin_authentication={'membership_claim': 'groups', 'required_membership': 'administrators', 'simulated_admin': administrator},
        feature_toggles={'mcp_administrator_enabled': enabled},
        connector_security={'configuration_secret': 'test-administrator-configuration-secret'},
    )


@pytest.fixture
def telemetry() -> McpTelemetryDependencies:
    return _new_telemetry()


def _new_telemetry() -> McpTelemetryDependencies:
    failures = create_application_failure_signal()
    return McpTelemetryDependencies(
        audit_recorder=McpAuditRecorder(RecordingAuditSink(), 'administrator', failures),
        metrics_recorder=RecordingApplicationMetricsRecorder(),
        invocation_log_sink=InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter()),
        metrics_server_factory=RecordingMetricsServerFactory(),
        application_failures=failures,
    )


@asynccontextmanager
async def application(
    settings: AppConfig, telemetry: McpTelemetryDependencies, *,
    provision: Callable[[Database], Awaitable[None]] | None = None,
    provision_before_readiness: Callable[[Database], Awaitable[None]] | None = None,
    registrations: Sequence[Mapping[str, object]] = (),
    shared_persistence: PersistenceRuntime | None = None,
) -> AsyncIterator[Starlette]:
    persistence = shared_persistence if shared_persistence is not None else ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        if provision_before_readiness is not None:
            await provision_before_readiness(persistence.database)
        runtime = await resolve_connector_runtime(settings, ConnectorRuntimeOptions(connector_registrations=list(registrations)), persistence)
        if provision is not None:
            await persistence.readiness.ensure_ready()
            await provision(persistence.database)
        app = await build_administrator_app(settings, runtime, persistence, telemetry=telemetry, api_base_url="")
        async with app.router.lifespan_context(app):
            yield app
        await persistence.readiness.ensure_ready()
    finally:
        if shared_persistence is None:
            await persistence.shutdown()


@pytest.mark.asyncio
async def test_admin_server_registers_distinct_tool_owners(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    persistence = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        runtime = await resolve_connector_runtime(settings, ConnectorRuntimeOptions(connector_registrations=[]), persistence)
        server = await build_administrator_mcp(settings, runtime, persistence, telemetry=telemetry)
        tools = await server.local_provider.list_tools()
        owners = {tool.name: tool.owner for tool in tools if isinstance(tool, ObservedFunctionTool)}
        assert owners == {
            **dict.fromkeys(ADMIN_TOOLS, BuiltinProvider.ADMINISTRATOR),
            **dict.fromkeys(PORTABLE_DRAFT_TOOL_NAMES, BuiltinProvider.PORTABLE_AUTHORING),
            "connector_setup_action": "infrastructure",
        }
    finally:
        await persistence.shutdown()


def transport(app: Starlette, token: str) -> StreamableHttpTransport:
    def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    return StreamableHttpTransport(
        'https://administrator.example.test/mcp', headers={'Authorization': f'Bearer {token}'},
        httpx_client_factory=create_http_client,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("direct_only", [True, False])
async def test_native_exposure_respects_uploaded_file_constraints(
    telemetry: McpTelemetryDependencies, direct_only: bool,
) -> None:
    settings = application_settings()
    settings = settings.model_copy(update={
        "mcp": settings.mcp.model_copy(update={"tool_exposure_default_mode": "deferred"}),
    })
    registration = {**TestConnectorPlugin.registration(), "requires_direct_tools": direct_only}
    connector = {"connector_kind": "native", "connector_id": "test"}
    inspect = {"request": {"operation": "read_connector_configuration", "connector": connector}}
    mode = "direct" if direct_only else "deferred"
    policy = {"mode": mode, "groups": {"team": {"mode": "code_mode"}}}
    change = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}

    async def provision(database: Database) -> None:
        await register_group_instance(database, "team")
        await seed_provider_exposure(database, {
            "internal:administrator": ProviderExposure(groups={"administrators": Exposure(mode="direct")}),
        })

    async with application(settings, telemetry, registrations=[registration], provision=provision) as app, Client(
        transport(app, settings.mcp.test_bearer_token)
    ) as client:
        before = (await client.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
        assert before["exposure"] == {"revision": 0, "policy": {"mode": mode, "groups": {}}}
        updated = await client.call_tool("admin_apply", {"request": {
            **update_connector([change]), "connector": connector,
        }}, raise_on_error=False)
        after = (await client.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
        if direct_only:
            assert updated.is_error
            assert updated.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "direct_tools_required"
            assert after == before
        else:
            assert after == {
                **updated.structured_content["result"]["result"], "setup": before["setup"],
                "publication_state": "unpublished", "can_publish": False, "diagnostic": "not_configured",
            } == {
                **before, "exposure": {"revision": 1, "policy": policy},
            }


@pytest.mark.asyncio
async def test_inventory_reports_a_safe_retry_when_portable_catalog_is_unavailable(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "umbod.mcp.administrator.composition.DatabaseManagedConnectorCatalogStore.list_connectors",
        AsyncMock(side_effect=ManagedCatalogUnavailable("private database detail")),
    )
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        failed = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}}, raise_on_error=False)
        assert failed.is_error and "private database detail" not in repr(failed)
        guidance = failed.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["error"]["code"] == "portable_catalog_unavailable"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "description, valid",
    [
        ("  Find records\t", True), ("x" * 300, True),
        ("x" * 301, False), (" " + "x" * 300, False), ("   ", False),
        ("a\tb", False), ("a\nb", False), ("a\x80b", False),
    ],
    ids=["trimmed", "at-limit", "over-limit", "over-limit-before-trimming", "blank", "tab", "newline", "c1-control"],
)
async def test_portable_description_changes_respect_published_validation_rules(
    telemetry: McpTelemetryDependencies, description: str, valid: bool,
) -> None:
    settings = application_settings()
    connector = {"connector_kind": "portable"}

    async def provision(database: Database) -> None:
        scenario = RevisionApplyScenario(database, RevisionTestRuntime())
        draft = await scenario.drafts.create(AUTHOR, BASELINE_SOURCE)
        receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)
        connector["connector_id"] = f"portable:{receipt.connector_id}"

    async with application(settings, telemetry, provision=provision) as app, Client(
        transport(app, settings.mcp.test_bearer_token)
    ) as client:
        inspect = {"request": {"operation": "read_connector_configuration", "connector": connector}}
        before = (await client.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
        change = {"operation": "set_capability_description", "description": description, "expected_revision": 0}
        result = await client.call_tool("admin_apply", {"request": {
            **update_connector([change]), "connector": connector,
        }}, raise_on_error=False)
        after = (await client.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
        if valid:
            assert not result.is_error
            assert after["capability_description"] == {
                "state": "overridden", "description": description.strip(), "revision": 1,
            }
        else:
            assert result.is_error
            assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "invalid_arguments"
            assert after == before


@pytest.mark.asyncio
async def test_dedicated_portable_actions_reject_missing_connectors_and_unsupported_patches(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    connector = {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}
    activation = {
        "operation": "set_capability_activation", "capability_kind": "tool",
        "capability_key": "lookup", "activation_status": "enabled",
    }
    policy = policy_operation("tool")
    description = {"operation": "set_capability_description", "description": "Find records", "expected_revision": 0}
    restore = {"operation": "use_system_capability_description", "expected_revision": 1}
    exposure = {"operation": "set_tool_exposure", "policy": {"mode": "direct", "groups": {}}, "expected_revision": 0}
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        schema = next(tool.input_schema for tool in await client.list_tools() if tool.name == "admin_apply")
        validator = Draft202012Validator(schema)
        for operations in ([policy], [restore], [activation, policy, description, exposure]):
            validator.validate({"request": {**update_connector(operations), "connector": connector}})
        for tool, request in (
            ("admin_inspect", {"operation": "read_connector_configuration", "connector": connector}),
            ("admin_apply", {**update_connector([policy]), "connector": connector}),
            ("admin_apply", {**update_connector([description]), "connector": connector}),
            ("admin_apply", {**update_connector([activation]), "connector": connector}),
            ("admin_apply", {"operation": "set_connector_publication", "connector": connector, "publication_state": "unpublished"}),
        ):
            rejected = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            assert rejected.is_error
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "portable_connector_not_found"
        for operations in ([description, restore], [exposure, exposure]):
            assert not validator.is_valid({"request": {**update_connector(operations), "connector": connector}})
        for operation in (
            policy_operation("prompt"), {**policy, "mode": "automatic"}, {**description, "description": "x" * 301},
            {"operation": "update_group_permissions", "group_id": "team", "connector_status": "enabled"},
            *({key: value for key, value in item.items() if key != "expected_revision"}
              for item in (policy, description, restore, exposure)),
        ):
            request = {**update_connector([activation, operation]), "connector": connector}
            assert not validator.is_valid({"request": request})
            rejected = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "invalid_arguments"
        for invalid in (
            {**update_connector([{**activation, "capability_kind": "prompt"}]), "connector": connector},
            {**update_connector([]), "connector": {**connector, "connector_id": NAMESPACE_ID}},
            {"operation": "set_portable_publication", "connector": connector, "publication_state": "published"},
            {"operation": "set_connector_publication", "connector": CONNECTOR, "publication_state": "toggle"},
            {"operation": "set_connector_publication", "connector": CONNECTOR, "publication_state": "published", "approved": True},
        ):
            assert not validator.is_valid({"request": invalid})
            assert (await client.call_tool("admin_apply", {"request": invalid}, raise_on_error=False)).is_error


@pytest.mark.asyncio
async def test_public_registry_search_uses_the_admin_contract_and_preserves_pagination(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = AsyncMock(spec=McpRegistry)
    page = RegistryPage(servers=(RegistryServer(
        name="dev.svelte/mcp", title="Svelte MCP", description="Svelte documentation", version="1.0",
        endpoints=(RegistryEndpoint(url="https://mcp.svelte.dev/mcp", required_headers=()),),
    ),), next_cursor="")
    registry.search.side_effect = [RegistryPage(servers=(), next_cursor="next+/="), page, RegistryUnavailable()]

    @asynccontextmanager
    async def open_registry() -> AsyncIterator[McpRegistry]:
        yield registry

    monkeypatch.setattr("umbod.mcp.administrator.composition.open_official_mcp_registry", open_registry)
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        request = {"operation": "search_mcp_registry", "term": "  svelte  "}
        for invalid in ({"term": " ab "}, {"limit": 0}, {"limit": 101}, {"cursor": "x" * 2049}, {"origin": "https://other.example"}):
            rejected = await client.call_tool("admin_discover", {"request": {**request, **invalid}}, raise_on_error=False)
            assert rejected.is_error
        registry.search.assert_not_awaited()
        first = await client.call_tool("admin_discover", {"request": request})
        assert first.structured_content["result"]["result"] == {"servers": [], "next_cursor": "next+/="}
        registry.search.assert_awaited_once_with(RegistrySearch(term="svelte"))
        second = await client.call_tool("admin_discover", {"request": {**request, "cursor": "next+/=", "limit": 10}})
        assert second.structured_content["result"] == {"operation": "search_mcp_registry", "result": page.model_dump(mode="json")}
        registry.search.assert_awaited_with(RegistrySearch(term="svelte", cursor="next+/=", limit=10))
        failed = await client.call_tool("admin_discover", {"request": request}, raise_on_error=False)
        assert failed.is_error
        guidance = failed.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["error"]["code"] == "mcp_registry_unavailable"
        assert guidance["operation_state"] == "unknown"
        assert guidance["recovery"]["retry"] == "inspect_before_retry"


@pytest.mark.asyncio
async def test_dedicated_application_exposes_only_administrator_tools(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        assert {tool.name for tool in await client.list_tools()} == ADMIN_TOOLS
        assert await client.list_resources() == []
        assert await client.list_resource_templates() == []
        assert await client.list_prompts() == []
        result = await client.call_tool("admin_inspect", {"request": INSPECT_MISSING}, raise_on_error=False)
        assert result.is_error
        assert 'computerlove.tech/umbod' in result.meta
    assert telemetry.metrics_recorder.protocol_requests
    assert telemetry.metrics_recorder.invocations
    assert telemetry.metrics_server_factory.servers == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["create_namespace", "update_namespace"])
async def test_unknown_namespace_group_preserves_mcp_guidance_and_state(
    operation: str, telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    settings = settings.model_copy(update={
        "oidc": settings.oidc.model_copy(update={"issuer_url": "https://issuer.example.test"}),
    })
    request: dict[str, Any] = {
        "operation": operation,
        "namespace": {"name": "Changed", "groups": [{"group_id": "unregistered", "access": "read"}]},
    }
    expected_namespaces = []
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        if operation == "update_namespace":
            created = await client.call_tool("admin_apply", {"request": {
                "operation": "create_namespace", "namespace": {"name": "Shared", "groups": []},
            }})
            original = created.structured_content["result"]["result"]
            expected_namespaces.append(original)
            request["namespace_id"] = original["id"]
            request["namespace"]["expected_revision"] = original["revision"]
        result = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        listed = await client.call_tool("admin_discover", {"request": {"operation": "list_namespaces"}})

    assert result.is_error
    guidance = result.meta["computerlove.tech/umbod"]["guidance"]
    assert guidance["error"] == {
        "code": "namespace_invalid",
        "message": "Check the namespace name and registered group assignments.",
        "issues": [],
    }
    assert guidance["operation_state"] == "unknown"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    assert listed.structured_content["result"]["result"] == expected_namespaces


@pytest.mark.asyncio
@pytest.mark.parametrize('administrator,enabled', [(False, True), (True, False)])
async def test_unavailable_administrator_tools_cannot_be_called(
    administrator: bool, enabled: bool, telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = application_settings(administrator=administrator, enabled=enabled)
    administration = AsyncMock()
    monkeypatch.setattr("umbod.mcp.administrator.composition.create_managed_portable_administration", administration)
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        assert await client.list_tools() == []
        portable = {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}
        for tool, request in (
            ("admin_discover", {"operation": "search_observed_groups"}),
            ("admin_inspect", {"operation": "read_provider_group_mappings"}),
            ("admin_apply", {"operation": "update_provider_group_mappings", "change": {
                "operation": "set", "expected_revision": "a" * 64, "mappings": [],
            }}),
            ("admin_inspect", INSPECT_MISSING),
            ("admin_inspect", {**INSPECT_MISSING, "connector": portable}),
            ("admin_apply", {**update_connector([policy_operation("tool")]), "connector": portable}),
        ):
            assert (await client.call_tool(tool, {"request": request}, raise_on_error=False)).is_error
        administration.assert_not_awaited()


async def _discover_descriptors() -> tuple[str, ...]:
    settings = application_settings()
    async with application(settings, _new_telemetry()) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        tools = await client.list_tools()
    return tuple(tool.model_dump_json(by_alias=True) for tool in tools)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def descriptor_snapshot(reuse_tool_schemas: bool) -> tuple[str, ...] | None:
    return await _discover_descriptors() if reuse_tool_schemas else None


@pytest_asyncio.fixture
async def descriptors(descriptor_snapshot: tuple[str, ...] | None) -> dict[str, Tool]:
    snapshot = descriptor_snapshot if descriptor_snapshot is not None else await _discover_descriptors()
    tools = (Tool.model_validate_json(data) for data in snapshot)
    return {tool.name: tool for tool in tools}


@pytest.mark.parametrize(
    "tool_name, valid_requests",
    [
        ("admin_discover", (
            {"operation": "list_connectors"},
            {"operation": "list_groups"},
            {"operation": "search_observed_groups"},
            {"operation": "search_observed_groups", "query": "Team", "limit": 1},
            {"operation": "list_permission_targets"},
            {"operation": "list_github_app_connections"},
            {"operation": "list_skill_source_types"},
            {"operation": "list_skill_sources", "offset": 0, "limit": 1},
            {"operation": "list_published_skills"},
            {"operation": "list_published_skills", "group_id": "ops", "query": "check", "limit": 1, "source_id": NAMESPACE_ID},
            {"operation": "search_users", "query": "Ada", "limit": 1},
            {"operation": "search_mcp_registry", "term": "svelte", "limit": 5, "cursor": "next"},
            {"operation": "list_namespaces"},
        )),
        ("admin_inspect", (
            {"operation": "inspect_new", "connector_kind": "downstream_mcp"},
            {"operation": "check_connector_connectivity", "connector": {"connector_kind": "downstream_mcp", "connector_id": "operations"}},
            {"operation": "read_connector_authentication_status", "connector": {"connector_kind": "downstream_mcp", "connector_id": "operations"}},
            {"operation": "read_setup", "setup_id": NAMESPACE_ID},
            {"operation": "read_interaction", "interaction_id": NAMESPACE_ID},
            {"operation": "recover_setup", "idempotency_key": NAMESPACE_ID},
            {"operation": "read_connector_configuration", "connector": CONNECTOR},
            {"operation": "read_internal_tool_exposure", "provider": "filesystem"},
            {"operation": "read_connector_configuration", "connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}},
            {"operation": "read_portable_revision_status", "connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}},
            {"operation": "read_personal_tools", "connector_id": "personal"},
            {"operation": "read_group_permissions", "group_id": " Team "},
            {"operation": "read_group_grants", "group_id": " Team "},
            {"operation": "read_provider_group_mappings"},
            {"operation": "validate_skill_source", "source": {
                "type": "github", "name": "Skills", "config": {
                    "repository_url": "https://github.com/example/skills", "ref": "main", "directory": ".", "access": {"type": "public"},
                },
            }},
            {"operation": "read_skill_source", "source_id": NAMESPACE_ID},
            {"operation": "read_skill_source_setup", "setup_id": NAMESPACE_ID},
            {"operation": "read_skill_source_setup", "idempotency_key": NAMESPACE_ID},
        )),
        ("admin_apply", (
            {"operation": "publish_skill_source", "source_id": NAMESPACE_ID, "candidate_id": NAMESPACE_ID},
            {"operation": "delete_skill_source", "source_id": NAMESPACE_ID, "expected_configuration_version": 1},
            {"operation": "preview_skill_source", "source_id": NAMESPACE_ID, "expected_configuration_version": 1},
            {"operation": "prepare_skill_source_setup", "idempotency_key": NAMESPACE_ID, "proposal": {
                "action": "create", "source": {
                    "type": "github", "name": "Skills", "config": {
                        "repository_url": "https://github.com/example/skills", "ref": "main", "directory": ".", "access": {"type": "public"},
                    },
                },
            }},
            {"operation": "prepare_connector_setup", "proposal": {
                "operation": "create", "connector": {"connector_kind": "downstream_mcp"},
                "configuration": {}, "idempotency_key": NAMESPACE_ID,
            }},
            {"operation": "check_connector_setup", "connector": {"connector_kind": "downstream_mcp", "connector_id": "operations"},
             "expected_revision": "evidence"},
            {"operation": "refresh_connector_discovery", "connector": {"connector_kind": "downstream_mcp", "connector_id": "operations"}},
            {"operation": "set_connector_publication", "connector": CONNECTOR, "publication_state": "unpublished"},
            {"operation": "set_connector_publication", "connector": {
                "connector_kind": "downstream_mcp", "connector_id": "operations",
            }, "publication_state": "published"},
            {"operation": "set_connector_publication", "connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}, "publication_state": "published"},
            {"operation": "update_connector_configuration", "connector": CONNECTOR, "desired_state": {}},
            {"operation": "update_connector_configuration", "connector": {
                "connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}",
            }, "desired_state": {"operations": [{
                "operation": "set_tool_exposure", "expected_revision": 0,
                "policy": {"mode": "deferred", "groups": {"team": {"mode": "code_mode"}}},
            }]}},
            {"operation": "update_internal_tool_exposure", "provider": "agent-behaviour", "expected_revision": 0,
             "policy": {"mode": "code_mode", "groups": {}}},
            {"operation": "update_personal_tools", "connector_id": "personal", "expected_revision": "unconfigured",
             "operations": [{"capability_key": "lookup", "fingerprint": "a" * 64, "activation_status": "enabled"}]},
            {"operation": "update_group_permissions", "group_id": "engineering", "connectors": [
                {"connector_id": "existing", "permission_status": "enabled"},
            ]},
            {"operation": "create_group", "group_id": "ops", "label": "Operations", "description": "Read-only operational insight"},
            {"operation": "update_group", "group_id": "ops", "label": "Operations", "description": "", "expected_revision": 1},
            {"operation": "delete_group", "group_id": "ops", "expected_revision": 1},
            {"operation": "update_provider_group_mappings", "change": {
                "operation": "set", "expected_revision": "a" * 64, "mappings": [],
            }},
            {"operation": "update_provider_group_mappings", "change": {
                "operation": "edit", "expected_revision": "a" * 64,
                "add": [{"external_value": " Team ", "group_id": "ops"}],
            }},
            {"operation": "update_provider_group_mappings", "reset": {
                "operation": "reset", "expected_revision": "a" * 64,
            }},
            {"operation": "patch_group_grant", "group_id": "ops", "instance_id": "a" * 32,
             "patch": {"operation": "grant", "resource": {"kind": "connector", "connector_id": "operations"}, "action": "access"}},
            {"operation": "update_connector_configuration", "connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"},
             "delete_portable_target_binding": {
                 "target": {"kind": "http", "target_id": "api"}, "expected_active_revision_id": NAMESPACE_ID, "expected_binding_version": NAMESPACE_ID,
             }},
            {"operation": "delete_namespace", "namespace_id": NAMESPACE_ID, "expected_revision": 1, "expected_root_revision": 2},
            {"operation": "delete_connector", "connector": {"connector_kind": "downstream_mcp", "connector_id": "operations"}},
            {"operation": "delete_connector", "connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}},
            {"operation": "create_namespace", "namespace": {"name": "Shared", "groups": []}},
            {"operation": "update_namespace", "namespace_id": NAMESPACE_ID,
             "namespace": {"name": "Shared", "groups": [], "expected_revision": 1}},
        )),
    ],
)
def test_tools_list_publishes_independently_usable_operation_branches(
    descriptors: dict[str, Tool], tool_name: str, valid_requests: tuple[dict[str, Any], ...],
) -> None:
    descriptor = descriptors[tool_name]
    schema = descriptor.input_schema
    validator = Draft202012Validator(schema)
    assert "request" in schema["required"]
    branches = _request_branches(schema)
    assert {branch["properties"]["operation"]["const"] for branch in branches} == {request["operation"] for request in valid_requests}
    for request in valid_requests:
        [branch] = [candidate for candidate in branches if Draft202012Validator(candidate).is_valid(request)]
        assert branch["type"] == "object"
        assert "operation" in branch["required"]
        Draft202012Validator(branch).validate(request)
        validator.validate({"request": request})
        assert not validator.is_valid({"request": {**request, "unexpected": True}})
        assert not validator.is_valid({"request": {**request, "operation": "unknown"}})
        for required in branch["required"]:
            assert not validator.is_valid({"request": {key: value for key, value in request.items() if key != required}})


@pytest.mark.parametrize("tool, operation", [
    ("admin_inspect", "check_connector_connectivity"),
    ("admin_inspect", "read_connector_authentication_status"),
    ("admin_apply", "refresh_connector_discovery"),
    ("admin_apply", "check_connector_setup"),
])
def test_downstream_operations_accept_only_saved_downstream_references(
    descriptors: dict[str, Tool], tool: str, operation: str,
) -> None:
    validator = Draft202012Validator(descriptors[tool].input_schema)
    connector = {"connector_kind": "downstream_mcp", "connector_id": "docs"}
    request = {"operation": operation, "connector": connector}
    if operation == "check_connector_setup":
        request["expected_revision"] = "evidence"
        for invalid_revision in (None, 42, "", "x" * 129):
            assert not validator.is_valid({"request": {**request, "expected_revision": invalid_revision}})
    validator.validate({"request": request})
    for invalid in (
        {"connector": CONNECTOR},
        {"connector": {"connector_kind": "portable", "connector_id": f"portable:{NAMESPACE_ID}"}},
        {"connector": {**connector, "connector_id": ""}},
        {"connector": {**connector, "endpoint_url": "https://other.example/mcp"}},
        {"endpoint_url": "https://other.example/mcp"}, {"headers": {}}, {"credential": "not-accepted"},
    ):
        assert not validator.is_valid({"request": {**request, **invalid}})


def _request_branches(schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        branch for operation in schema["properties"]["request"]["oneOf"]
        for branch in operation.get("oneOf", [operation])
    ]


def test_permission_patch_schema_keeps_grant_fields_visible_to_clients(descriptors: dict[str, Tool]) -> None:
    schema = descriptors["admin_apply"].input_schema
    patch = next(
        branch for branch in _request_branches(schema)
        if branch["properties"]["operation"]["const"] == "update_group_permissions"
    )
    assert "anyOf" not in patch
    assert set(patch["properties"]["capabilities"]["items"]["properties"]) == {"capability", "permission_status"}
    validator = Draft202012Validator(schema)
    empty = {"operation": "update_group_permissions", "group_id": "ops"}
    assert not validator.is_valid({"request": empty})
    assert not validator.is_valid({"request": {**empty, "connectors": [], "capabilities": []}})


def test_group_metadata_schema_describes_label_and_description_rules(descriptors: dict[str, Tool]) -> None:
    schema = descriptors["admin_apply"].input_schema
    for branch in _request_branches(schema):
        properties = branch["properties"]
        if properties["operation"]["const"] in {"create_group", "update_group"}:
            assert properties["label"]["pattern"] == r"\S"
            assert "trimming" in properties["label"]["description"]
            assert "empty string" in properties["description"]["description"]


@pytest.mark.parametrize("connector_id", [None, ""])
def test_tools_list_requires_nonempty_nested_connector_ids(
    descriptors: dict[str, Tool], connector_id: str | None,
) -> None:
    for tool_name, request in (
        ("admin_inspect", INSPECT_MISSING),
        ("admin_apply", update_connector([])),
    ):
        connector = {"connector_kind": "native"}
        if connector_id is not None:
            connector["connector_id"] = connector_id
        assert not Draft202012Validator(descriptors[tool_name].input_schema).is_valid(
            {"request": {**request, "connector": connector}},
        )


@pytest.mark.parametrize("kind", ["tool", "prompt", "resource", "resource_template"])
def test_tools_list_limits_policy_to_tools_without_narrowing_other_capability_kinds(
    descriptors: dict[str, Tool], kind: str,
) -> None:
    validator = Draft202012Validator(descriptors["admin_apply"].input_schema)
    policy = policy_operation(kind)
    activation = {
        "operation": "set_capability_activation", "capability_kind": kind,
        "capability_key": "lookup", "activation_status": "enabled",
    }
    permission = {
        "operation": "update_group_permissions", "group_id": "engineering",
        "capabilities": [{"capability_kind": kind, "capability_key": "lookup", "status": "enabled"}],
    }
    assert validator.is_valid({"request": update_connector([policy])}) == (kind == "tool")
    validator.validate({"request": update_connector([activation, permission])})


@pytest.mark.parametrize(
    "changes, valid",
    [
        ({}, True),
        ({"description": "", "expected_root_revision": 2}, True),
        ({"description": ""}, False),
        ({"expected_root_revision": 2}, False),
        ({"description": "", "expected_root_revision": 0}, False),
        ({"groups": [{"group_id": "engineering", "access": "write"}]}, False),
    ],
)
def test_tools_list_publishes_both_namespace_update_shapes(
    descriptors: dict[str, Tool], changes: dict[str, Any], valid: bool,
) -> None:
    request = {
        "operation": "update_namespace", "namespace_id": NAMESPACE_ID,
        "namespace": {"name": "Shared", "groups": [], "expected_revision": 1, **changes},
    }
    assert Draft202012Validator(descriptors["admin_apply"].input_schema).is_valid({"request": request}) == valid


def test_tools_list_explains_update_semantics(descriptors: dict[str, Tool]) -> None:
    descriptor = descriptors["admin_apply"]
    guidance = json.dumps(descriptor.input_schema) + descriptor.description
    for instruction in (
        "omitted or empty operations read the current configuration without changes",
        "Do not repeat a target within an operation type",
        "combine description override and restore",
        "set_capability_description requires plain text of at most 300 characters as supplied",
        "Surrounding whitespace is trimmed",
        "must be nonblank and contain no Unicode control characters (Cc)",
        "embedded tabs or newlines",
        "one permission patch per group",
        "at least one connector or capability change",
        "full replacement list of group grants",
        "empty string clears it",
        "inspect current state before retrying",
    ):
        assert instruction in guidance


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["admin_inspect", "admin_apply"])
@pytest.mark.parametrize("connector_id", [None, ""])
async def test_invalid_connector_identifiers_are_rejected_before_service_admission(
    tool_name: str, connector_id: str | None,
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = AsyncMock()
    upsert = AsyncMock()
    monkeypatch.setattr(AdministratorConnectorConfigurationService, "read", read)
    monkeypatch.setattr(AdministratorConnectorConfigurationService, "upsert", upsert)
    connector = {"connector_kind": "native"}
    if connector_id is not None:
        connector["connector_id"] = connector_id
    operation = INSPECT_MISSING if tool_name == "admin_inspect" else update_connector([])
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        result = await client.call_tool(tool_name, {"request": {**operation, "connector": connector}}, raise_on_error=False)
    assert result.is_error
    read.assert_not_awaited()
    upsert.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("capability_kind", ["prompt", "resource", "resource_template"])
async def test_non_tool_policy_calls_are_rejected_before_mutations(
    capability_kind: str, telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    upsert = AsyncMock()
    monkeypatch.setattr(AdministratorConnectorConfigurationService, "upsert", upsert)
    settings = application_settings()
    request = update_connector([
        {"operation": "set_capability_activation", "capability_kind": "tool", "capability_key": "lookup", "activation_status": "disabled"},
        policy_operation(capability_kind),
    ])
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        result = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
    assert result.is_error
    upsert.assert_not_awaited()


@pytest.mark.asyncio
async def test_dedicated_mcp_rejects_stale_requests_until_projection_recovers(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    health = RuntimeProjectionHealth()
    monkeypatch.setattr("umbod.hosting.servers.administrator.RuntimeProjectionHealth", lambda: health)
    settings = application_settings()
    async with application(settings, telemetry) as app, httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://administrator.example.test",
    ) as client:
        health.ready = False
        assert (await client.get("/system/health")).status_code == 503
        assert (await client.post("/mcp", json={})).status_code == 503
        health.ready = True
        assert (await client.get("/system/health")).status_code == 200
        assert (await client.post("/mcp", json={})).status_code == 401


@pytest.mark.asyncio
async def test_dedicated_health_and_oauth_metadata_use_own_endpoint(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry) as app, httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url='https://administrator.example.test',
    ) as client:
        health = await client.get('/system/health')
        assert health.status_code == 200
        assert health.json() == {'status': 'ok'}
        metadata = await client.get('/.well-known/oauth-authorization-server')
        assert metadata.status_code == 200
        assert metadata.json()['issuer'] == 'https://administrator.example.test/'
        assert metadata.json()['authorization_endpoint'].startswith('https://administrator.example.test/')
    assert settings.endpoints.mcp_base_url == 'http://public.example.test'


@pytest.mark.asyncio
@pytest.mark.parametrize('authorization', ['', 'Bearer invalid-administrator-token'])
async def test_administrator_transport_requires_valid_authentication(
    authorization: str, telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    headers = {'Accept': 'application/json, text/event-stream'}
    if authorization:
        headers['Authorization'] = authorization
    async with application(settings, telemetry) as app, httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url='https://administrator.example.test',
    ) as client:
        response = await client.post(
            '/mcp', headers=headers,
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}},
        )
        assert response.status_code == 401
        assert 'https://administrator.example.test/' in response.headers['www-authenticate']


@pytest.mark.asyncio
async def test_administrator_lifespan_does_not_close_caller_persistence(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = application_settings()
    persistence = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    shutdown = AsyncMock(wraps=persistence.shutdown)
    monkeypatch.setattr(type(persistence), 'shutdown', shutdown)
    try:
        runtime = await resolve_connector_runtime(settings, ConnectorRuntimeOptions(connector_registrations=[]), persistence)
        app = await build_administrator_app(settings, runtime, persistence, telemetry=telemetry, api_base_url="")
        async with app.router.lifespan_context(app):
            pass
        shutdown.assert_not_awaited()
    finally:
        await persistence.shutdown()
