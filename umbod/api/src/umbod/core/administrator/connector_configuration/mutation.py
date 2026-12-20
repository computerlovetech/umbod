from typing import Protocol

from messaging.events import McpGroupPermissionChanged
from umbod.core.administrator.connector_configuration import (
    ConfigurationConflict,
    ConfigurationError,
    ConfigurationRejected,
    ConfigurationResult,
    ReadConnectorConfiguration,
    SetCapabilityActivation,
    SetCapabilityInvocationPolicy,
    UpdateGroupPermissions,
    UpsertConnectorConfiguration,
)
from umbod.core.administrator.connector_configuration.catalog import (
    ConnectorConfigurationCatalog,
)
from umbod.core.capabilities import CapabilityKind
from umbod.core.capabilities.descriptions.overrides import (
    ConnectorCapabilityDescriptionKey,
    OverrideRevisionConflictError,
)
from umbod.core.invocation import (
    ConnectorInvocationPolicyRevisionConflict,
)
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)
from umbod.core.persistence import Database, DatabaseSession, TransactionMode
from umbod.core.tool_exposure import ExposureDefaults

from .capability_mutation import CapabilityMutation, DescriptionSessionMutation, validate_direct_tools
from .models import SetToolExposure


class ConnectorConfigurationResultReader(Protocol):
    async def read(
        self, request: ReadConnectorConfiguration
    ) -> ConfigurationResult: ...


class PermissionSessionMutation(Protocol):
    async def list_group_permissions_in_session(
        self, session: DatabaseSession, group_id: str
    ) -> GroupPermissionSet: ...

    async def update_group_permissions_in_session(
        self, session: DatabaseSession, request: UpdateGroupPermissionsRequest
    ) -> None: ...


