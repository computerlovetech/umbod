from umbod.core.administrator.connector_configuration import ConfigurationRejected
from umbod.core.responses import RetryAdvice, ToolArgumentIssue, ToolErrorDetails
from umbod.mcp.tools.errors import BuiltinToolRejected


_REJECTION_DETAILS: dict[str, ToolErrorDetails] = {
    "connector_not_found": ToolErrorDetails(
        code="connector_not_found",
        message="The connector was not found.",
        issues=(ToolArgumentIssue(
            field="connector_id",
            reason="connector_not_found",
            correction="Select an existing connector and verify its kind.",
        ),),
    ),
    "personal_tool_revision_required": ToolErrorDetails(
        code="personal_tool_revision_required",
        message="Personal tool activation requires an inspected contract revision.",
        issues=(ToolArgumentIssue(
            field="desired_state.operations",
            reason="personal_tool_revision_required",
            correction="Use read_personal_tools, then update_personal_tools with the selected fingerprint and current revision.",
        ),),
    ),
    "capability_not_found": ToolErrorDetails(
        code="capability_not_found",
        message="A requested capability was not found on the connector.",
        issues=(ToolArgumentIssue(
            field="desired_state.operations",
            reason="capability_not_found",
            correction="Read the connector configuration and select an existing capability.",
        ),),
    ),
    "revision_conflict": ToolErrorDetails(
        code="revision_conflict",
        message="The connector configuration changed concurrently.",
        issues=(ToolArgumentIssue(
            field="desired_state.operations",
            reason="revision_conflict",
            correction="Read the current configuration before preparing updated revisions.",
        ),),
    ),
    "tool_exposure_revision_conflict": ToolErrorDetails(
        code="tool_exposure_revision_conflict",
        message="Tool exposure changed. Inspect the connector and use the current exposure revision.",
        issues=(),
    ),
    "deployment_default_required": ToolErrorDetails(
        code="deployment_default_required",
        message="Keep the deployment mode from read_connector_configuration and change only group overrides.",
        issues=(),
    ),
    "group_instance_changed": ToolErrorDetails(
        code="group_instance_changed",
        message="The group registration changed. Read group grants again and use the current instance_id.",
        issues=(),
    ),
    "unknown_group": ToolErrorDetails(
        code="unknown_group",
        message="Exposure overrides require registered groups. Use exact group IDs from list_groups.",
        issues=(),
    ),
    "direct_tools_required": ToolErrorDetails(
        code="direct_tools_required",
        message="UploadedFile tools require Direct mode, including all group overrides.",
        issues=(),
    ),
    "invalid_provider_key": ToolErrorDetails(
        code="invalid_provider_key",
        message="This connector ID cannot identify a tool provider. Check the ID from list_connectors.",
        issues=(),
    ),
    "duplicate_target": ToolErrorDetails(
        code="duplicate_target",
        message="The desired state contains duplicate configuration targets.",
        issues=(ToolArgumentIssue(
            field="desired_state.operations",
            reason="duplicate_target",
            correction="Provide only one operation for each configuration target.",
        ),),
    ),
}
_GENERIC_REJECTION = ToolErrorDetails(
    code="configuration_rejected",
    message="The connector configuration request was rejected.",
    issues=(),
)


def configuration_rejection_error(result: ConfigurationRejected) -> BuiltinToolRejected:
    details = _REJECTION_DETAILS.get(result.error.code, _GENERIC_REJECTION)
    return BuiltinToolRejected(
        details.message,
        details=details,
        retry=RetryAdvice.AFTER_CORRECTION,
    )


def request_rejection_error(result: ConfigurationRejected) -> BuiltinToolRejected:
    rejection = configuration_rejection_error(result)
    issues = tuple(
        issue.model_copy(
            update={
                "field": "request.connector.connector_id"
                if issue.field == "connector_id"
                else f"request.{issue.field}",
            }
        )
        for issue in rejection.details.issues
    )
    return BuiltinToolRejected(
        rejection.details.message,
        details=rejection.details.model_copy(update={"issues": issues}),
        retry=rejection.retry,
    )
