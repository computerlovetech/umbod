from umbod.core.activation import ActivationStatus, ActivationStore
from umbod.core.administrator.connector_configuration import (
    CapabilityPermissionState,
    CapabilityState,
    ConfigurationError,
    ConfigurationRejected,
    ConfigurationResult,
    ConfigurationSucceeded,
    ConnectorConfigurableState,
    GroupPermissionState,
    InvocationPolicyState,
    ReadConnectorConfiguration,
)
from umbod.core.administrator.connector_configuration.catalog import (
    ConnectorConfigurationCatalog,
)
from umbod.core.capabilities.descriptions.overrides import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
)
from umbod.core.invocation import (
    ConnectorInvocationPolicyStore,
)
from umbod.core.invocation.tools.configuration_read import (
    read_tool_configuration_snapshots,
)
from umbod.core.permissions import GroupPermissionReader
from umbod.core.system_settings.ports import ExposureReader

from .capability_mutation import exposure_key


class CatalogAdministratorConnectorConfigurationReader:
    def __init__(
        self,
        store: ConnectorConfigurationCatalog,
        activation_store: ActivationStore,
        policy_store: ConnectorInvocationPolicyStore,
        description_store: ConnectorCapabilityDescriptionOverrideStore,
        permission_reader: GroupPermissionReader,
        exposure: ExposureReader,
    ) -> None:
        self._store = store
        self._activation_store = activation_store
        self._policy_store = policy_store
        self._description_store = description_store
        self._permission_reader = permission_reader
        self._exposure = exposure

    async def read(self, request: ReadConnectorConfiguration) -> ConfigurationResult:
        connector_id = request.connector.connector_id
        if not await self._store.has_connector(request.connector):
            return ConfigurationRejected(
                error=ConfigurationError(
                    code="connector_not_found",
                    message=f"Connector '{connector_id}' was not found.",
                )
            )
        identities = await self._store.list_capabilities(request.connector)
        kind = request.connector.connector_kind
        tools = {
            tool.operation_name: tool
            for tool in await read_tool_configuration_snapshots(
                kind, connector_id, (item.capability_key for item in identities if item.capability_kind == "tool"),
                self._activation_store, self._policy_store,
            )
        }
        statuses = {
            category: await self._activation_store.get_connector_statuses(kind, connector_id, category)
            for category in {item.capability_kind for item in identities if item.capability_kind != "tool"}
        }
        capabilities: list[CapabilityState] = []
        for identity in identities:
            category, name = identity.capability_kind, identity.capability_key
            if category == "tool":
                tool = tools[name]
                activation = tool.activation_status
                policy = InvocationPolicyState(mode=tool.invocation_mode, revision=tool.policy_revision)
            else:
                activation = statuses[category].get(name, ActivationStatus.DISABLED)
                policy = None
            capabilities.append(CapabilityState(
                capability_kind=category, capability_key=name, activation_status=activation.value, invocation_policy=policy,
            ))
        key = ConnectorCapabilityDescriptionKey(kind=kind, connector_id=connector_id)
        override = await self._description_store.get(key)
        permissions: list[GroupPermissionState] = []
        for group in await self._permission_reader.list_all_group_permissions():
            granted = {
                (capability.capability_kind, capability.capability_key)
                for capability in group.capabilities
                if capability.connector_id == connector_id
            }
            permissions.append(
                GroupPermissionState(
                    group_id=group.group_id,
                    connector_status="enabled"
                    if connector_id in group.connector_ids
                    else "disabled",
                    capabilities=tuple(
                        CapabilityPermissionState(
                            capability_kind=capability.capability_kind,
                            capability_key=capability.capability_key,
                            status="enabled"
                            if (capability.capability_kind, capability.capability_key)
                            in granted
                            else "disabled",
                        )
                        for capability in capabilities
                    ),
                )
            )
        return ConfigurationSucceeded(
            state=ConnectorConfigurableState(
                connector=request.connector,
                exposure=await self._exposure.get(exposure_key(key)),
                capabilities=tuple(capabilities),
                capability_description=override.model_dump(exclude={"key"}),
                group_permissions=tuple(permissions),
            )
        )
