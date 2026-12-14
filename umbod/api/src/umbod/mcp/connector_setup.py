from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Any, Protocol

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from mcp.types import ListToolsRequest, TextContent, ToolAnnotations
from pydantic import PrivateAttr, TypeAdapter

from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, PendingDownstreamSetup, RegisteredDownstreamSetup,
)
from umbod.core.connectors.native.setup import NativePending, NativeReady
from umbod.core.connectors.portable.setup import (
    NeedsAttention, Ready, SetupFailure, SetupStatus, WaitingForUser,
)
from umbod.core.connectors.setup import SetupReceipt
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.responses.progress import operation_completed, operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import BuiltinToolRejected
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .administrator.operation_results import OperationResult
from .connector_setup_contracts import (
    CONNECTOR_SETUP_TOOL_NAMES, NON_PORTABLE_INPUT, NON_PORTABLE_OUTPUT, NON_PORTABLE_STATUS_OUTPUT,
    GET_SETUP_STATUS, INSPECT_SETUP, PREPARE_INPUT, PREPARE_OUTPUT, PREPARE_SETUP, PRESENT_REVIEW_LINK, RECOVER_PREPARE,
    STATUS_INPUT, STATUS_OUTPUT, AttentionOutput, DownstreamAttentionOutput, ConfigureDownstreamMcp, ConfigureNative, NativeReference, PrepareDownstreamMcp,
    PrepareSetupInput, ReadyOutput, RegisteredOutput, SetupRequest, SetupStatusInput, SetupStatusOutput, WaitingOutput,
)
from .connector_setup_inspection import (
    NON_PORTABLE_INSPECT_INPUT, NON_PORTABLE_INSPECT_OUTPUT, INSPECT_INPUT, INSPECT_OUTPUT,
    InspectExisting, InspectInput, Inspection, inspection_guidance,
)
from .connector_setup_operations import ConnectorSetupResult
from .portable_draft_names import PORTABLE_DRAFT_TOOL_NAMES


_STOP_CANCELLED = "Stop this setup. Do not start a replacement without a new user request."
_INSPECT_CONNECTOR = "Inspect the current connector setup before proposing another change. Never replace a binding without explicit user intent."
_NOT_FOUND = "No setup request is available for that identifier."
_FAILURES = {
    "connector_missing": ("Check the connector kind and exact ID from list_connectors.", RetryAdvice.AFTER_CORRECTION),
    "not_found": (_NOT_FOUND, RetryAdvice.AFTER_CORRECTION),
    "native_ineligible": ("Check that the installed native connector supports setup. Use its current inspected revision and only declared non-secret settings as strings.", RetryAdvice.AFTER_CORRECTION),
    "downstream_ineligible": ("Check the proposed metadata and authentication. For configure, inspect the current revision and allowed credential actions. Do not include secrets.", RetryAdvice.AFTER_CORRECTION),
    "ineligible": ("Inspect the unpublished connector and active revision. Check settings against declared fields and each distinct target against its permitted action. Propose at least one change.", RetryAdvice.AFTER_CORRECTION),
    "idempotency_conflict": ("This idempotency key belongs to a different proposal. Check status by the original key rather than retrying with changed inputs.", RetryAdvice.AFTER_CORRECTION),
    "unavailable": ("Setup storage is temporarily unavailable. Retry reads after restoring access. Check status before repeating a preparation.", RetryAdvice.AFTER_BACKOFF),
    "write_unconfirmed": ("Umbod could not confirm the setup request was recorded.", RetryAdvice.INSPECT_BEFORE_RETRY),
}


class SetupAccess(Protocol):
    def has_author(self) -> bool: ...

    async def discoverable(self) -> bool: ...


def _failure(code: str) -> BuiltinToolRejected:
    message, retry = _FAILURES[code]
    return BuiltinToolRejected(message, details=ToolErrorDetails(code=f"connector_setup_{code}", message=message, issues=()), retry=retry)


type ConnectorSetupStatus = SetupStatus | NativePending | NativeReady | PendingDownstreamSetup | RegisteredDownstreamSetup | ClosedDownstreamSetup

_REGISTERED = "Registered means only that the connector was saved. It does not confirm OAuth completion, account connection, discovery or publication."


