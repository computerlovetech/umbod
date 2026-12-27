from typing import Annotated

from fastapi import Depends

from umbod.core.capabilities import (
    CapabilityAvailability,
    ConnectorStoreCapabilityActivation,
    ConnectorStoreCapabilityPublication,
)
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionOverrideStore, ConnectorCapabilityDescriptionKey, OverriddenCapabilityDescription
from umbod.core.capabilities.tools.names import mangle_public_tool_name
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.catalog.definitions import InMemoryConnectorDefinitionReader
from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinitionModel, uses_personal_oauth
from umbod.core.connectors.downstream_mcp.personal.connections import (
    ResolvedPersonalIdentity,
)
from umbod.core.connectors.downstream_mcp.user_catalogue import (
    PersonalCatalogueSource, PersonalNamespace, SharedDownstreamCatalogue, SharedDownstreamReadiness,
)
from umbod.core.connectors.sdk.managed.exposure import supports_sdk_capabilities
from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.runtime_projection import DatabaseSdkProjection
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.persistence import ReadPlan, TransactionMode
from umbod.core.tool_exposure import ProviderExposure, deployment_policy, gateway_enabled
from umbod.core.system_settings.provider_exposure import read_provider_exposure
from umbod.core.user_catalogue import CatalogueSource, UserCatalogueReader, UserCatalogueService
from umbod.core.user_catalogue.in_memory import InMemoryCatalogueSource
from umbod.core.user_catalogue.sdk import SdkCatalogueSource
from umbod.core.user_catalogue.read_state import CatalogueReadState, plan_catalogue_state
from umbod.core.user_catalogue.shared import IndexedCapabilityPermissions, SharedCatalogueSource
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import OAuthPolicy
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store, get_inventory_definitions
from umbod.rest.connectors.sdk.dependencies import get_sdk_http_authentication
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .caller import CatalogueCaller, get_catalogue_caller
from .ports import PersonalCatalogueStoreSupplier
from .projection import CapabilityNameKey, CollisionSafeSource, duplicate_names, gateway_tools_unavailable, unavailable_provider_tools


