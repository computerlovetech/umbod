from collections.abc import Mapping

from umbod.core.permissions import AssignablePermissionTargets
from umbod.core.permissions.domain import AssignableConnectorPermissionTarget, DirectOnlyConnectorTarget
from umbod.rest.mcp_permissions.assignable_reads import PreparedAssignableState
from umbod.rest.mcp_permissions.schemas import (
    AssignableCapabilityPermissionTargetResponse,
    AssignableConnectorPermissionTargetResponse,
    AssignableExposureResponse,
    AssignablePermissionTargetsResponse,
)


def assignable_permission_targets_response(
    targets: AssignablePermissionTargets,
    connector_icons: Mapping[str, str],
    state: PreparedAssignableState,
) -> AssignablePermissionTargetsResponse:
    def target(connector: AssignableConnectorPermissionTarget) -> AssignableConnectorPermissionTargetResponse:
        direct_only = isinstance(connector, DirectOnlyConnectorTarget)
        return AssignableConnectorPermissionTargetResponse(
            connector_id=connector.connector_id,
            display_name=connector.display_name,
            icon_url=connector_icons.get(connector.connector_id, ""),
            exposure=AssignableExposureResponse(
                revision=state.revisions.get(f"connector:{connector.connector_id}", 0),
                default_mode="direct" if direct_only else state.default_mode,
            ),
            direct_only=direct_only,
        )

    return AssignablePermissionTargetsResponse(
        connectors=[target(connector) for connector in targets.connectors],
        capabilities=[
            AssignableCapabilityPermissionTargetResponse.model_validate(capability, from_attributes=True)
            for capability in targets.capabilities
        ],
    )
