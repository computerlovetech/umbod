from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from mcp.types import ListToolsRequest, TextContent, ToolAnnotations
from pydantic import PrivateAttr, TypeAdapter

from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, PendingDownstreamSetup, RegisteredDownstreamSetup,
)
from umbod.core.connectors.portable.setup import (
    NeedsAttention, Ready, SetupFailure, SetupStatus, WaitingForUser,
)
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.responses.progress import operation_completed, operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import BuiltinToolRejected
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .administrator.operation_results import OperationResult
from .connector_setup_contracts import (
    CONNECTOR_SETUP_TOOL_NAMES, DOWNSTREAM_INPUT, DOWNSTREAM_OUTPUT, DOWNSTREAM_STATUS_OUTPUT,
    GET_SETUP_STATUS, PREPARE_INPUT, PREPARE_OUTPUT, PREPARE_SETUP, PRESENT_REVIEW_LINK, RECOVER_PREPARE,
    STATUS_INPUT, STATUS_OUTPUT, AttentionOutput, DownstreamAttentionOutput, PrepareDownstreamMcp,
    PrepareSetupInput, ReadyOutput, RegisteredOutput, SetupRequest, SetupStatusInput, SetupStatusOutput, WaitingOutput,
)
from .connector_setup_operations import ConnectorSetupResult
from .portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES


_STOP_CANCELLED = "Stop this setup. Do not start a replacement without a new user request."
_INSPECT_CONNECTOR = "Inspect the current connector and target before proposing another setup. Never overwrite an existing binding."
_NOT_FOUND = "No setup request is available for that identifier."
_FAILURES = {
    "not_found": (_NOT_FOUND, RetryAdvice.AFTER_CORRECTION),
    "downstream_ineligible": ("Check the proposed HTTPS MCP endpoint, name, description, prefix and proxy path. Do not include secrets.", RetryAdvice.AFTER_CORRECTION),
    "ineligible": ("Inspect the unpublished connector, active revision and unconfigured targets. Check configuration against the declared fields and omit it if already saved.", RetryAdvice.AFTER_CORRECTION),
    "idempotency_conflict": ("This idempotency key belongs to a different proposal. Check status by the original key rather than retrying with changed inputs.", RetryAdvice.AFTER_CORRECTION),
    "unavailable": ("Setup storage is temporarily unavailable. Restore access and retry the status read before repeating a preparation.", RetryAdvice.AFTER_BACKOFF),
    "write_unconfirmed": ("Umbod could not confirm the setup request was recorded.", RetryAdvice.INSPECT_BEFORE_RETRY),
}


class SetupAccess(Protocol):
    def has_author(self) -> bool: ...

    async def discoverable(self) -> bool: ...


def _failure(code: str) -> BuiltinToolRejected:
    message, retry = _FAILURES[code]
    return BuiltinToolRejected(message, details=ToolErrorDetails(code=f"connector_setup_{code}", message=message, issues=()), retry=retry)


type ConnectorSetupStatus = SetupStatus | PendingDownstreamSetup | RegisteredDownstreamSetup | ClosedDownstreamSetup

_REGISTERED = "Registered means only that the connector was saved. It does not confirm OAuth completion, account connection, discovery or publication."


def _status_payload(result: ConnectorSetupStatus, workspace_origin: str) -> tuple[SetupStatusOutput, str]:
    match result:
        case PendingDownstreamSetup() | WaitingForUser():
            setup_id, expires_at = result.setup_id, result.expires_at
            path = "setup/mcp" if isinstance(result, PendingDownstreamSetup) else "setup"
            url = f"{workspace_origin}/{path}/{setup_id}"
            return (
                WaitingOutput(setup_id=setup_id, expires_at=expires_at, status="waiting_for_user", review_url=url),
                f"{PRESENT_REVIEW_LINK} {url}\nWhen the user returns, call connector_get_setup_status with request.operation read_setup and the returned setup_id; do not poll continuously.",
            )
        case RegisteredDownstreamSetup():
            return (
                RegisteredOutput(
                    setup_id=result.setup_id, expires_at=result.expires_at, status="registered",
                    connector_id=result.connector_id, authorization_mode=result.authorization_mode,
                ),
                _REGISTERED,
            )
        case ClosedDownstreamSetup():
            action = _STOP_CANCELLED if result.reason == "cancelled" else "Inspect Administration and ask the user before proposing a new connector."
            return (
                DownstreamAttentionOutput(
                    setup_id=result.setup_id, expires_at=result.expires_at, status="needs_attention",
                    reason=result.reason, next_action=action,
                ),
                f"Setup needs attention ({result.reason}). {action}",
            )
        case Ready(setup_id=setup_id, expires_at=expires_at):
            return (
                ReadyOutput(setup_id=setup_id, expires_at=expires_at, status="ready"),
                "This request saved the target and that exact binding is still current. Continue with any remaining setup. This does not confirm the connector is published or tested.",
            )
        case NeedsAttention(setup_id=setup_id, expires_at=expires_at, reason=reason):
            action = _STOP_CANCELLED if reason == "cancelled" else _INSPECT_CONNECTOR
            return (
                AttentionOutput(setup_id=setup_id, expires_at=expires_at, status="needs_attention", reason=reason, next_action=action),
                f"Setup needs attention ({reason}). {action}",
            )


