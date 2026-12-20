from tests.support.capability_operations import activate
from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.support.native_tool_states import enabled_native_tool_states, native_tool_options
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.store import save_settings_in_session
from umbod.core.tool_exposure import Exposure, ExposureMode, ExposureState, ProviderExposure, ProviderExposureMap
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from umbod.logging import create_application_failure_signal
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.support.mcp_metrics import InMemoryMcpMetricsRecorder
from umbod.mcp.logging import create_default_mcp_audit_recorder

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from tests.support.connector_plugins import TestConnectorAdminConfiguration as NativeConfiguration, TestConnectorPlugin
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case as runtime_case
from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import execution_case
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import InvocationLog, provider_for
from umbod.config import AppConfig
from umbod.core.activation import ActivationStatus, CapabilityRef
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition, NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential
from umbod.core.connectors.native.registry import ConnectorRegistration
from umbod.core.connectors.native.runtime.tools import ConcreteConnectorToolMapping
from umbod.core.invocation import PermitAllConnectorInvocationPolicy
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from tests.support.public_tools import register_public_connector_tools
from umbod.mcp.tools import exposure
from umbod.mcp.tools.exposure import hosted_exposure
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from umbod.mcp.tools.gateway.authorization import UnrestrictedConnectorTools
from umbod.mcp.logging import create_default_mcp_tool_invocation_log_sink
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app


def _registrations(*, healthy_direct_only: bool = False) -> tuple[ConnectorRegistration, ...]:
    return tuple(
        dict(
            TestConnectorPlugin.registration(), id=connector_id, tool_name_prefix=prefix,
            requires_direct_tools=healthy_direct_only and connector_id == "healthy",
        )
        for connector_id, prefix in (("alpha", "collision"), ("healthy", "healthy"))
    )


async def _shared_collision(stores: DownstreamMcpStores, now: datetime) -> None:
    await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id="beta", display_name="Shared", tool_name_prefix="collision", endpoint_url="https://shared.example/mcp",
    )))
    await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id="beta")))
    await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id="beta", discovered_at=now, tools=(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="beta", downstream_name="echo"), title="Echo",
            description="Echo", input_schema={"type": "object"},
        ),),
    )))
    await stores.publishing.publish_connector("beta")
    await stores.activations.set_status(CapabilityRef("downstream_mcp", "beta", "tool", "echo"), ActivationStatus.ENABLED)


def _prepare_http(client: TestClient, publish_alpha: bool) -> None:
    for connector_id in ("alpha", "healthy"):
        url = f"/api/admin/connectors/native/{connector_id}"
        client.put(url + "/configuration", json={"configuration": {
            "instance_name": connector_id, "api_key": "test-key", "default_response": "hello",
        }}).raise_for_status()
        if connector_id != "alpha" or publish_alpha:
            client.post(f"/api/admin/connectors/native/{connector_id}/publish").raise_for_status()
        client.patch(f"/api/admin/connectors/native/{connector_id}/capabilities?include=tools", json={"operations": [activate("tool", "echo", "enabled")]}).raise_for_status()
    client.patch("/api/admin/connectors/native/healthy/capabilities?include=prompts", json={"operations": [activate("prompt", "test_prompt", "enabled")]}).raise_for_status()
    register_group(client, "umbod-admins")
    patch_connector_grants(client, "umbod-admins", {"capabilities": [
        {"connector_id": connector_id, "capability_kind": "tool", "capability_key": "echo", "permission_status": "enabled"}
        for connector_id in ("beta", "healthy")
    ] + [{"connector_id": "healthy", "capability_kind": "prompt", "capability_key": "test_prompt", "permission_status": "enabled"}]})


