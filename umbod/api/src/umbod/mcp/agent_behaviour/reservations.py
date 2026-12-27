from umbod.core.capabilities.tools.names import mangle_public_tool_name
from umbod.mcp.connectors.sdk.code_names import managed_tool_name
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES
from umbod.mcp.sdk_draft_names import SDK_DRAFT_CHANGE_TOOL_NAMES


DIAGNOSTIC_TOOL_NAME = "report_diagnostic"
_ADMIN_TOOL_NAMES = {"admin_discover", "admin_inspect", "admin_apply", "connector_setup_action"}
_RETIRED_SETUP_NAMES = {"connector_inspect_setup", "connector_prepare_setup", "connector_get_setup_status"}
_RESERVED_BUILTIN_TOOL_NAMES = (
    SDK_DRAFT_CHANGE_TOOL_NAMES | FILESYSTEM_TOOL_NAMES | {DIAGNOSTIC_TOOL_NAME}
    | _ADMIN_TOOL_NAMES | _RETIRED_SETUP_NAMES
)


def connector_tool_name_available(prefix: str, operation: str, *, additional_reserved_names: frozenset[str]) -> bool:
    names = {operation, mangle_public_tool_name(prefix, operation)}
    return not managed_tool_name(operation) and names.isdisjoint(_RESERVED_BUILTIN_TOOL_NAMES | additional_reserved_names)
