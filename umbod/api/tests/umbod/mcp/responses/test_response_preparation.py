from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent

from umbod.core.responses import ToolFailureMetadata
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.mcp.responses.rendering import render_failure_guidance
from umbod.mcp.signals import McpInvocationPublisher, McpToolInvocationCompleted, McpToolInvocationFailed
from umbod.mcp.tools import McpObservedToolRegistrar


@pytest.mark.asyncio
@pytest.mark.parametrize(("boundary", "failure"), [
    ("serialized_payload_content", ValueError("SECRET renderer payload")),
    ("render_response_guidance", RuntimeError("SECRET renderer payload")),
    ("wire_conversion", ValueError("SECRET wire payload")),
    ("wire_conversion", AuthorizationError("SECRET authorization failure")),
    ("wire_conversion", MCPError(-32602, "SECRET protocol failure")),
    ("wire_conversion", MCPError(-32021, "SECRET capability failure")),
])
async def test_response_preparation_failure_publishes_one_failure_without_repeating_mutation(
    publisher: McpInvocationPublisher, completion_events: list[McpToolInvocationCompleted],
    monkeypatch: pytest.MonkeyPatch, boundary: str, failure: Exception,
) -> None:
    mutations: list[str] = []

    class FailingWireResult(ToolResult):
        def to_mcp_result(self) -> CallToolResult:
            raise failure

    def fail_projection(*arguments: object, **options: object) -> list[TextContent]:
        raise failure

    def render_before_observation(metadata: ToolFailureMetadata) -> list[TextContent]:
        assert completion_events == []
        return render_failure_guidance(metadata)

    monkeypatch.setattr("umbod.mcp.responses.adapter.render_failure_guidance", render_before_observation)

    async def mutate() -> ToolResult:
        mutations.append("created")
        result_type = FailingWireResult if boundary == "wire_conversion" else ToolResult
        return result_type(
            content="SECRET result content", structured_content={"value": "SECRET result payload"},
            meta={"vendor": "SECRET result metadata"},
        )

    server = FastMCP()
    McpObservedToolRegistrar(server, publisher).register(
        mutate, name="create_filesystem_file", description="Create.", auth=None, builtin_response=True,
    )
    if boundary != "wire_conversion":
        monkeypatch.setattr(f"umbod.mcp.responses.adapter.{boundary}", fail_projection)

    async with Client(server) as client:
        result = await client.call_tool("create_filesystem_file", {}, raise_on_error=False)
    guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
    visible = "\n".join(block.text for block in result.content if isinstance(block, TextContent))

    assert mutations == ["created"]
    assert result.is_error
    assert result.structured_content is None
    assert guidance["operation_state"] == "completed"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    assert guidance["error"]["code"] == "tool_response_contract_invalid"
    assert "Do not retry automatically" in visible
    assert "original parent" in visible
    assert "SECRET" not in repr(result)
    assert len(completion_events) == 1
    assert isinstance(completion_events[0], McpToolInvocationFailed)
    assert completion_events[0].diagnostic.stage == "output"
    assert completion_events[0].diagnostic.reason == "invalid_output"


@pytest.mark.asyncio
async def test_tool_body_capability_error_remains_a_protocol_error(publisher: McpInvocationPublisher) -> None:
    async def require_capability() -> ToolResult:
        raise MCPError(-32021, "Required capability unavailable")

    server = FastMCP()
    McpObservedToolRegistrar(server, publisher).register(
        require_capability, name="builtin", description="Run.", auth=None, builtin_response=True,
    )

    async with Client(server) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("builtin", {}, raise_on_error=False)

    assert raised.value.error.code == -32021


@pytest.mark.asyncio
async def test_failure_renderer_is_not_retried(
    publisher: McpInvocationPublisher, completion_events: list[McpToolInvocationCompleted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendering_attempts: list[ToolFailureMetadata] = []

    def fail_first_render(metadata: ToolFailureMetadata) -> list[TextContent]:
        rendering_attempts.append(metadata)
        if len(rendering_attempts) == 1:
            raise ValueError("renderer unavailable")
        return render_failure_guidance(metadata)

    async def fail_tool() -> ToolResult:
        raise RuntimeError("operation unavailable")

    monkeypatch.setattr("umbod.mcp.responses.adapter.render_failure_guidance", fail_first_render)
    tool = McpObservedToolRegistrar(FastMCP(), publisher).register(
        fail_tool, name="builtin", description="Run.", auth=None, builtin_response=True,
    )

    with pytest.raises(ValueError, match="renderer unavailable"):
        await tool.run({})

    assert len(rendering_attempts) == 1
    assert len(completion_events) == 1
    assert isinstance(completion_events[0], McpToolInvocationFailed)


@pytest.mark.asyncio
async def test_truncated_argument_issues_publish_a_typed_model_visible_notice(
    publisher: McpInvocationPublisher,
) -> None:
    calls: list[str] = []

    async def invoke(
        first: int, second: int, third: int, fourth: int, fifth: int,
        sixth: int, seventh: int, eighth: int, ninth: int,
    ) -> dict[str, Any]:
        calls.append("executed")
        return {"items": [first, second, third, fourth, fifth, sixth, seventh, eighth, ninth]}

    tool = McpObservedToolRegistrar(FastMCP(), publisher).register(
        invoke, name="builtin", description="Validate.", auth=None, builtin_response=True,
    )
    result = await tool.run({
        name: "SECRET invalid value"
        for name in ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth")
    })
    guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
    visible = "\n".join(block.text for block in result.content if isinstance(block, TextContent))

    assert calls == []
    assert result.is_error
    assert guidance["operation_state"] == "not_started"
    assert len(guidance["error"]["issues"]) == 8
    assert guidance["notices"] == [{
        "code": "argument_issues_truncated",
        "message": "Additional issues omitted; correct these fields and retry.",
    }]
    assert guidance["notices"][0]["code"] in visible
    assert guidance["notices"][0]["message"] in visible
    assert "SECRET" not in repr(result)