@pytest.mark.asyncio
@pytest.mark.parametrize(("default_mode", "policies", "direct_only", "healthy_visible", "gateway"), [
    ("direct", {}, False, True, False),
    ("direct", {"connector:healthy": ProviderExposure(mode="code_mode")}, False, True, False),
    ("deferred", {}, False, False, True),
    ("code_mode", {}, False, False, True),
    ("deferred", {}, True, True, True),
    ("direct", {"connector:healthy": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")})}, False, False, True),
    ("direct", {"connector:healthy": ProviderExposure(mode="code_mode", groups={"other": Exposure(mode="deferred")})}, False, True, True),
    ("code_mode", {"connector:healthy": ProviderExposure(groups={"umbod-admins": Exposure(mode="direct")})}, False, True, True),
    ("direct", {"connector:healthy": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")})}, True, True, False),
])
@pytest.mark.parametrize("publish_alpha", [True, False])
async def test_catalogue_gateway_collision_preserves_direct_tools_and_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policies: ProviderExposureMap, healthy_visible: bool,
    publish_alpha: bool, default_mode: ExposureMode, direct_only: bool, gateway: bool,
) -> None:
    deployment = tmp_path / "deployment.json"
    deployment.write_text(json.dumps({"connectors": [{"id": identifier} for identifier in ("alpha", "healthy")]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    settings = AppConfig(
        rest={"metrics_enabled": False},
        mcp={"tool_exposure_default_mode": default_mode},
        connector_security={"configuration_secret": "catalogue-collision-secret"},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    runtime = await prepared_inmemory_runtime()
    if policies:
        legacy = SystemSettings(provider_exposure={
            key: ExposureState(revision=1, policy=policy) for key, policy in policies.items()
        })
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await save_settings_in_session(session, legacy)
    registrations = _registrations(healthy_direct_only=direct_only)
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, registrations)

    def application_factories() -> ConnectorApiDependencyFactories:
        return factories

    app = create_app(settings, registrations)
    for route in app.routes:
        if isinstance(route, Mount) and route.path in ("/api/admin", "/api/me"):
            route.app.dependency_overrides[get_connector_api_dependency_factories] = application_factories
    try:
        stores = await create_downstream_mcp_stores("catalogue-collision-secret", runtime.database)
        await _shared_collision(stores, datetime.now(timezone.utc))
        with TestClient(app) as client:
            _prepare_http(client, publish_alpha)
            response = client.get("/api/me/connectors")
            response.raise_for_status()
            capabilities = [capability for connector in response.json()["connectors"] for capability in connector["capabilities"]]
            assert any(capability["kind"] == "prompt" for capability in capabilities)
            healthy = next(connector for connector in response.json()["connectors"] if connector["connector_id"] == "healthy")
            assert any(capability["kind"] == "tool" for capability in healthy["capabilities"]) is healthy_visible
            beta_visible = any(connector["connector_id"] == "beta" for connector in response.json()["connectors"])
            assert beta_visible is (not publish_alpha and not gateway)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "mixed"), [("direct", False), ("deferred", False), ("code_mode", False), ("direct", True)])
@pytest.mark.parametrize("publish_alpha", [True, False])
async def test_actual_runtime_rejects_gateway_collisions_without_disabling_unrelated_direct_tool(
    runtime_case: RuntimeCase, mode: ExposureMode, mixed: bool, publish_alpha: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application_failures = create_application_failure_signal()
    execution = await execution_case(runtime_case)
    await _shared_collision(runtime_case.bundle, runtime_case.query.now)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    runtime = create_inmemory_runtime()
    configurations = InMemoryConnectorCurrentConfigurationStore()
    publishing = ConnectorPublishingStoreService(runtime.database, PUBLICATION_STATE_TABLE)
    mappings: list[ConcreteConnectorToolMapping] = []

    def operation() -> dict[str, str]:
        return {"result": "healthy"}

    for connector_id, prefix in (("alpha", "collision"), ("healthy", "healthy")):
        await configurations.save_current_configuration(connector_id, NativeConfiguration(
            instance_name=connector_id, api_key="test-key", default_response="hello",
        ))
        if connector_id != "alpha" or publish_alpha:
            await publishing.publish_connector(connector_id)
        mappings.append(ConcreteConnectorToolMapping(
            connector_id=connector_id, operation_name="echo", description="Echo", operation=operation,
            parameters={}, tool_name_prefix=prefix,
        ))
    public = FastMCP("catalogue-collision-parity")
    signals = create_mcp_signals(create_default_mcp_tool_invocation_log_sink(), InMemoryMcpMetricsRecorder(), create_default_mcp_audit_recorder("test", application_failures=application_failures), application_failures=application_failures)
    def granting_groups(server: FastMCP, provider_key: str, operation: str) -> frozenset[str]:
        return frozenset({"umbod-admins"})

    monkeypatch.setattr(exposure, "granting_groups", granting_groups)
    overrides = {
        f"connector:{key}": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")})
        for key in ("alpha", "beta")
    } if mixed else {}
    keys = frozenset(f"connector:{key}" for key in ("alpha", "beta", "healthy"))
    await register_public_connector_tools(
        public,
        connector_code_execution_timeout_seconds=30.0,
        signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()),
        connector_registrations=_registrations(),
        connector_configuration_store=configurations,
        connector_publishing_store=publishing,
        connector_tool_mappings=mappings,
        **native_tool_options(enabled_native_tool_states(
            *((mapping.connector_id, mapping.operation_name) for mapping in mappings)
        )),
        provider_exposure=hosted_exposure(overrides, keys, mode),
    )
    public.add_provider(provider)
    if mode == "direct" and not mixed:
        async with Client(public) as client:
            assert "healthy_echo" in {tool.name for tool in await client.list_tools()}
            assert not (await client.call_tool("healthy_echo", {})).is_error
    else:
        registry = cast(ToolExposureRuntime, public.tool_exposure_runtime)
        registry.add_gateway_provider(provider)
        if mixed:
            async with Client(public) as client:
                names = {tool.name for tool in await client.list_tools()}
                assert "healthy_echo" in names
                assert not {"search_tools", "execute_tool", "collision_echo"} & names
                assert not (await client.call_tool("healthy_echo", {})).is_error
        with pytest.raises(ToolError, match="Tool is not available"):
            await registry.eligible_search_candidates(UnrestrictedConnectorTools())
        with pytest.raises(ToolError, match="Tool is not available"):
            await registry.execute_tool("healthy_echo", {}, UnrestrictedConnectorTools())
    await runtime.shutdown()
