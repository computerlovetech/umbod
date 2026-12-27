from copy import deepcopy
from dataclasses import replace
from json import dumps

from fastmcp.tools import InputRequiredToolResult, Tool, ToolResult
from mcp.types import TextContent
from pydantic import JsonValue

from umbod.core.connectors.sdk import SdkFailureCode, SdkToolFailure, SdkToolResult
from umbod.core.connectors.sdk.draft_validation.models import DeclaredOutputSchema, ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.responses import (
    ConnectorMetadataExtensions, ToolErrorDetails, ToolResponseMetadataFactory,
)
from umbod.mcp.responses.adapter import GuidedToolResponseAdapter


_MESSAGES = {
    SdkFailureCode.INVALID_INPUT: "The service rejected the input. Check the supplied values.",
    SdkFailureCode.NOT_FOUND: "The requested resource is unavailable. Check the reference and access.",
    SdkFailureCode.CONFLICT: "The operation conflicts with the current state. Review the latest data.",
    SdkFailureCode.DEPENDENCY_UNAVAILABLE: "A required service is unavailable. Check its availability.",
    SdkFailureCode.RATE_LIMITED: "The service has limited requests. Check its rate limit and wait for capacity.",
    SdkFailureCode.PERMISSION_DENIED: "The service denied access. Ask an administrator to check the connector's permissions.",
    SdkFailureCode.BUSINESS_RULE_REJECTED: "The service rejected the operation. Check the business prerequisites.",
}


def sdk_output_schema(descriptor: SdkCapabilityDescriptor) -> dict[str, JsonValue]:
    tool = descriptor.capability.declaration
    if not isinstance(tool, ValidatedToolSnapshot):
        raise ValueError("Expected an SDK tool declaration")
    output = tool.output_schema
    return {
        "type": "object",
        "properties": {"result": deepcopy(output.json_schema) if isinstance(output, DeclaredOutputSchema) else {}},
        "required": ["result"],
        "additionalProperties": False,
    }


def sdk_identity(descriptor: SdkCapabilityDescriptor) -> dict[str, str]:
    ref = descriptor.permission_ref
    return {"connector_id": ref.connector_id, "operation_name": ref.capability_key}


def sdk_response_adapter(
    factory: ToolResponseMetadataFactory, tool: Tool, descriptor: SdkCapabilityDescriptor,
) -> GuidedToolResponseAdapter:
    extensions = ConnectorMetadataExtensions.model_validate({
        "computerlove.tech/umbod/connector": {"schema_version": 1, **sdk_identity(descriptor)},
    })
    return GuidedToolResponseAdapter(replace(factory, extensions=extensions), tool)


def sdk_tool_response(
    result: SdkToolResult | InputRequiredToolResult, adapter: GuidedToolResponseAdapter,
) -> ToolResult:
    if isinstance(result, InputRequiredToolResult):
        return result
    if isinstance(result, SdkToolFailure):
        return adapter.reported_failure(ToolErrorDetails(
            code=f"sdk_{result.code.value}", message=_MESSAGES[result.code], issues=(),
        ))
    text = result if isinstance(result, str) else dumps(result, allow_nan=False, ensure_ascii=True)
    return ToolResult(content=[TextContent(type="text", text=text)], structured_content={"result": result})
