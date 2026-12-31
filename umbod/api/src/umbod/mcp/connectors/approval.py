from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, Literal

from fastmcp.server.context import Context
from fastmcp.server.dependencies import get_access_token, get_context
from fastmcp.tools import InputRequiredToolResult
from mcp.types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from umbod.core.invocation import (
    ApprovalNonceConsumption,
    ApprovalNonceStore,
)
from umbod.core.invocation import (
    AskInvocationDecision,
    ConnectorInvocation,
    ConnectorInvocationApprovalRequired,
    ConnectorInvocationDecision,
    ConnectorInvocationDenied,
    ConnectorInvocationPolicy,
    DirectInvocationDecision,
)
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.mcp.auth.agent_tokens import is_managed_access_token
from umbod.mcp.auth.membership import connector_mcp_grants
from umbod.mcp.connectors.approval_principal import (
    ApprovalCallerBinding,
    ApprovalCallerCapture,
)
from umbod.mcp.connectors.approval_state import ApprovalStateCodec


_APPROVAL_REQUEST_KEY = "connector_approval"
_INSIDE_CODEMODE_INVOCATION = ContextVar[bool]("inside_codemode_invocation", default=False)


@contextmanager
def codemode_invocation_scope() -> Iterator[None]:
    token = _INSIDE_CODEMODE_INVOCATION.set(True)
    try:
        yield
    finally:
        _INSIDE_CODEMODE_INVOCATION.reset(token)


def require_supported_connector_approval_protocol(context: Context) -> Literal["legacy", "modern"]:
    if not context._is_modern_protocol():
        return "legacy"
    if _INSIDE_CODEMODE_INVOCATION.get():
        raise ConnectorInvocationDenied("Modern codemode approval is unsupported")
    return "modern"


class ModernConnectorApprovalRequired(ConnectorInvocationApprovalRequired):
    def __init__(
        self,
        invocation: ConnectorInvocation,
        policy_revision: int,
        result: InputRequiredToolResult,
    ) -> None:
        super().__init__(invocation, policy_revision)
        self.result = result


class McpConnectorInvocationApprovalPolicy(ConnectorInvocationPolicy):
    def __init__(
        self,
        policy: ConnectorInvocationPolicy,
        *,
        nonce_store: ApprovalNonceStore,
        state_codec: ApprovalStateCodec,
        caller_capture: ApprovalCallerCapture,
    ) -> None:
        self._policy = policy
        self._nonce_store = nonce_store
        self._state_codec = state_codec
        self._caller_capture = caller_capture

    async def evaluate(self, invocation: ConnectorInvocation) -> ConnectorInvocationDecision:
        decision = await self._policy.evaluate(invocation)
        if not isinstance(decision, AskInvocationDecision):
            return decision
        context = get_context()
        if is_managed_access_token(context.fastmcp.auth, get_access_token()):
            raise ConnectorInvocationDenied("Managed credentials cannot approve connector invocations")
        caller = self._caller_capture.capture()
        if require_supported_connector_approval_protocol(context) == "modern":
            return await self._evaluate_modern(context, invocation, decision.policy_revision, caller)
        elicitation = await context.elicit(
            self._message(invocation),
            bool,
            response_title="Approve connector invocation",
        )
        if getattr(elicitation, "action", None) != "accept" or getattr(
            elicitation, "data", False
        ) is not True:
            raise ConnectorInvocationDenied("Connector invocation approval denied")
        return DirectInvocationDecision()

    async def _evaluate_modern(
        self,
        context: Any,
        invocation: ConnectorInvocation,
        policy_revision: int,
        caller: ApprovalCallerBinding,
    ) -> ConnectorInvocationDecision:
        token = get_access_token()
        if invocation.connector_kind == "downstream_mcp" and token is not None:
            grants = connector_mcp_grants(context.fastmcp, token)
            ref = ConnectorCapabilityRef(invocation.connector_id, "tool", invocation.operation_name)
            grant_ids = sorted(grants.grant_ids(ref)) if isinstance(grants, ConnectorGrantSnapshot) else []
            invocation = replace(invocation, arguments={"arguments": dict(invocation.arguments), "grant_ids": grant_ids})
        request_state = context.request_state
        responses = context.input_responses
        if (request_state is None) != (responses is None):
            raise ConnectorInvocationDenied("Connector invocation continuation is malformed")
        if request_state is None:
            result = InputRequiredToolResult(
                InputRequiredResult(
                    inputRequests={
                        _APPROVAL_REQUEST_KEY: ElicitRequest(
                            params=ElicitRequestFormParams(
                                message=self._message(invocation),
                                requestedSchema={
                                    "type": "object",
                                    "properties": {"value": {"type": "boolean"}},
                                    "required": ["value"],
                                },
                            )
                        )
                    },
                    requestState=self._state_codec.mint(
                        invocation, policy_revision, caller
                    ),
                )
            )
            raise ModernConnectorApprovalRequired(invocation, policy_revision, result)
        response = responses.get(_APPROVAL_REQUEST_KEY)
        if not isinstance(response, ElicitResult):
            raise ConnectorInvocationDenied("Connector invocation approval response invalid")
        if response.action != "accept" or response.content is None:
            raise ConnectorInvocationDenied("Connector invocation approval denied")
        if response.content.get("value") is not True:
            raise ConnectorInvocationDenied("Connector invocation approval denied")
        state = self._state_codec.verify(
            request_state, invocation, policy_revision, caller
        )
        consumed = await self._nonce_store.consume(
            ApprovalNonceConsumption(nonce=state["nonce"], expires_at=state["expires_at"])
        )
        if not consumed:
            raise ConnectorInvocationDenied("Connector invocation approval already consumed")
        return DirectInvocationDecision()

    @staticmethod
    def _message(invocation: ConnectorInvocation) -> str:
        return f"Approve {invocation.public_tool_name} with the supplied arguments?"


__all__ = [
    "McpConnectorInvocationApprovalPolicy",
    "ModernConnectorApprovalRequired",
    "codemode_invocation_scope",
    "require_supported_connector_approval_protocol",
]