class CatalogAdministratorConfigurationMutation:
    def __init__(
        self,
        database: Database,
        store: ConnectorConfigurationCatalog,
        reader: ConnectorConfigurationResultReader,
        descriptions: DescriptionSessionMutation,
        permissions: PermissionSessionMutation,
        defaults: ExposureDefaults,
    ) -> None:
        self._database = database
        self._store = store
        self._reader = reader
        self._capabilities = CapabilityMutation(database, descriptions, defaults)
        self._permissions = permissions

    async def upsert(
        self, request: UpsertConnectorConfiguration
    ) -> ConfigurationResult:
        duplicate = self._duplicate_target(request)
        if duplicate is not None:
            return duplicate
        operation_keys = await self._operation_keys(request)
        if isinstance(operation_keys, ConfigurationRejected):
            return operation_keys
        invalid_permission = self._invalid_permission_target(request, operation_keys)
        if invalid_permission is not None:
            return invalid_permission
        exposures = tuple(op for op in request.desired_state.operations if isinstance(op, SetToolExposure))
        if exposures:
            invalid = validate_direct_tools(self._store.requires_direct_tools(request.connector), exposures)
            if invalid is not None:
                return invalid
        description_key = ConnectorCapabilityDescriptionKey(
            kind=request.connector.connector_kind,
            connector_id=request.connector.connector_id,
        )
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                result = await self._capabilities.apply_in_session(
                    session, description_key,
                    tuple(op for op in request.desired_state.operations if not isinstance(op, UpdateGroupPermissions)),
                    publish_tool_events=True,
                )
                if isinstance(result, ConfigurationRejected):
                    return result
                if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
                    conflicts = tuple(
                        ConfigurationConflict(
                            target=f"tool/{conflict.key.operation_name}/invocation_policy",
                            expected_revision=conflict.expected_revision,
                            current_revision=conflict.current_revision,
                        )
                        for conflict in result.conflicts
                    )
                    return self._capabilities.revision_rejection("Invocation policy", conflicts)
                for update in self._permission_updates(request):
                    await self._apply_permissions(session, update)
        except OverrideRevisionConflictError:
            return self._capabilities.concurrent_description_change()
        return await self._reader.read(
            ReadConnectorConfiguration(
                principal=request.principal, connector=request.connector
            )
        )

    @staticmethod
    def _duplicate_target(
        request: UpsertConnectorConfiguration,
    ) -> ConfigurationRejected | None:
        groups = [
            operation
            for operation in request.desired_state.operations
            if isinstance(operation, UpdateGroupPermissions)
        ]
        group_ids = [group.group_id for group in groups]
        permission_targets = [
            (group.group_id, capability.capability_kind, capability.capability_key)
            for group in groups
            for capability in group.capabilities
        ]
        unique = (
            len(group_ids) == len(set(group_ids))
            and len(permission_targets) == len(set(permission_targets))
        )
        if unique:
            return None
        return ConfigurationRejected(
            error=ConfigurationError(
                code="duplicate_target",
                message="Desired state contains duplicate configuration targets",
            )
        )

    async def _operation_keys(
        self, request: UpsertConnectorConfiguration
    ) -> set[tuple[CapabilityKind, str]] | ConfigurationRejected:
        connector_id = request.connector.connector_id
        if not await self._store.has_connector(request.connector):
            return ConfigurationRejected(
                error=ConfigurationError(
                    code="connector_not_found",
                    message=f"Connector '{connector_id}' was not found.",
                )
            )
        operation_keys = {
            (identity.capability_kind, identity.capability_key)
            for identity in await self._store.list_capabilities(request.connector)
        }
        for desired in request.desired_state.operations:
            if not isinstance(
                desired, (SetCapabilityActivation, SetCapabilityInvocationPolicy)
            ):
                continue
            if (
                desired.capability_kind,
                desired.capability_key,
            ) not in operation_keys or (
                isinstance(desired, SetCapabilityInvocationPolicy)
                and desired.capability_kind != "tool"
            ):
                return self._capability_not_found(
                    connector_id, desired.capability_kind, desired.capability_key
                )
        return operation_keys

    def _invalid_permission_target(
        self,
        request: UpsertConnectorConfiguration,
        operation_keys: set[tuple[CapabilityKind, str]],
    ) -> ConfigurationRejected | None:
        for group in request.desired_state.operations:
            if not isinstance(group, UpdateGroupPermissions):
                continue
            for capability in group.capabilities:
                if (
                    capability.capability_kind,
                    capability.capability_key,
                ) in operation_keys:
                    continue
                return self._capability_not_found(
                    request.connector.connector_id,
                    capability.capability_kind,
                    capability.capability_key,
                )
        return None

    @staticmethod
    def _capability_not_found(
        connector_id: str, capability_kind: str, capability_key: str
    ) -> ConfigurationRejected:
        return ConfigurationRejected(
            error=ConfigurationError(
                code="capability_not_found",
                message=f"Capability '{capability_kind}/{capability_key}' was not found on connector '{connector_id}'.",
            )
        )

    async def _apply_permissions(
        self, session: DatabaseSession, update: UpdateGroupPermissionsRequest
    ) -> None:
        previous = await self._permissions.list_group_permissions_in_session(
            session, update.group_id
        )
        changed_connectors = tuple(
            connector for connector in update.connectors
            if (connector.permission_status == "enabled")
            != (connector.connector_id in previous.connector_ids)
        )
        changed_capabilities = tuple(
            capability for capability in update.capabilities
            if (capability.permission_status == "enabled")
            != (capability.capability in previous.capabilities)
        )
        if not changed_connectors and not changed_capabilities:
            return
        await self._permissions.update_group_permissions_in_session(
            session,
            UpdateGroupPermissionsRequest(
                group_id=update.group_id,
                connectors=changed_connectors,
                capabilities=changed_capabilities,
            ),
        )
        for connector in changed_connectors:
            enabled = connector.permission_status == "enabled"
            await append_event_in_session(
                session,
                McpGroupPermissionChanged(
                    group_id=update.group_id,
                    action="grant" if enabled else "revoke",
                    target_kind="connector",
                    connector_id=connector.connector_id,
                ).to_messaging_event(),
            )
        for capability_update in changed_capabilities:
            capability = capability_update.capability
            enabled = capability_update.permission_status == "enabled"
            await append_event_in_session(
                session,
                McpGroupPermissionChanged(
                    group_id=update.group_id,
                    action="grant" if enabled else "revoke",
                    target_kind=capability.capability_kind,
                    connector_id=capability.connector_id,
                    capability_kind=capability.capability_kind,
                    capability_key=capability.capability_key,
                    operation_name=(
                        capability.capability_key
                        if capability.capability_kind == "tool" else None
                    ),
                ).to_messaging_event(),
            )

    def _permission_updates(
        self, request: UpsertConnectorConfiguration
    ) -> tuple[UpdateGroupPermissionsRequest, ...]:
        connector_id = request.connector.connector_id
        return tuple(
            UpdateGroupPermissionsRequest(
                group_id=group.group_id,
                connectors=(
                    ConnectorPermissionUpdate(connector_id, group.connector_status),
                )
                if group.connector_status is not None
                else (),
                capabilities=tuple(
                    CapabilityPermissionUpdate(
                        ConnectorCapabilityRef(
                            connector_id,
                            capability.capability_kind,
                            capability.capability_key,
                        ),
                        capability.status,
                    )
                    for capability in group.capabilities
                ),
            )
            for group in request.desired_state.operations
            if isinstance(group, UpdateGroupPermissions)
        )
