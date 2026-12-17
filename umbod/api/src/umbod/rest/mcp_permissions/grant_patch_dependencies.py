from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.config import AppConfig
from umbod.config.identity_policy import (
    filesystem_managed_issuer,
    local_development_runtime,
)
from umbod.core.administrator import AdministratorAccess, AdministratorGrantChanges
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.grant_policy_changes import (
    AdministratorGrantPolicyChanges,
)
from umbod.core.administrator.group_grants import ResourceAdministratorGrantWriter
from umbod.core.callers import AuthenticationProvenance, CallerContext
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions import NoopPermissionChangeNotifier
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionPatchResult,
)
from umbod.core.permissions.factories import create_existing_group_permission_patcher
from umbod.core.permissions.ports import ExistingGroupPermissionPatcher
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.infrastructure import create_namespace_group_access_patcher
from umbod.rest.authentication.deps import (
    get_caller_context,
    get_verified_administrator,
    is_verified_caller,
)
from umbod.rest.connectors.dependencies import (
    get_capability_activation_store,
    get_connector_publishing_store,
)
from umbod.rest.connectors.native.dependencies import (
    get_connector_current_configuration_store,
    get_connector_registry,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config

from .assignable_reads import direct_only_connectors
from .dependencies import (
    get_connector_permission_catalog,
    get_native_permission_catalog,
    get_portable_permission_targets,
)
from .grant_patch_models import (
    CapabilityGrantPatch,
    ConnectorGrantBatch,
    ConnectorGrantPatch,
    GroupGrantPatchRequest,
)


@dataclass(frozen=True, slots=True)
class AuthorizedGroupGrantPatch:
    administrator: AdministratorPrincipal
    request: GroupGrantPatchRequest


@dataclass(frozen=True, slots=True)
class GroupGrantOperations:
    skills: AdministratorGrantChanges
    policies: AdministratorGrantPolicyChanges


class _ConnectorPatchAdapter(ExistingGroupPermissionPatcher):
    def __init__(self, factories: ConnectorApiDependencyFactories) -> None:
        self._factories = factories

    async def patch_existing_group(
        self, group: GroupInstance, patch: ConnectorPermissionPatch
    ) -> ConnectorPermissionPatchResult:
        factories = self._factories
        try:
            publishing = await get_connector_publishing_store(factories)
            activation = await get_capability_activation_store(factories)
            configuration = await get_connector_current_configuration_store(factories)
            registry = get_connector_registry(factories)
            native = get_native_permission_catalog(
                registry, configuration, publishing, activation
            )
            catalogue = await get_connector_permission_catalog(
                native,
                get_portable_permission_targets(factories),
                publishing,
                activation,
                factories,
            )
        except (
            OSError,
            PersistenceStartupError,
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return ConnectorPermissionPatchFailure.STORAGE_UNAVAILABLE
        patcher = create_existing_group_permission_patcher(
            factories.persistence_runtime.database,
            catalogue,
            NoopPermissionChangeNotifier(),
            direct_only_connectors(registry),
        )
        return await patcher.patch_existing_group(group, patch)


def authorize_group_grant_patch(
    request: GroupGrantPatchRequest,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    config: Annotated[AppConfig, Depends(get_app_config)],
    administrator: Annotated[
        AdministratorPrincipal, Depends(get_verified_administrator)
    ],
) -> AuthorizedGroupGrantPatch:
    if is_verified_caller(caller):
        return AuthorizedGroupGrantPatch(administrator, request)
    if (
        isinstance(
            request, (CapabilityGrantPatch, ConnectorGrantBatch, ConnectorGrantPatch)
        )
        and local_development_runtime(config.runtime)
        and config.admin_authentication.environment == "development"
        and caller.authentication
        in {
            AuthenticationProvenance.LOCAL_SIMULATION,
            AuthenticationProvenance.LOCAL_SEMANTIC,
        }
    ):
        return AuthorizedGroupGrantPatch(administrator, request)
    raise HTTPException(status_code=401, detail="Unauthorized")


async def get_group_grant_operations(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> GroupGrantOperations:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except OSError, PersistenceStartupError:
        raise HTTPException(
            status_code=503, detail={"code": "storage_unavailable"}
        ) from None
    access = AdministratorAccess(config.admin_authentication.required_membership)
    return GroupGrantOperations(
        skills=AdministratorGrantChanges(
            access,
            ResourceAdministratorGrantWriter(
                DatabaseSkillGrantService(runtime.database)
            ),
        ),
        policies=AdministratorGrantPolicyChanges(
            access,
            _ConnectorPatchAdapter(factories),
            create_namespace_group_access_patcher(
                database=runtime.database, issuer=filesystem_managed_issuer(config)
            ),
        ),
    )
