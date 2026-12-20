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
from umbod.core.connectors.native.capabilities import NativeCapabilityCatalog, NativeCapabilityReadiness
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.connectors.portable.managed.exposure import supports_portable_tools
from umbod.core.connectors.portable.managed.factory import create_target_readiness
from umbod.core.connectors.portable.managed.runtime_projection import DatabasePortableToolProjection
from umbod.core.connectors.portable.managed.tool_names import portable_public_tool_name
from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.identity.portable import portable_permission_id
from umbod.core.permissions.composition import direct_only_connectors
from umbod.core.permissions.runtime import ConnectorGrants
from umbod.core.persistence import ReadPlan, TransactionMode
from umbod.core.tool_exposure import ProviderExposure, deployment_policy, gateway_enabled
from umbod.core.system_settings.provider_exposure import read_provider_exposure
from umbod.core.user_catalogue import CatalogueSource, UserCatalogueReader, UserCatalogueService
from umbod.core.user_catalogue.in_memory import InMemoryCatalogueSource
from umbod.core.user_catalogue.portable import PortableCatalogueSource
from umbod.core.user_catalogue.read_state import CatalogueReadState, plan_catalogue_state
from umbod.core.user_catalogue.readiness import RequestConnectorReadiness
from umbod.core.user_catalogue.shared import IndexedCapabilityPermissions, SharedCatalogueSource
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import OAuthPolicy
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store, get_inventory_definitions
from umbod.rest.connectors.portable.dependencies import get_portable_http_authentication
from umbod.rest.connectors.native.dependencies import get_connector_current_configuration_store, get_connector_registry
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .caller import CatalogueCaller, get_catalogue_caller
from .ports import PersonalCatalogueStoreSupplier
from .projection import CapabilityNameKey, CollisionSafeSource, duplicate_names, gateway_tools_unavailable, unavailable_provider_tools


def get_portable_projection(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DatabasePortableToolProjection:
    database = factories.persistence_runtime.database
    targets = create_target_readiness(database, get_portable_http_authentication(database, factories))
    return DatabasePortableToolProjection(database, targets)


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
    registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)],
    portable: Annotated[DatabasePortableToolProjection, Depends(get_portable_projection)],
    configurations: Annotated[ConnectorCurrentConfigurationStore, Depends(get_connector_current_configuration_store)],
    descriptions: Annotated[ConnectorCapabilityDescriptionOverrideStore, Depends(get_connector_capability_description_override_store)],
) -> UserCatalogueReader:
    settings = factories.settings
    groups = captured.groups
    definition_list = await get_inventory_definitions(factories).list()
    definitions = InMemoryConnectorDefinitionReader(definition_list)
    credentials = factories.downstream_mcp_credential_store.create()
    catalogs = factories.downstream_mcp_catalog_store.create()
    native = NativeCapabilityCatalog.from_registry(registry)
    native_capabilities = await native.list_capabilities()
    connector_ids = tuple(dict.fromkeys((
        *(capability.identity.connector_id for capability in native_capabilities),
        *(definition.connector_id for definition in definition_list.definitions),
    )))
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
    schemas = {
        definition.metadata.id: definition.configuration_schema
        for definition in registry.list_connector_definitions(ConnectorDefinitionFilter(availability="available"))
    }
    sources: list[CatalogueSource] = []
    for kind, catalog, readiness in (
        ("native", native, RequestConnectorReadiness(NativeCapabilityReadiness(schemas, configurations))),
        ("downstream_mcp", shared, shared_readiness),
    ):
        availability = CapabilityAvailability(
            ConnectorStoreCapabilityPublication(kind, publishing),
            ConnectorStoreCapabilityActivation(kind, state.activations), readiness, policy,
        )
        sources.append(SharedCatalogueSource(catalog, availability, descriptions))
    names: dict[CapabilityNameKey, str] = {}
    default_mode = settings.mcp.tool_exposure_default_mode
    inherited = ProviderExposure(mode=default_mode)
    overrides = await read_provider_exposure(factories.persistence_runtime.database)
    direct_only = {f"connector:{key}" for key in direct_only_connectors(registry)}
    policies = {
        key: deployment_policy(overrides.get(key, inherited), default_mode, direct_only=key in direct_only)
        for key in overrides.keys() | direct_only
    }
    gateway = inherited.searchable or gateway_enabled(policies)
    for binding in native_capabilities:
        identity = binding.identity
        if identity.capability_kind == "tool" and (gateway or await publishing.is_published(identity.connector_id)):
            names[("native", identity.connector_id, "tool", identity.capability_key)] = native.resolve_binding(identity).public_tool_name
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
    descriptors = await portable.read_tools() if supports_portable_tools(settings.mcp.auth_mode) else ()
    sources.append(PortableCatalogueSource(descriptors, policy.grants))
    for entry in descriptors:
        operation = entry.tool.operation_name
        names[("portable", portable_permission_id(entry.connector_id), "tool", operation)] = portable_public_tool_name(
            entry.connector_id, operation,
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
