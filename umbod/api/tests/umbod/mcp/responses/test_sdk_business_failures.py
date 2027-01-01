import pytest
from mcp.types import CallToolResult, TextContent

from umbod.core.connectors.sdk import SdkFailureCode, SdkToolFailure
from umbod.http_metadata import request_id_context
from umbod.mcp.connectors.sdk.responses import sdk_tool_response
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY, GuidedToolResponseAdapter
from umbod.mcp.responses.progress import operation_started


@pytest.mark.parametrize(
    "code", list(SdkFailureCode), ids=[code.value for code in SdkFailureCode]
)
def test_started_sdk_business_failure_reports_unknown_state_without_success_payload(
    adapter: GuidedToolResponseAdapter,
    code: SdkFailureCode,
) -> None:
    request_id = "sdk-request-7c81e4"
    with request_id_context(request_id), adapter.invocation_context():
        operation_started()
        result = sdk_tool_response(SdkToolFailure(code), adapter).to_mcp_result()

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert result.structured_content is None
    assert result.meta is not None
    metadata = result.meta[RESPONSE_METADATA_KEY]
    assert metadata["request_id"] == request_id
    guidance = metadata["guidance"]
    assert guidance["outcome"] == "failure"
    assert guidance["operation_state"] == "unknown"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    error = guidance["error"]
    assert error["code"] == f"sdk_{code.value}"
    message = error["message"]
    assert isinstance(message, str) and message.strip()

    visible = "\n".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )
    assert request_id in visible
    assert error["code"] in visible
    assert message in visible
    assert "failure" in visible
    assert "unknown" in visible
    assert "inspect_before_retry" in visible
    assert "Do not retry automatically" in visible
