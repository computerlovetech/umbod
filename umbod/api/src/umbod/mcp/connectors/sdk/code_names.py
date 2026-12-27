from uuid import UUID

from umbod.core.connectors.sdk.managed.tool_names import SDK_CODE_FUNCTION_PREFIX, SDK_PUBLIC_TOOL_PREFIX, sdk_public_tool_name


UPLOAD_SUBMIT_PREFIX = "sdk-upload."


def managed_tool_name(name: str) -> bool:
    return name.startswith((SDK_PUBLIC_TOOL_PREFIX, UPLOAD_SUBMIT_PREFIX))


def sdk_code_function(connector_id: UUID, declared_connector_id: str, operation_name: str) -> str:
    route = sdk_public_tool_name(connector_id, declared_connector_id, operation_name)
    return SDK_CODE_FUNCTION_PREFIX + route.removeprefix(SDK_PUBLIC_TOOL_PREFIX).replace(".", "_")
