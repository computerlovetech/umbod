from collections.abc import Mapping

from umbod.core.tool_exposure import ExposureState
from umbod.rest.mcp_permissions.assignable_reads import ExposureProjection
from umbod.rest.mcp_permissions.schemas import (
    ConnectorExposureTargetResponse,
    DescribedCapabilityTargetResponse,
    AssignableCapabilityPermissionTargetResponse,
    AssignableConnectorPermissionTargetResponse,
    AssignablePermissionTargetsResponse,
)
from umbod.core.permissions import AssignablePermissionTargets
from umbod.core.permissions.domain import AssignableConnectorPermissionTarget, DirectOnlyConnectorTarget


def assignable_permission_targets_response(
    targets: AssignablePermissionTargets,
    connector_icons: Mapping[str, str],
    exposure: ExposureProjection,
) -> AssignablePermissionTargetsResponse:
    def target(connector: AssignableConnectorPermissionTarget) -> AssignableConnectorPermissionTargetResponse:
        connector_id, display_name = connector.connector_id, connector.display_name
        icon_url = connector_icons.get(connector_id, "")
        if exposure == "omitted":
            return AssignableConnectorPermissionTargetResponse(
                connector_id=connector_id, display_name=display_name, icon_url=icon_url,
            )
        direct_only = isinstance(connector, DirectOnlyConnectorTarget)
        state = exposure.states.get(f"connector:{connector_id}", ExposureState.direct())
        return ConnectorExposureTargetResponse(
            connector_id=connector_id, display_name=display_name, icon_url=icon_url,
            exposure=state.for_deployment(exposure.default_mode, direct_only=direct_only),
            direct_only=direct_only,
        )

    capability_response = (
        AssignableCapabilityPermissionTargetResponse if exposure == "omitted" else DescribedCapabilityTargetResponse
    )
    return AssignablePermissionTargetsResponse(
        connectors=[
            target(connector)
            for connector in targets.connectors
        ],
        capabilities=[
            capability_response.model_validate(capability, from_attributes=True)
            for capability in targets.capabilities
        ],
    )