class ConnectorSetupTool[Command: PrepareSetupInput | SetupStatusInput](Tool):
    _access: SetupAccess = PrivateAttr()
    _output: type[OperationResult] = PrivateAttr()
    _input: TypeAdapter[SetupRequest[Command]] = PrivateAttr()
    _workspace_origin: str = PrivateAttr()
    _execute: Callable[[Command], Awaitable[ConnectorSetupResult]] = PrivateAttr()

    def __init__(
        self, name: str, description: str, command: TypeAdapter[SetupRequest[Command]], output: type[OperationResult], access: SetupAccess,
        workspace_origin: str, execute: Callable[[Command], Awaitable[ConnectorSetupResult]], *, read_only: bool,
    ) -> None:
        super().__init__(
            name=name, description=description, parameters={"type": "object", **command.json_schema()},
            output_schema=output.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=read_only, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        )
        self._access = access
        self._input = command
        self._output = output
        self._workspace_origin = workspace_origin
        self._execute = execute

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        if not self._access.has_author():
            raise _failure("not_found")
        command = self._input.validate_python(arguments).request
        operation_started()
        try:
            result = await self._execute(command)
        except SettingsStorageUnavailable:
            operation_rejected_before_work()
            raise _failure("unavailable") from None
        if isinstance(result, SetupFailure):
            if result.code != "write_unconfirmed":
                operation_rejected_before_work()
            if result.code == "ineligible" and isinstance(command, PrepareDownstreamMcp):
                raise _failure("downstream_ineligible")
            raise _failure(result.code)
        operation_completed()
        payload, guidance = _status_payload(result, self._workspace_origin)
        response = self._output(operation=command.operation, result=payload)
        return ToolResult(
            content=[TextContent(type="text", text=response.model_dump_json()), TextContent(type="text", text=guidance)],
            structured_content=response.model_dump(mode="json"),
        )


_PREPARE_DESCRIPTION = (
    "Prepare browser review. Set request.operation to prepare_downstream_mcp with endpoint_url (public HTTPS MCP URL including its non-secret path), "
    "display_name, capability_description, tool_name_prefix, public_path and a fresh UUID idempotency_key. "
    "Fill in all non-secret fields yourself using the user's intent and verified server details. "
    "The user chooses authentication and shared or personal access in the browser. "
    "Do not send credentials or authentication options. Preparation does not register, configure, publish or contact the service. "
    f"{PRESENT_REVIEW_LINK} {RECOVER_PREPARE}"
)
_STATUS_DESCRIPTION = (
    "Set request.operation to read_setup with setup_id or recover_setup with the original idempotency_key. Supply exactly one identifier. "
    f"Check when the user returns or to reconcile an uncertain preparation; do not poll continuously. {_REGISTERED}"
)


class ConnectorAuthoringVisibility(Middleware):
    def __init__(self, access: SetupAccess) -> None:
        self._access = access

    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        if not self._access.has_author():
            hidden = CONNECTOR_SETUP_TOOL_NAMES | PORTABLE_DRAFT_TOOL_NAMES
            return [tool for tool in tools if tool.name not in hidden]
        if await self._access.discoverable():
            return tools
        return [_downstream_only(tool) for tool in tools if tool.name not in PORTABLE_DRAFT_TOOL_NAMES]


def _downstream_only(tool: Tool) -> Tool:
    if tool.name == PREPARE_SETUP:
        return tool.model_copy(update={
            "description": _PREPARE_DESCRIPTION, "parameters": DOWNSTREAM_INPUT.json_schema(),
            "output_schema": DOWNSTREAM_OUTPUT.model_json_schema(),
        })
    if tool.name == GET_SETUP_STATUS:
        return tool.model_copy(update={
            "description": _STATUS_DESCRIPTION, "output_schema": DOWNSTREAM_STATUS_OUTPUT.model_json_schema(),
        })
    return tool


def register_connector_setup(
    server: FastMCP, registrar: McpObservedToolRegistrar, access: SetupAccess,
    prepare: Callable[[PrepareSetupInput], Awaitable[ConnectorSetupResult]],
    status: Callable[[SetupStatusInput], Awaitable[ConnectorSetupResult]], workspace_origin: str,
) -> None:
    tools = (
        ConnectorSetupTool(
            PREPARE_SETUP,
            f"{_PREPARE_DESCRIPTION} Alternatively, set request.operation to prepare_portable_http for one unconfigured declared HTTP target on an unpublished portable connector. "
            "From the submission response, copy connector_id, set expected_active_revision_id to active_revision_id and choose target_id from eligible_target_ids. "
            "Include a public HTTPS origin, authentication_type (none or bearer) and a fresh UUID idempotency_key in request. "
            "For an unconfigured connector, prefill configuration with every known non-secret manifest setting as a string. Leave unknown fields for browser review. Never send secrets. "
            "This does not configure or publish the connector, grant access, or contact the service.",
            PREPARE_INPUT, PREPARE_OUTPUT, access, workspace_origin, prepare, read_only=False,
        ),
        ConnectorSetupTool(
            GET_SETUP_STATUS,
            f"{_STATUS_DESCRIPTION} For portable HTTP, ready means the saved binding is still current, not that it matches the proposal, is published, or was tested.",
            STATUS_INPUT, STATUS_OUTPUT, access, workspace_origin, status, read_only=True,
        ),
    )
    for tool in tools:
        registrar.register_tool(tool, result_is_error=tool_result_is_error, operation_names=frozenset(), builtin_response=True)
