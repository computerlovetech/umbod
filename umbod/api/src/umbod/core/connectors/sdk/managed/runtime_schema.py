from umbod_sdk.connectors.api.schema_policy import base_schema_supported, tool_input_schema_supported

from ..draft_validation.models import ValidatedPromptSnapshot, ValidatedToolSnapshot


def capability_input_supported(declaration: ValidatedToolSnapshot | ValidatedPromptSnapshot) -> bool:
    if isinstance(declaration, ValidatedToolSnapshot) and not declaration.upload:
        return tool_input_schema_supported(declaration.input_schema)
    return base_schema_supported(declaration.input_schema)
