from typing import Literal

from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.core.administrator import ConnectorInventoryEntry, ObservedUserMatches
from umbod.core.administrator.connector_configuration import ConnectorConfigurableState
from umbod.core.administrator.models import PortableReference
from umbod.core.administrator.connector_configuration.models import CapabilityState
from umbod.core.connectors.downstream_mcp.personal.tools.activation import PersonalTools
from umbod.core.connectors.portable.managed.administration import PortableRuntimeDiagnostic
from umbod.core.publishing import PublishState
from umbod.core.tool_exposure import ExposureState
from umbod.core.administrator.grant_assignments import GroupGrantAssignments
from umbod.core.filesystem.namespaces import SharedNamespaceView
from umbod.core.groups.models import Group
from umbod.core.mcp_registry import RegistryPage
from umbod.core.permissions.domain import (
    AssignablePermissionTargets,
    GroupPermissionSet,
)


class AdminResponse[Payload](Model):
    result: Payload


class OperationResult[Operation: str, Payload](Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Operation
    result: Payload


class AppliedGroupPermissions(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    status: Literal["applied"] = "applied"


class DeletedGroup(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    deleted: Literal[True]


class PortableState(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector: PortableReference
    exposure: ExposureState
    publication_state: PublishState
    ready: bool
    can_publish: bool
    can_enable: bool
    diagnostic: PortableRuntimeDiagnostic
    capabilities: tuple[CapabilityState, ...]


class InspectedConnector(ConnectorConfigurableState):
    publication_state: PublishState
    can_publish: bool
    diagnostic: Literal[
        "ready", "unavailable", "not_configured", "invalid_configuration",
        "discovery_required", "oauth_setup_required", "tool_name_conflict",
    ]


PublicationChanged = OperationResult[Literal["set_connector_publication"], InspectedConnector | PortableState]
ConnectorList = OperationResult[
    Literal["list_connectors"], tuple[ConnectorInventoryEntry, ...]
]
GroupList = OperationResult[Literal["list_groups"], tuple[Group, ...]]
PermissionTargets = OperationResult[
    Literal["list_permission_targets"], AssignablePermissionTargets
]
RegistryMatches = OperationResult[Literal["search_mcp_registry"], RegistryPage]
UserMatches = OperationResult[Literal["search_users"], ObservedUserMatches]
NamespaceList = OperationResult[Literal["list_namespaces"], list[SharedNamespaceView]]
ConnectorConfiguration = OperationResult[
    Literal["read_connector_configuration"], InspectedConnector | PortableState
]
GroupPermissions = OperationResult[
    Literal["read_group_permissions"], GroupPermissionSet | GroupGrantAssignments
]
ConnectorUpdated = OperationResult[
    Literal["update_connector_configuration"], ConnectorConfigurableState | PortableState
]
PermissionsUpdated = OperationResult[
    Literal["update_group_permissions"], AppliedGroupPermissions
]
GroupCreated = OperationResult[Literal["create_group"], Group]
GroupUpdated = OperationResult[Literal["update_group"], Group]
GroupDeleted = OperationResult[Literal["delete_group"], DeletedGroup]
NamespaceCreated = OperationResult[Literal["create_namespace"], SharedNamespaceView]
NamespaceUpdated = OperationResult[Literal["update_namespace"], SharedNamespaceView]

DiscoverResult = (
    ConnectorList | GroupList | PermissionTargets | RegistryMatches | UserMatches | NamespaceList
)
PersonalToolsReviewed = OperationResult[Literal["read_personal_tools"], PersonalTools]
PersonalToolsUpdated = OperationResult[Literal["update_personal_tools"], PersonalTools]
InternalExposureRead = OperationResult[Literal["read_internal_tool_exposure"], ExposureState]
InternalExposureUpdated = OperationResult[Literal["update_internal_tool_exposure"], ExposureState]
InspectResult = ConnectorConfiguration | GroupPermissions | PersonalToolsReviewed | InternalExposureRead
ApplyResult = (
    ConnectorUpdated | PersonalToolsUpdated | PublicationChanged | PermissionsUpdated | GroupCreated | GroupUpdated | GroupDeleted
    | NamespaceCreated | NamespaceUpdated | InternalExposureUpdated
)
