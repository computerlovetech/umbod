from collections.abc import Mapping

from umbod.core.tool_exposure import ExposureState
from umbod.rest.mcp_permissions.assignable_reads import ExposureProjection
from umbod.rest.mcp_permissions.schemas import (
    ConnectorExposureTargetResponse,
    DescribedCapabilityTargetResponse,
    AssignableCapabilityPermissionTargetResponse,
    AssignableConnectorPermissionTargetResponse,
    AssignablePermissionTargetsResponse,
    UpdateGroupPermissionsApiRequest,
)
from umbod.core.permissions.domain import ConnectorPermissionPatch, GroupExposureUpdate
from umbod.core.permissions import (
    AssignablePermissionTargets,
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
)


def assignable_permission_targets_response(
    targets: AssignablePermissionTargets,
    connector_icons: Mapping[str, str],
    exposure: ExposureProjection,
) -> AssignablePermissionTargetsResponse:
    def target(connector_id: str, display_name: str) -> AssignableConnectorPermissionTargetResponse:
        icon_url = connector_icons.get(connector_id, "")
        if exposure == "omitted":
            return AssignableConnectorPermissionTargetResponse(
                connector_id=connector_id, display_name=display_name, icon_url=icon_url,
            )
        return ConnectorExposureTargetResponse(
            connector_id=connector_id, display_name=display_name, icon_url=icon_url,
            exposure=exposure.states.get(f"connector:{connector_id}", ExposureState.direct()),
            direct_only=connector_id in exposure.direct_only,
        )

    capability_response = (
        AssignableCapabilityPermissionTargetResponse if exposure == "omitted" else DescribedCapabilityTargetResponse
    )
    return AssignablePermissionTargetsResponse(
        connectors=[
            target(connector.connector_id, connector.display_name)
            for connector in targets.connectors
        ],
        capabilities=[
            capability_response.model_validate(capability, from_attributes=True)
            for capability in targets.capabilities
        ],
    )


def connector_permission_patch(
    request: UpdateGroupPermissionsApiRequest,
) -> ConnectorPermissionPatch:
    return ConnectorPermissionPatch(
        connectors=tuple(
            ConnectorPermissionUpdate(
                connector_id=connector.connector_id,
                permission_status=connector.permission_status,
            )
            for connector in request.connectors
        ),
        capabilities=tuple(
            CapabilityPermissionUpdate(
                capability=ConnectorCapabilityRef(
                    connector_id=item.connector_id,
                    capability_kind=item.capability_kind,
                    capability_key=item.capability_key,
                ),
                permission_status=item.permission_status,
            )
            for item in request.capabilities
        ),
        exposures=tuple(
            GroupExposureUpdate(item.connector_id, item.expected_revision, item.mode)
            for item in request.exposures
        ),
    )