def _waiting(result: SetupReceipt, review_path: str) -> tuple[WaitingOutput, str]:
    url = f"{review_path}/{result.setup_id}"
    return (
        WaitingOutput(setup_id=result.setup_id, expires_at=result.expires_at, status="waiting_for_user", review_url=url),
        f"{PRESENT_REVIEW_LINK} {url}\nWhen the user returns, call connector_get_setup_status with request.operation read_setup and the returned setup_id; do not poll continuously.",
    )


def _status_payload(result: ConnectorSetupStatus, workspace_origin: str) -> tuple[SetupStatusOutput, str]:
    match result:
        case PendingDownstreamSetup():
            return _waiting(result, f"{workspace_origin}/setup/mcp")
        case NativePending():
            return _waiting(result, f"{workspace_origin}/setup/native")
        case WaitingForUser():
            return _waiting(result, f"{workspace_origin}/setup")
        case RegisteredDownstreamSetup():
            return (
                RegisteredOutput(
                    setup_id=result.setup_id, expires_at=result.expires_at, status="registered",
                    connector_id=result.connector_id, authorization_mode=result.authorization_mode,
                ),
                _REGISTERED,
            )
        case ClosedDownstreamSetup():
            action = _STOP_CANCELLED if result.reason == "cancelled" else _INSPECT_CONNECTOR
            return (
                DownstreamAttentionOutput(
                    setup_id=result.setup_id, expires_at=result.expires_at, status="needs_attention",
                    reason=result.reason, next_action=action,
                ),
                f"Setup needs attention ({result.reason}). {action}",
            )
        case Ready() | NativeReady():
            return (
                ReadyOutput(setup_id=result.setup_id, expires_at=result.expires_at, status="ready"),
                "The reviewed changes were saved and are still current. This does not confirm the connector is published or tested.",
            )
        case NeedsAttention(setup_id=setup_id, expires_at=expires_at, reason=reason):
            action = _STOP_CANCELLED if reason == "cancelled" else _INSPECT_CONNECTOR
            return (
                AttentionOutput(setup_id=setup_id, expires_at=expires_at, status="needs_attention", reason=reason, next_action=action),
                f"Setup needs attention ({reason}). {action}",
            )


class ConnectorSetupTool[Command: PrepareSetupInput | SetupStatusInput | InspectInput, Result](Tool):
    _access: SetupAccess = PrivateAttr()
    _output: type[OperationResult] = PrivateAttr()
    _input: TypeAdapter[SetupRequest[Command]] = PrivateAttr()
    _present: Callable[[Result], tuple[object, str]] = PrivateAttr()
    _execute: Callable[[Command], Awaitable[Result | SetupFailure]] = PrivateAttr()

    def __init__(
        self, name: str, description: str, command: TypeAdapter[SetupRequest[Command]], output: type[OperationResult], access: SetupAccess,
        present: Callable[[Result], tuple[object, str]], execute: Callable[[Command], Awaitable[Result | SetupFailure]], *, read_only: bool,
    ) -> None:
        super().__init__(
            name=name, description=description, parameters={"type": "object", **command.json_schema()},
            output_schema=output.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=read_only, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        )
        self._access = access
        self._input = command
        self._output = output
        self._present = present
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
            if result.code == "not_found" and self.name == INSPECT_SETUP:
                raise _failure("connector_missing")
            if result.code == "ineligible" and isinstance(command, InspectExisting | ConfigureNative) and isinstance(command.connector, NativeReference):
                raise _failure("native_ineligible")
            if result.code == "ineligible" and isinstance(command, (PrepareDownstreamMcp, ConfigureDownstreamMcp)):
                raise _failure("downstream_ineligible")
            raise _failure(result.code)
        operation_completed()
        payload, guidance = self._present(result)
        response = self._output(operation=command.operation, result=payload)
        return ToolResult(
            content=[TextContent(type="text", text=response.model_dump_json()), TextContent(type="text", text=guidance)],
            structured_content=response.model_dump(mode="json"),
        )


