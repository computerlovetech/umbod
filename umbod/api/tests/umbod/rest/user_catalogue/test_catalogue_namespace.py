import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.umbod.rest.user_catalogue.managed_inventory import publish_colliding_tools, publish_managed_inventory
from umbod.config import AppConfig
from umbod.core.callers import AuthenticationProvenance, CallerContext, GroupMembership
from umbod.core.capabilities import AbsentCapabilityOutputSchema
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalIdentityRejection, UnresolvedPersonalIdentity
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings.models import SystemSettings
from umbod.core.system_settings.store import save_settings_in_session
from umbod.core.tool_exposure import Exposure, ExposureMode, ExposureState, ProviderExposure
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import get_personal_oauth_policy
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.user_catalogue.caller import CatalogueCaller
from umbod.rest.user_catalogue.dependencies import get_sdk_projection, get_user_catalogue

from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.user_catalogue import PersonalNamespace
from umbod.core.user_catalogue import CatalogueCapability, CatalogueConnector, CatalogueSource, CatalogueToolCapability, UserCatalogueReader, UserCatalogueService
from umbod.core.user_catalogue.in_memory import InMemoryCatalogueSource
from umbod.rest.user_catalogue.projection import CollisionSafeSource, duplicate_names, gateway_tools_unavailable


@pytest.mark.asyncio
async def test_personal_namespace_reservations_hide_shared_tools_even_when_personal_support_is_disabled() -> None:
    definition = OAuthConnectorDefinition(
        connector_id="personal", display_name="Personal", tool_name_prefix="reserved-prefix",
        capability_description="Personal capabilities", endpoint_url="https://private.example/mcp",
        public_path="/mcp/proxies/personal", authorization_mode="personal",
    )
    connector = CatalogueConnector(
        connector_id="shared", kind="sdk", display_name="Shared",
        capability_description="Shared capabilities", ownership="shared",
        capabilities=(CatalogueToolCapability(kind="tool", key="lookup", name="Lookup", description="Lookup", input_schema={}, output_schema=AbsentCapabilityOutputSchema()),),
    )
    names = {("sdk", "shared", "tool", "lookup"): "reserved_prefix_lookup"}
    source: CatalogueSource = CollisionSafeSource(
        InMemoryCatalogueSource((connector,)), names, PersonalNamespace((definition,)), frozenset(),
    )
    reader: UserCatalogueReader = UserCatalogueService((source,), False, "identity")
    assert (await reader.read()).connectors == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["personal_observations", "provider_names", "reserved_sdk"])
async def test_gateway_global_invalidity_suppresses_every_tool_but_preserves_personal_selection(
    conflict: str,
) -> None:
    definition = OAuthConnectorDefinition(
        connector_id="personal", display_name="Personal", tool_name_prefix="Personal",
        capability_description="Personal capabilities", endpoint_url="https://private.example/mcp",
        public_path="/mcp/proxies/personal", authorization_mode="personal",
    )
    tool = CatalogueToolCapability(kind="tool", key="read", name="Read", description="Read", input_schema={}, output_schema=AbsentCapabilityOutputSchema())
    connectors = (
        CatalogueConnector(connector_id="healthy", kind="sdk", display_name="Healthy",
                           capability_description="Healthy capabilities", ownership="shared", capabilities=(tool,)),
        CatalogueConnector(connector_id="personal", kind="downstream_mcp", display_name="Personal",
                           capability_description="Personal capabilities", ownership="personal", capabilities=(tool,)),
    )
    names = {
        ("sdk", "healthy", "tool", "read"): "Healthy_read",
        ("downstream_mcp", "personal", "tool", "read"): "Personal_read",
    }
    if conflict == "personal_observations":
        names[("downstream_mcp", "personal", "tool", "other")] = "Personal_read"
    elif conflict == "provider_names":
        names[("downstream_mcp", "first", "tool", "lookup")] = "Shared_lookup"
        names[("downstream_mcp", "second", "tool", "lookup")] = "Shared_lookup"
    else:
        names[("sdk", "unpublished", "tool", "reserved")] = "Personal_reserved"
    namespace = PersonalNamespace((definition,))
    assert gateway_tools_unavailable(names, namespace, frozenset(("personal",)))
    source: CatalogueSource = CollisionSafeSource(
        InMemoryCatalogueSource(connectors), names, namespace,
        frozenset(identity for identity in names if identity[2] == "tool"),
    )
    assert await source.list_connectors() == (connectors[1].model_copy(update={"capabilities": ()}),)


