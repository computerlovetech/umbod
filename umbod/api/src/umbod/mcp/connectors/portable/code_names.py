from uuid import UUID

from umbod.core.connectors.portable.managed.tool_names import portable_tool_is_addressable


PORTABLE_CODE_FUNCTION_PREFIX = "umbod_portable_"


def portable_code_function(connector_id: UUID, operation_name: str) -> str:
    if not portable_tool_is_addressable(operation_name):
        raise ValueError("Unsupported portable tool name")
    return f"{PORTABLE_CODE_FUNCTION_PREFIX}{connector_id.hex}_{operation_name.encode('ascii').hex()}"
