from hashlib import sha256
from re import fullmatch, sub
from uuid import UUID


SDK_PUBLIC_TOOL_PREFIX = "sdk."
SDK_CODE_FUNCTION_PREFIX = "umbod_sdk_"


def sdk_tool_is_addressable(operation_name: str) -> bool:
    return fullmatch(r"[A-Za-z0-9_-]{1,86}", operation_name) is not None


def _stem(value: str) -> str:
    return sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()


def sdk_tool_label(operation_name: str) -> str:
    words = sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", operation_name)
    return _stem(words).replace("_", " ").capitalize() or operation_name


def sdk_public_tool_name(connector_id: UUID, declared_connector_id: str, operation_name: str) -> str:
    if not sdk_tool_is_addressable(operation_name):
        raise ValueError("Unsupported SDK tool name")
    operation = _stem(operation_name) or "operation"
    qualifier = sha256(connector_id.bytes + operation_name.encode("ascii")).hexdigest()[:16]
    budget = 128 - len(f"{SDK_CODE_FUNCTION_PREFIX}_{operation}_{qualifier}")
    connector = (_stem(declared_connector_id) or "connector")[:budget].rstrip("_")
    return f"{SDK_PUBLIC_TOOL_PREFIX}{connector}.{operation}.{qualifier}"