@pytest.mark.asyncio
async def test_resource_and_resource_template_uri_collisions_are_not_advertised() -> None:
    connector = CatalogueConnector(
        connector_id="shared", kind="downstream_mcp", display_name="Shared",
        capability_description="Shared capabilities", ownership="shared",
        capabilities=(CatalogueCapability(kind="resource", key="data://item", name="Item", description="Item"),),
    )
    names = {
        ("downstream_mcp", "shared", "resource", "data://item"): "data://item",
        ("downstream_mcp", "another", "resource_template", "data://item"): "data://item",
    }
    source: CatalogueSource = CollisionSafeSource(
        InMemoryCatalogueSource((connector,)), names, PersonalNamespace(()), duplicate_names(names),
    )
    assert await source.list_connectors() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("default_mode", "policy", "direct_only", "visible_during_collision"), [
    pytest.param("direct", None, False, True, id="direct"),
    pytest.param("direct", ProviderExposure(mode="code_mode"), False, True, id="legacy-mode"),
    pytest.param("deferred", None, False, False, id="deferred"),
    pytest.param("code_mode", None, False, False, id="code-mode"),
    pytest.param("deferred", None, True, True, id="direct-only"),
    pytest.param("direct", ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")}),
                 False, False, id="granting-group-deferred"),
    pytest.param("direct", ProviderExposure(mode="code_mode", groups={"other": Exposure(mode="deferred")}),
                 False, True, id="other-group-deferred"),
    pytest.param("code_mode", ProviderExposure(groups={"umbod-admins": Exposure(mode="direct")}),
                 False, True, id="granting-group-direct"),
    pytest.param("direct", ProviderExposure(groups={"umbod-admins": Exposure(mode="deferred")}),
                 True, True, id="direct-only-overrides-group"),
])
@pytest.mark.parametrize("publish_alpha", [True, False], ids=["collision", "no-collision"])
async def test_catalogue_gateway_collision_preserves_direct_tools_and_prompts(
    policy: ProviderExposure | None, visible_during_collision: bool,
    publish_alpha: bool, default_mode: ExposureMode, direct_only: bool,
) -> None:
    settings = AppConfig(
        rest={"metrics_enabled": False},
        mcp={"tool_exposure_default_mode": default_mode},
        connector_security={"configuration_secret": "catalogue-collision-secret"},
        connector_store={"type": "inmemory"},
    )
    runtime = await prepared_inmemory_runtime()
    try:
        factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
        healthy_id = await publish_managed_inventory(runtime.database, direct_only)
        if policy is not None:
            overrides = SystemSettings(provider_exposure={
                f"connector:{healthy_id}": ExposureState(revision=1, policy=policy),
            })
            async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await save_settings_in_session(session, overrides)
        stores = await create_downstream_mcp_stores_for_test("catalogue-collision-secret", runtime.database)
        await publish_colliding_tools(stores, publish_alpha)
        permissions = await create_group_permission_store(runtime.database)
        await permissions.update_group_permissions(permission_grants("umbod-admins", (), (
            ConnectorCapabilityRef("beta", "tool", "echo"),
            ConnectorCapabilityRef(healthy_id, "tool", "greet"),
            ConnectorCapabilityRef(healthy_id, "prompt", "greet"),
        )))
        caller = CatalogueCaller(
            caller=CallerContext(authentication=AuthenticationProvenance.LOCAL_TEST, subject={"kind": "unavailable"}),
            groups=GroupMembership(group_ids=("umbod-admins",)), identity_key="identity",
            personal_identity=UnresolvedPersonalIdentity(reason=PersonalIdentityRejection.AUTHENTICATION_DISABLED),
        )
        reader = await get_user_catalogue(
            get_personal_oauth_policy(factories), factories, caller, factories.personal_catalogue_stores,
            get_sdk_projection(factories), await get_connector_capability_description_override_store(factories),
        )
        by_id = {entry.connector_id: entry for entry in (await reader.read()).connectors}
    finally:
        await runtime.shutdown()

    kinds = {capability.kind for capability in by_id[healthy_id].capabilities}
    assert "prompt" in kinds
    assert ("tool" in kinds) is (visible_during_collision or not publish_alpha)
    assert ("beta" in by_id) is not publish_alpha
    assert "alpha" not in by_id
