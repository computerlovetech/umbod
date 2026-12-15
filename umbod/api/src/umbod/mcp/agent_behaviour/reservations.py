from fastmcp.exceptions import ToolError

from umbod.core.capabilities.tools.names import mangle_public_tool_name
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES
from umbod.mcp.portable_draft_names import PORTABLE_DRAFT_CHANGE_TOOL_NAMES


DIAGNOSTIC_TOOL_NAME = "report_diagnostic"
_ADMIN_TOOL_NAMES = {"admin_discover", "admin_inspect", "admin_apply", "connector_setup_action"}
_RETIRED_SETUP_NAMES = {"connector_inspect_setup", "connector_prepare_setup", "connector_get_setup_status"}
_RESERVED_BUILTIN_TOOL_NAMES = (
    PORTABLE_DRAFT_CHANGE_TOOL_NAMES | FILESYSTEM_TOOL_NAMES | {DIAGNOSTIC_TOOL_NAME}
    | _ADMIN_TOOL_NAMES | _RETIRED_SETUP_NAMES
)


def connector_tool_name_available(prefix: str, operation: str, *, additional_reserved_names: frozenset[str]) -> bool:
    names = {operation, mangle_public_tool_name(prefix, operation)}
    return not operation.startswith("portable.") and names.isdisjoint(_RESERVED_BUILTIN_TOOL_NAMES | additional_reserved_names)


def ensure_connector_tool_name_available(prefix: str, operation: str, *, additional_reserved_names: frozenset[str]) -> None:
    if not connector_tool_name_available(prefix, operation, additional_reserved_names=additional_reserved_names):
        raise ToolError("public_tool_name_conflict")
