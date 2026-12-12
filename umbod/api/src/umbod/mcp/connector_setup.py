from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastmcp import FastMCP
from fastmcp.tools import Tool, ToolResult
from mcp.types import TextContent, ToolAnnotations
from pydantic import PrivateAttr, TypeAdapter

from umbod.core.connectors.portable.setup import (
    NeedsAttention, Ready, SetupFailure, SetupResult, SetupStatus, WaitingForUser,
)
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.hosting.config import validate_site_origin
from umbod.mcp.responses.progress import operation_completed, operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import BuiltinToolRejected
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .administrator.operation_results import OperationResult
from .connector_setup_contracts import (
    CONNECTOR_SETUP_TOOL_NAMES, GET_SETUP_STATUS, PREPARE_INPUT, PREPARE_OUTPUT, PREPARE_SETUP,
    PRESENT_REVIEW_LINK, RECOVER_PREPARE, STATUS_INPUT, STATUS_OUTPUT, AttentionOutput,
    PrepareSetupInput, ReadyOutput, SetupRequest, SetupStatusInput, SetupStatusOutput, WaitingOutput,
)
from .portable_drafts import PortableDraftVisibility


_STOP_CANCELLED = "Stop this setup. Do not start a replacement without a new user request."
_INSPECT_CONNECTOR = "Inspect the current connector and target before proposing another setup. Never overwrite an existing binding."
_NOT_FOUND = "No setup request is available for that identifier."
_FAILURES = {
    "not_found": (_NOT_FOUND, RetryAdvice.AFTER_CORRECTION),
    "ineligible": ("This target is not eligible. Inspect the unpublished connector, its current active revision and unconfigured targets.", RetryAdvice.AFTER_CORRECTION),
    "idempotency_conflict": ("This idempotency key belongs to a different proposal. Check status by the original key rather than retrying with changed inputs.", RetryAdvice.AFTER_CORRECTION),
    "unavailable": ("Setup storage is temporarily unavailable. Restore access and retry the status read before repeating a preparation.", RetryAdvice.AFTER_BACKOFF),
    "write_unconfirmed": ("Umbod could not confirm the setup request was recorded.", RetryAdvice.INSPECT_BEFORE_RETRY),
}


class SetupAccess(Protocol):
    async def check_access(self) -> bool: ...

    async def discoverable(self) -> bool: ...


def _failure(code: str) -> BuiltinToolRejected:
    message, retry = _FAILURES[code]
    return BuiltinToolRejected(message, details=ToolErrorDetails(code=f"connector_setup_{code}", message=message, issues=()), retry=retry)


def _status_payload(result: SetupStatus, workspace_origin: str) -> tuple[SetupStatusOutput, str]:
    match result:
        case WaitingForUser(setup_id=setup_id, expires_at=expires_at):
            url = f"{workspace_origin}/setup/{setup_id}"
            return (
                WaitingOutput(setup_id=setup_id, expires_at=expires_at, status="waiting_for_user", review_url=url),
                f"{PRESENT_REVIEW_LINK} {url}\nWhen the user returns, call connector_get_setup_status with request.operation read_setup and the returned setup_id; do not poll continuously.",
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
    _execute: Callable[[Command], Awaitable[SetupResult]] = PrivateAttr()

    def __init__(
        self, name: str, description: str, command: TypeAdapter[SetupRequest[Command]], output: type[OperationResult], access: SetupAccess,
        workspace_origin: str, execute: Callable[[Command], Awaitable[SetupResult]], *, read_only: bool,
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
        try:
            allowed = await self._access.check_access()
        except SettingsStorageUnavailable:
            raise _failure("unavailable") from None
        if not allowed:
            raise _failure("not_found")
        command = self._input.validate_python(arguments).request
        operation_started()
        result = await self._execute(command)
        if isinstance(result, SetupFailure):
            if result.code != "write_unconfirmed":
                operation_rejected_before_work()
            raise _failure(result.code)
        operation_completed()
        payload, guidance = _status_payload(result, self._workspace_origin)
        response = self._output(operation=command.operation, result=payload)
        return ToolResult(
            content=[TextContent(type="text", text=response.model_dump_json()), TextContent(type="text", text=guidance)],
            structured_content=response.model_dump(mode="json"),
        )


def register_connector_setup(
    server: FastMCP, registrar: McpObservedToolRegistrar, access: SetupAccess,
    prepare: Callable[[PrepareSetupInput], Awaitable[SetupResult]],
    status: Callable[[SetupStatusInput], Awaitable[SetupResult]], site_base_url: str,
) -> None:
    workspace_origin = validate_site_origin(site_base_url)
    tools = (
        ConnectorSetupTool(
            PREPARE_SETUP,
            "Prepare browser review. Set request.operation to prepare_portable_http for one unconfigured declared HTTP target on an unpublished portable connector. "
            "From Local submission, copy connector_id, set expected_active_revision_id to active_revision_id and choose target_id from eligible_target_ids. "
            "Include a public HTTPS origin, authentication_type (none or bearer) and a fresh UUID idempotency_key in request. "
            "This does not configure or publish the connector, grant access, or contact the service. "
            f"{PRESENT_REVIEW_LINK} {RECOVER_PREPARE}",
            PREPARE_INPUT, PREPARE_OUTPUT, access, workspace_origin, prepare, read_only=False,
        ),
        ConnectorSetupTool(
            GET_SETUP_STATUS,
            "Set request.operation to read_setup with setup_id or recover_setup with the original idempotency_key. Supply exactly one identifier. "
            "Check when the user returns or to reconcile an uncertain preparation; do not poll continuously. "
            "Ready means the saved binding is still current, not that it matches the proposal, is published, or was tested.",
            STATUS_INPUT, STATUS_OUTPUT, access, workspace_origin, status, read_only=True,
        ),
    )
    for tool in tools:
        registrar.register_tool(tool, result_is_error=tool_result_is_error, operation_names=frozenset(), builtin_response=True)
    server.add_middleware(PortableDraftVisibility(access.discoverable, CONNECTOR_SETUP_TOOL_NAMES))
