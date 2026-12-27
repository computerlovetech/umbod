from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.mcp_metrics import InMemoryMcpMetricsRecorder
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import ProviderOptions, build_provider, downstream_server
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from tests.umbod.rest.user_catalogue.managed_inventory import publish_managed_inventory
from umbod.config import AppConfig
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition, NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import (
    DownstreamMcpStores, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential,
)
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.store import save_settings_in_session
from umbod.core.tool_exposure import Exposure, ExposureMode, ExposureState, ProviderExposure, ProviderExposureMap
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import exposure
from umbod.mcp.tools.exposure import hosted_exposure
from umbod.mcp.tools.gateway.authorization import UnrestrictedConnectorTools
from umbod.mcp.tools.gateway.composition import install_tool_exposure
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


async def _shared_collision(stores: DownstreamMcpStores, publish_alpha: bool) -> None:
    for identifier, prefix, key in (("alpha", "collision", "extra_echo"), ("beta", "collision_extra", "echo")):
        await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id=identifier, display_name=identifier, tool_name_prefix=prefix,
            endpoint_url=f"https://{identifier}.example/mcp",
        )))
        await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id=identifier)))
        await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
            connector_id=identifier, discovered_at=datetime.now(UTC), tools=(DiscoveredToolWithoutOutputSchema(
                identity=ToolIdentity(connector_id=identifier, downstream_name=key), title="Echo",
                description="Echo", input_schema={"type": "object"},
            ),),
        )))
        if identifier == "beta" or publish_alpha:
            await stores.publishing.publish_connector(identifier)
        await stores.activations.set_status(CapabilityRef("downstream_mcp", identifier, "tool", key), ActivationStatus.ENABLED)


def _grant_tools(client: TestClient, healthy: str) -> None:
    register_group(client, "umbod-admins")
    patch_connector_grants(client, "umbod-admins", {"capabilities": [
        {"connector_id": identifier, "capability_kind": kind, "capability_key": key, "permission_status": "enabled"}
        for identifier, kind, key in (("beta", "tool", "echo"), (healthy, "tool", "greet"), (healthy, "prompt", "greet"))
    ]})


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
    policies: ProviderExposureMap, healthy_visible: bool,
    publish_alpha: bool, default_mode: ExposureMode, direct_only: bool, gateway: bool,
) -> None:
    settings = AppConfig(
        rest={"metrics_enabled": False},
        mcp={"tool_exposure_default_mode": default_mode},
        connector_security={"configuration_secret": "catalogue-collision-secret"},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    runtime = await prepared_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        healthy_id = await publish_managed_inventory(runtime.database, direct_only)
        if policies:
            overrides = SystemSettings(provider_exposure={
                f"connector:{healthy_id}": ExposureState(revision=1, policy=policies["connector:healthy"]),
            })
            async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await save_settings_in_session(session, overrides)
        stores = await create_downstream_mcp_stores_for_test("catalogue-collision-secret", runtime.database)
        await _shared_collision(stores, publish_alpha)
        _grant_tools(client, healthy_id)
        connectors = client.get("/api/me/connectors").raise_for_status().json()["connectors"]
        by_id = {connector["connector_id"]: connector for connector in connectors}
        capabilities = by_id[healthy_id]["capabilities"]
        assert any(capability["kind"] == "prompt" for capability in capabilities)
        assert any(capability["kind"] == "tool" for capability in capabilities) is (
            healthy_visible or not publish_alpha or not gateway
        )
        assert ("beta" in by_id) is not publish_alpha
        assert "alpha" not in by_id


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "mixed"), [("direct", False), ("deferred", False), ("code_mode", False), ("direct", True)])
@pytest.mark.parametrize("publish_alpha", [True, False])
async def test_actual_runtime_rejects_gateway_collisions_without_disabling_unrelated_direct_tool(
    mode: ExposureMode, mixed: bool, publish_alpha: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = FastMCP("catalogue-collision-parity")
    signals = invocation_signals(InMemoryMcpMetricsRecorder())

    def granting_groups(server: FastMCP, provider_key: str, operation: str) -> frozenset[str]:
        return frozenset({"umbod-admins"})

    monkeypatch.setattr(exposure, "granting_groups", granting_groups)
    overrides = {
        f"connector:{key}": ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")})
        for key in ("alpha", "beta")
    } if mixed else {}
    keys = frozenset(f"connector:{key}" for key in ("alpha", "beta", "healthy"))
    registry = install_tool_exposure(
        public, McpInvocationPublisher(signals), hosted_exposure(overrides, keys, mode),
        timeout_seconds=30.0, connector_mode=mode,
    )
    for identifier, prefix in (("alpha", "collision"), ("beta", "collision"), ("healthy", "healthy")):
        provider, _, publishing, _, _ = await build_provider(
            {identifier: downstream_server()}, ProviderOptions({identifier: prefix}, signals),
        )
        if identifier == "alpha" and not publish_alpha:
            await publishing.unpublish_connector(identifier)
            await provider.reconcile_runtime()
        public.add_provider(provider)
        registry.add_gateway_provider(provider)
    if mode == "direct":
        async with Client(public) as client:
            names = {tool.name for tool in await client.list_tools()}
            assert "healthy_forecast" in names
            assert not (await client.call_tool("healthy_forecast", {"city": "Paris"})).is_error
            if mixed and publish_alpha:
                assert not {"search_tools", "execute_tool", "collision_forecast"} & names
    if mode != "direct" or mixed:
        scope = UnrestrictedConnectorTools()
        if publish_alpha:
            with pytest.raises(ToolError, match="Tool is not available"):
                await registry.eligible_search_candidates(scope)
            with pytest.raises(ToolError, match="Tool is not available"):
                await registry.execute_tool("healthy_forecast", {"city": "Paris"}, scope)
        else:
            assert {item.tool_name for item in await registry.eligible_search_candidates(scope)} == {
                "collision_forecast", "healthy_forecast",
            }