def get_sdk_projection(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DatabaseSdkProjection:
    database = factories.persistence_runtime.database
    targets = create_target_readiness(database, get_sdk_http_authentication(database, factories))
    return DatabaseSdkProjection(database, targets)


def get_personal_catalogue_store_supplier(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> PersonalCatalogueStoreSupplier:
    return factories.personal_catalogue_stores


async def _project_personal_catalogue(
    resolution: ResolvedPersonalIdentity,
    grants: ConnectorGrants,
    definitions: tuple[ConnectorDefinitionModel, ...],
    state: CatalogueReadState,
    supplier: PersonalCatalogueStoreSupplier,
    descriptions: ConnectorCapabilityDescriptionOverrideStore,
    oauth_policy: OAuthPolicy,
) -> tuple[InMemoryCatalogueSource, dict[CapabilityNameKey, str]]:
    stores = await supplier.create()
    selected_definitions = tuple([
        definition for definition in sorted(definitions, key=lambda item: item.connector_id)
        if uses_personal_oauth(definition) and definition.connector_id in grants.connector_ids
        and await state.publishing.is_published(definition.connector_id)
    ])
    described_definitions: list[ConnectorDefinitionModel] = []
    for definition in selected_definitions:
        override = await descriptions.get(ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=definition.connector_id))
        described_definitions.append(definition.model_copy(update={"capability_description": override.description}) if isinstance(override, OverriddenCapabilityDescription) else definition)
    personal_source = PersonalCatalogueSource(
        tuple(described_definitions), stores.personal_tool_discovery, resolution.principal,
        oauth_policy.enabled, stores.personal_tool_policies, grants, utc_clock,
    )
    personal_connectors = await personal_source.list_connectors()
    source = InMemoryCatalogueSource(personal_connectors)
    by_id = {definition.connector_id: definition for definition in definitions}
    names: dict[CapabilityNameKey, str] = {}
    for connector in personal_connectors:
        for capability in connector.capabilities:
            names[("downstream_mcp", connector.connector_id, "tool", capability.key)] = mangle_public_tool_name(
                by_id[connector.connector_id].tool_name_prefix, capability.key,
            )
    return source, names


async def get_user_catalogue(
    oauth_policy: OAuthPolicy,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    captured: Annotated[CatalogueCaller, Depends(get_catalogue_caller)],
    supplier: Annotated[PersonalCatalogueStoreSupplier, Depends(get_personal_catalogue_store_supplier)],
    sdk: Annotated[DatabaseSdkProjection, Depends(get_sdk_projection)],
    descriptions: Annotated[ConnectorCapabilityDescriptionOverrideStore, Depends(get_connector_capability_description_override_store)],
) -> UserCatalogueReader:
    settings = factories.settings
    groups = captured.groups
    definition_list = await get_inventory_definitions(factories).list()
    definitions = InMemoryConnectorDefinitionReader(definition_list)
    credentials = factories.downstream_mcp_credential_store.create()
    catalogs = factories.downstream_mcp_catalog_store.create()
    connector_ids = tuple(definition.connector_id for definition in definition_list.definitions)
    plan = ReadPlan()
    state_reads = plan_catalogue_state(plan, connector_ids, groups.group_ids)
    async with factories.persistence_runtime.database.session(mode=TransactionMode.READ_WRITE) as session:
        results = await plan.execute(session)
    state = state_reads.resolve(results)
    publishing = state.publishing
    policy = await IndexedCapabilityPermissions.capture(state.permissions, groups.group_ids)
    downstream = StoreBackedDownstreamCapabilityCatalog(definitions, catalogs)
    downstream_records = await downstream.list_records()
    shared = SharedDownstreamCatalogue(downstream_records)
    shared_readiness = SharedDownstreamReadiness(shared, credentials)
    availability = CapabilityAvailability(
        ConnectorStoreCapabilityPublication("downstream_mcp", publishing),
        ConnectorStoreCapabilityActivation("downstream_mcp", state.activations), shared_readiness, policy,
    )
    sources: list[CatalogueSource] = [SharedCatalogueSource(shared, availability, descriptions)]
    names: dict[CapabilityNameKey, str] = {}
    default_mode = settings.mcp.tool_exposure_default_mode
    inherited = ProviderExposure(mode=default_mode)
    overrides = await read_provider_exposure(factories.persistence_runtime.database)
    descriptors = await sdk.read_capabilities() if supports_sdk_capabilities(settings.mcp.auth_mode) else ()
    direct_only = {f"connector:{sdk_permission_id(entry.connector_id)}" for entry in descriptors if entry.direct_only}
    policies = {
        key: deployment_policy(overrides.get(key, inherited), default_mode, direct_only=key in direct_only)
        for key in overrides.keys() | direct_only
    }
    gateway = inherited.searchable or gateway_enabled(policies)
    for record in downstream_records:
        identity = record.capability.identity
        if uses_personal_oauth(record.definition) or not await publishing.is_published(identity.connector_id):
            continue
        if identity.capability_kind != "tool" and not await shared_readiness.is_ready(identity):
            continue
        name = (
            mangle_public_tool_name(record.definition.tool_name_prefix, identity.capability_key)
            if identity.capability_kind == "tool"
            else mangle_public_tool_name(identity.connector_id, identity.capability_key)
            if identity.capability_kind == "prompt" else identity.capability_key
        )
        names[("downstream_mcp", identity.connector_id, identity.capability_kind, identity.capability_key)] = name
    sources.append(SdkCatalogueSource(descriptors, policy.grants))
    for entry in descriptors:
        if entry.capability.kind not in ("tool", "prompt"):
            continue
        operation = entry.capability.key
        identity = ("sdk", sdk_permission_id(entry.connector_id), entry.capability.kind, operation)
        names[identity] = sdk_public_tool_name(
            entry.connector_id, entry.declared_connector_id, operation,
        )
    if settings.personal_connections.enabled and isinstance(resolution := captured.personal_identity, ResolvedPersonalIdentity):
        personal_source, personal_names = await _project_personal_catalogue(
            resolution, policy.grants, definition_list.definitions, state, supplier, descriptions, oauth_policy,
        )
        sources.append(personal_source)
        names.update(personal_names)
    namespace = PersonalNamespace(definition_list.definitions)
    blocked = duplicate_names(names)
    personal_ids = {
        definition.connector_id for definition in definition_list.definitions
        if uses_personal_oauth(definition)
    }
    invalid_shared_ids = {
        identity[1] for identity, name in names.items()
        if identity[0] == "downstream_mcp" and identity[2] == "tool" and identity[1] not in personal_ids
        and (identity in blocked or not namespace.allows(name, identity[1], False))
    }
    blocked = blocked.union(
        identity for identity in names
        if identity[0] == "downstream_mcp" and identity[2] == "tool" and identity[1] in invalid_shared_ids
    )
    if gateway and gateway_tools_unavailable(names, namespace, frozenset(personal_ids)):
        grants = tuple([await state.permissions.list_group_permissions(group) for group in groups.group_ids])
        blocked = blocked.union(unavailable_provider_tools(
            names, policies, grants, inherited=inherited,
        ))
    return UserCatalogueService(
        tuple(CollisionSafeSource(source, names, namespace, blocked) for source in sources),
        settings.personal_connections.enabled, captured.identity_key,
    )
