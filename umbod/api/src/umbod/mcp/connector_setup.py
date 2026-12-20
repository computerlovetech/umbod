from dataclasses import dataclass
from typing import Protocol

from fastmcp.tools import ToolResult
from mcp.types import TextContent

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

from .portable_targets import TARGETS
from .administrator.envelopes import AdminResponse, OperationResult
from .connector_setup_contracts import (
    CONFIGURE_OUTPUT, PREPARE_OUTPUT, PRESENT_REVIEW_LINK, RECOVER_PREPARE, STATUS_OUTPUT, AttentionOutput,
    ConfigureConnector, ConfigureDownstreamMcp, ConfigureNative, DownstreamAttentionOutput, NativeAttentionOutput, NativeReference,
    PrepareConnectorSetup, PrepareDownstreamMcp, PrepareSetupInput, ReadyOutput, RegisteredOutput,
    SetupStatusInput, SetupStatusOutput, SetupWrite, WaitingOutput,
)
from .connector_setup_inspection import (
    INSPECT_OUTPUT, NEW_SETUP_GUIDANCE, ConnectorSetupInspector, InspectNew,
)
from .connector_setup_operations import ConnectorSetupOperations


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
        f"{PRESENT_REVIEW_LINK} {url}\nWhen the user returns, call admin_inspect with request.operation read_setup and the returned setup_id; do not poll continuously.",
    )


def _status_payload(result: ConnectorSetupStatus, workspace_origin: str) -> tuple[SetupStatusOutput, str]:
    match result:
        case PendingDownstreamSetup():
            return _waiting(result, f"{workspace_origin}/setup/mcp")
        case NativePending():
            return _waiting(result, f"{workspace_origin}/setup/native")
        case WaitingForUser():
            waiting, guidance = _waiting(result, f"{workspace_origin}/setup")
            return waiting, (
                "Ask the user to finish configuration in the setup app when available or use the secure link. "
                "Publication is a separate choice after saving. Never assume publication from a saved setup. "
                f"{guidance}"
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


@dataclass(frozen=True)
class ConnectorSetup:
    access: SetupAccess
    inspector: ConnectorSetupInspector
    operations: ConnectorSetupOperations
    workspace_origin: str

    async def execute(self, request: InspectNew | SetupStatusInput | SetupWrite) -> ToolResult:
        if not self.access.has_author():
            raise _failure("not_found")
        operation_started()
        try:
            if isinstance(request, InspectNew):
                response = INSPECT_OUTPUT(operation=request.operation, result=self.inspector.inspect_new(request))
                return _present(response, NEW_SETUP_GUIDANCE)
            if isinstance(request, PrepareConnectorSetup | ConfigureConnector):
                result = await self.operations.prepare(request.proposal)
                if isinstance(result, SetupFailure):
                    raise _rejection(result, request.proposal)
            else:
                result = await self.operations.status(request)
                if isinstance(result, SetupFailure):
                    raise _rejection(result, request)
        except SettingsStorageUnavailable:
            operation_rejected_before_work()
            raise _failure("unavailable") from None
        payload, guidance = _status_payload(result, self.workspace_origin)
        if isinstance(request, PrepareConnectorSetup):
            if isinstance(payload, NativeAttentionOutput | AttentionOutput):
                raise TypeError("Downstream creation returned a non-downstream setup outcome")
            return _present(PREPARE_OUTPUT(operation=request.operation, result=payload), guidance)
        if isinstance(request, ConfigureConnector):
            return _present(CONFIGURE_OUTPUT(operation=request.operation, result=payload), guidance)
        return _present(STATUS_OUTPUT(operation=request.operation, result=payload), guidance)


def _rejection(result: SetupFailure, command: InspectNew | PrepareSetupInput | SetupStatusInput) -> BuiltinToolRejected:
    if result.code != "write_unconfirmed":
        operation_rejected_before_work()
    if result.code == "ineligible" and isinstance(command, ConfigureNative) and isinstance(command.connector, NativeReference):
        return _failure("native_ineligible")
    if result.code == "ineligible" and isinstance(command, (PrepareDownstreamMcp, ConfigureDownstreamMcp)):
        return _failure("downstream_ineligible")
    return _failure(result.code)


def _present(response: OperationResult, guidance: str) -> ToolResult:
    operation_completed()
    envelope = AdminResponse(result=response)
    return ToolResult(
        content=[TextContent(type="text", text=envelope.model_dump_json()), TextContent(type="text", text=guidance)],
        structured_content=envelope.model_dump(mode="json"),
    )


INSPECT_DESCRIPTION = (
    "Set request.operation to inspect_new with connector_kind downstream_mcp for creation requirements, "
    "or read_connector_configuration with the exact connector reference from list_connectors to read setup metadata including downstream revision, credential status, authentication and allowed changes. "
    "For an installed native connector read_connector_configuration returns revision, configuration_saved and field metadata without saved values. "
    "Never request credentials in chat."
)
PREPARE_DESCRIPTION = (
    "Use request.operation prepare_connector_setup only to create a new MCP server via browser review. "
    "Set proposal.idempotency_key to a fresh UUID, proposal.operation to create, "
    "proposal.connector.connector_kind downstream_mcp and proposal.configuration with known non-secret fields or {} for browser entry. "
    "Prefill endpoint_url, display_name, capability_description, tool_name_prefix, public_path and authentication when verified. "
    "Use auth_type none, static_bearer (header_type bearer, basic or custom), or oauth (authorization_mode personal). "
    "For browser review of existing connectors use request.operation update_connector_configuration with request.proposal "
    "instead of desired_state. Set proposal.operation to configure, proposal.idempotency_key to a fresh UUID and "
    "proposal.connector to the inspected reference. Copy setup.revision from read_connector_configuration as "
    "proposal.expected_revision for shared servers and native connectors. For a shared server supply only changed fields. "
    "Omit authentication to preserve credentials. Only on explicit request set configuration.credential_action to replace with static_bearer "
    "(fresh token in browser) or remove with none. Shared OAuth allows preserve only. "
    "For installed native connectors supply only declared "
    "non-secret strings in configuration.settings. Supply a partial set or {} for browser entry. "
    "Do not send credentials. Preparation does not register, configure, publish or contact the service. "
    f"{PRESENT_REVIEW_LINK} {RECOVER_PREPARE}"
)
STATUS_DESCRIPTION = (
    "Set request.operation to read_setup with setup_id or recover_setup with the original idempotency_key. Supply exactly one identifier. "
    "For native connectors ready confirms current saved settings, not publication or connectivity. "
    f"Check when the user returns or to reconcile an uncertain preparation; do not poll continuously. {_REGISTERED}"
)


PORTABLE_INSPECT_DESCRIPTION = (
    "For portable connectors read_connector_configuration returns configuration fields, binding status and eligible targets, not saved values. "
    "Ready confirms the approved changes are current, not that the connector is published or tested."
)
PORTABLE_PREPARE_DESCRIPTION = (
    "Use update_connector_configuration with proposal.operation configure for an unpublished portable connector. "
    "Read setup metadata with read_connector_configuration and copy proposal.connector (connector_kind portable and exact portable:<UUID> connector_id). "
    "Set proposal.expected_revision to active_revision_id. Prefill configuration.settings with known non-secret strings or just changed fields. "
    + "".join(entry.prepare for entry in TARGETS.entries)
    + "This does not configure or publish the connector, grant access, or contact the service."
)
