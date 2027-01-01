from typing import Annotated

from fastapi import Depends

from umbod.config import AppConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.administrator.grants.policy_changes import GroupGrantOperations
from umbod.core.administrator.grants.target_groups import GroupTargetService
from umbod.core.callers import CallerContext
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.identity.user_target import administrator_targets
from umbod.core.permissions import (
    AssignablePermissionCatalog, AssignablePermissionTargets, ConnectorCapabilityRef, NoopPermissionChangeNotifier,
)
from umbod.core.permissions.composition import compose_connector_permission_catalog
from umbod.core.permissions.factories import create_existing_group_permission_patcher
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.target_exposure import TargetExposureManagementService
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.target_grants import SkillGrantManagementService
from umbod.core.system_settings.group_exposure import GroupExposureService
from umbod.core.tool_exposure import ExposureDefaults
from umbod.infrastructure import create_namespace_group_access_patcher
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.authentication.managed_administration import ManagedAdministratorDependency
from umbod.rest.dependencies import (
    AdministratorAccessDependency,
    ReadyDatabaseDependency,
    get_connector_api_dependency_factories,
)
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.mcp_permissions.assignable_reads import (
    PreparedAssignableCatalogs,
    PreparedAssignableState,
    get_assignable_read_state,
    get_prepared_assignable_catalogs,
)


Config = Annotated[AppConfig, Depends(get_app_config)]


def get_target_registry() -> GrantTargetRegistry:
    return DEFAULT_TARGET_REGISTRY


TargetRegistryDependency = Annotated[GrantTargetRegistry, Depends(get_target_registry)]


def get_administrator_targets(
    _access: ManagedAdministratorDependency,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    config: Config,
    registry: TargetRegistryDependency,
) -> GrantTargetRegistry:
    return administrator_targets(
        caller, config.oidc.issuer_url, registry=registry,
        user_grants_enabled=config.permissions.user_grants_enabled,
    )


AdministratorTargets = Annotated[GrantTargetRegistry, Depends(get_administrator_targets)]


def get_group_targets(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
    config: Config,
) -> GroupTargetService:
    return GroupTargetService(database, access, filesystem_managed_issuer(config), registry=registry)


def get_group_exposure(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
    config: Config,
) -> GroupExposureService:
    return GroupExposureService(database, access, config.mcp.tool_exposure_default_mode, registry=registry)


class _GrantCatalog:
    def __init__(self, factories: ConnectorApiDependencyFactories) -> None:
        self._factories = factories
        self._catalog: AssignablePermissionCatalog | None = None

    async def _load(self) -> AssignablePermissionCatalog:
        if self._catalog is None:
            factories = self._factories
            definitions = factories.downstream_mcp_definition_store.create()
            self._catalog = compose_connector_permission_catalog(
                StoreBackedDownstreamCapabilityCatalog(definitions, factories.downstream_mcp_catalog_store.create()),
                definitions,
                await factories.connector_publishing_store.create(),
                await factories.capability_activation_store.create(),
                DatabaseManagedConnectorCatalogStore(factories.persistence_runtime.database),
            )
        return self._catalog

    async def has_connector(self, connector_id: str) -> bool:
        catalog = await self._load()
        return await catalog.has_connector(connector_id)

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        catalog = await self._load()
        return await catalog.has_capability(capability)

    async def list_assignable_targets(self) -> AssignablePermissionTargets:
        catalog = await self._load()
        return await catalog.list_assignable_targets()


def get_connector_permission_catalog(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> AssignablePermissionCatalog:
    return _GrantCatalog(factories)


GrantCatalog = Annotated[AssignablePermissionCatalog, Depends(get_connector_permission_catalog)]


def get_group_grant_operations(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
    config: Config,
    catalog: GrantCatalog,
) -> GroupGrantOperations:
    return GroupGrantOperations(
        access=access,
        skills=DatabaseSkillGrantService(database, registry=registry),
        connectors=create_existing_group_permission_patcher(database, catalog, NoopPermissionChangeNotifier()),
        namespaces=create_namespace_group_access_patcher(
            database=database, issuer=filesystem_managed_issuer(config),
        ),
    )


def get_filesystem_grant_management(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
    config: Config,
) -> FilesystemGrantManagementService:
    return FilesystemGrantManagementService(
        database=database,
        access=access,
        issuer=filesystem_managed_issuer(config),
        registry=registry,
    )


def get_skill_grant_management(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
) -> SkillGrantManagementService:
    return SkillGrantManagementService(
        database=database,
        access=access,
        registry=registry,
    )


def get_target_exposure_management(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: AdministratorTargets,
    config: Config,
) -> TargetExposureManagementService:
    return TargetExposureManagementService(
        database=database,
        access=access,
        defaults=ExposureDefaults(config.mcp.tool_exposure_default_mode),
        registry=registry,
    )


def get_connector_grant_management(
    registry: AdministratorTargets,
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    catalog: GrantCatalog,
) -> ConnectorGrantManagementService:
    return ConnectorGrantManagementService(
        database=database,
        access=access,
        catalog=catalog,
        registry=registry,
    )


def get_assignable_permission_catalog(
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
    state: Annotated[PreparedAssignableState, Depends(get_assignable_read_state)],
) -> AssignablePermissionCatalog:
    return compose_connector_permission_catalog(
        prepared.downstream, prepared.definitions,
        state.permissions.publishing, state.permissions.activations, prepared.sdk,
    )
