from re import fullmatch
from uuid import UUID


def portable_tool_is_addressable(operation_name: str) -> bool:
    return fullmatch(r"[A-Za-z0-9_-]{1,86}", operation_name) is not None


def portable_public_tool_name(connector_id: UUID, operation_name: str) -> str:
    if not portable_tool_is_addressable(operation_name):
        raise ValueError("Unsupported portable tool name")
    return f"portable.{connector_id.hex}.{operation_name}"
