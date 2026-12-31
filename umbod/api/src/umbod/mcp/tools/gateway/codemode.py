from typing import Annotated

from umbod.mcp.tools.registration import McpObservedToolRegistrar

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from pydantic import Field

from umbod.mcp.authorization import bind_platform_tool
from umbod.mcp.connectors.approval import codemode_invocation_scope
from umbod.mcp.tools.gateway.sandbox import (
    FastMcpMontyCodeModeAdapter,
)
from umbod.mcp.tools.gateway.dependencies import (
    get_allowed_connector_tool_refs,
    get_tool_exposure_runtime,
)

CodeInput = Annotated[
    str,
    Field(
        description="Python code that composes accessible connector tools by generated name."
    ),
]

CODEMODE_SEARCH_DESCRIPTION = (
    "Search for connector tools available to the current user. Use this before answering or acting "
    "whenever a request may require an external service, account, business system, live data, or an "
    "unfamiliar capability. Available connectors may support data retrieval, communication, scheduling, "
    "documents, project management, CRM, travel, and other configured integrations. Search by the user's "
    "goal and domain instead of guessing tool names. Results include executable tool names and input schemas."
)
CODEMODE_EXECUTE_DESCRIPTION = (
    "Execute sandboxed Python using accessible connector tools. "
    "Before writing code, use search_tools to "
    "discover required tool names and schemas unless they were already returned in this conversation. Use "
    "code_function_name as the Python function when present, otherwise use tool_name. Pass inputs as "
    "keyword arguments, use **mapping for keys that are not Python identifiers or are reserved words, "
    "and call with no arguments for empty inputs. Always "
    "follow each input_schema. Search again when a required "
    "capability or argument is unclear."
)


async def execute_code(
    code: CodeInput,
) -> ToolResult:
    registry = get_tool_exposure_runtime()
    allowed_tool_refs = get_allowed_connector_tool_refs()
    adapter: FastMcpMontyCodeModeAdapter = registry.code_mode_adapter
    with codemode_invocation_scope():
        result = await adapter.execute(code, registry, allowed_tool_refs)
    return ToolResult(structured_content=result.model_dump(mode="json"))


def code_execution_result_is_error(result: ToolResult) -> bool:
    return (result.structured_content or {}).get("outcome") != "success"


def register_connector_code_mode_tool(
    mcp: FastMCP,
    registrar: McpObservedToolRegistrar,
) -> None:
    tool = registrar.register(
        execute_code,
        auth=None,
        result_is_error=code_execution_result_is_error,
        name="execute_code",
        description=CODEMODE_EXECUTE_DESCRIPTION,
        tags={"connectors", "codemode"},
        meta={"version": "2.0.0"},
    )
    bind_platform_tool(mcp, tool)