_INSPECT_DESCRIPTION = (
    "Set request.operation to inspect_new with connector_kind downstream_mcp for creation requirements, "
    "or inspect_existing with the exact connector reference from list_connectors to read downstream revision, credential status, authentication and allowed changes. "
    "For an installed native connector inspect_existing returns revision, configuration_saved and field metadata without saved values. "
    "Never request credentials in chat."
)
_PREPARE_DESCRIPTION = (
    "Prepare browser review with a fresh UUID request.idempotency_key. For a new MCP server use request.operation create, "
    "request.connector.connector_kind downstream_mcp and request.configuration with known non-secret fields or {} for browser entry. "
    "Prefill endpoint_url, display_name, capability_description, tool_name_prefix, public_path and authentication when verified. "
    "Use auth_type none, static_bearer (header_type bearer, basic or custom), or oauth (authorization_mode personal). "
    "For an existing shared server use configure with the inspected connector and revision as expected_revision. "
    "Omit authentication to preserve credentials. Only on explicit request set configuration.credential_action to replace with static_bearer "
    "(fresh token in browser) or remove with none. Shared OAuth allows preserve only. "
    "For installed native connectors use configure with the inspected connector, revision as expected_revision and only declared "
    "non-secret strings in configuration.settings. Supply a partial set or {} for browser entry. "
    "Do not send credentials. Preparation does not register, configure, publish or contact the service. "
    f"{PRESENT_REVIEW_LINK} {RECOVER_PREPARE}"
)
_STATUS_DESCRIPTION = (
    "Set request.operation to read_setup with setup_id or recover_setup with the original idempotency_key. Supply exactly one identifier. "
    "For native connectors ready confirms current saved settings, not publication or connectivity. "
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
        return [_without_portable(tool) for tool in tools if tool.name not in PORTABLE_DRAFT_TOOL_NAMES]


def _without_portable(tool: Tool) -> Tool:
    if tool.name == INSPECT_SETUP:
        return tool.model_copy(update={
            "description": _INSPECT_DESCRIPTION, "parameters": NON_PORTABLE_INSPECT_INPUT.json_schema(),
            "output_schema": NON_PORTABLE_INSPECT_OUTPUT.model_json_schema(),
        })
    if tool.name == PREPARE_SETUP:
        return tool.model_copy(update={
            "description": _PREPARE_DESCRIPTION, "parameters": NON_PORTABLE_INPUT.json_schema(),
            "output_schema": NON_PORTABLE_OUTPUT.model_json_schema(),
        })
    if tool.name == GET_SETUP_STATUS:
        return tool.model_copy(update={
            "description": _STATUS_DESCRIPTION, "output_schema": NON_PORTABLE_STATUS_OUTPUT.model_json_schema(),
        })
    return tool


def register_connector_setup(
    registrar: McpObservedToolRegistrar, access: SetupAccess,
    inspect: Callable[[InspectInput], Awaitable[Inspection | SetupFailure]],
    prepare: Callable[[PrepareSetupInput], Awaitable[ConnectorSetupResult]],
    status: Callable[[SetupStatusInput], Awaitable[ConnectorSetupResult]], workspace_origin: str,
) -> None:
    present_status = partial(_status_payload, workspace_origin=workspace_origin)
    tools = (
        ConnectorSetupTool(
            INSPECT_SETUP,
            f"{_INSPECT_DESCRIPTION} For portable connectors inspect_existing returns configuration fields, binding status and eligible targets, not saved values.",
            INSPECT_INPUT, INSPECT_OUTPUT, access, lambda result: (result, inspection_guidance(result)), inspect, read_only=True,
        ),
        ConnectorSetupTool(
            PREPARE_SETUP,
            f"{_PREPARE_DESCRIPTION} Alternatively, use request.operation configure for an unpublished portable connector. "
            "Copy request.connector from connector_inspect_setup (connector_kind portable and exact portable:<UUID> connector_id). "
            "Set request.expected_revision to active_revision_id. Prefill configuration.settings with known non-secret strings or just changed fields. "
            "Use configuration.http_targets for up to 16 distinct targets with target_id, public HTTPS origin and authentication_type header_token for mapped targets, otherwise a compatible none, bearer or oauth2 provider. Leave OAuth endpoints and credentials for browser review. "
            "Use action configure for eligible_target_ids (default), or replace only for explicitly requested changes to replaceable_target_ids. "
            "Omitted settings and bindings are preserved. Omit http_targets for settings-only setup. "
            "This does not configure or publish the connector, grant access, or contact the service.",
            PREPARE_INPUT, PREPARE_OUTPUT, access, present_status, prepare, read_only=False,
        ),
        ConnectorSetupTool(
            GET_SETUP_STATUS,
            f"{_STATUS_DESCRIPTION} For portable connectors, ready confirms the approved changes are current, not that the connector is published or tested.",
            STATUS_INPUT, STATUS_OUTPUT, access, present_status, status, read_only=True,
        ),
    )
    for tool in tools:
        registrar.register_tool(tool, result_is_error=tool_result_is_error, operation_names=frozenset(), builtin_response=True)
