from dataclasses import dataclass

from fastmcp.server.dependencies import get_server
from fastmcp.tools import InputRequiredToolResult
from mcp.types import InputRequiredResult

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import CallerSnapshot, GroupMembership, SubjectIdentity
from umbod.core.responses import RetryAdvice
from umbod.mcp.auth.caller import get_caller_context
from umbod.mcp.elicitation import ConfirmationDecision, ConfirmationOperation, ConfirmationUnavailable, McpConfirmation
from umbod.mcp.responses.progress import operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import PydanticModel

from .principal import current_administrator_principal


CONFIRMATION_UNAVAILABLE_WITH_UI = (
    "Human confirmation is unavailable for this call. Use a client with MCP elicitation or the admin UI."
)


def _caller(principal: AdministratorPrincipal) -> CallerSnapshot:
    caller = get_caller_context(get_server())
    if not isinstance(caller.subject, SubjectIdentity) or not caller.subject.subject.strip():
        raise ConfirmationUnavailable()
    return CallerSnapshot(caller=caller, groups=GroupMembership(group_ids=principal.memberships))


@dataclass(frozen=True)
class AdministratorConfirmation:
    access: AdministratorAccess
    transport: McpConfirmation
    membership_claim: str

    def caller(self, principal: AdministratorPrincipal) -> CallerSnapshot:
        self.access.require(principal)
        return _caller(principal)

    def reauthorize(self, caller: CallerSnapshot) -> bool:
        current = current_administrator_principal(self.membership_claim)
        return self.caller(current).caller == caller.caller

    async def require(
        self, principal: AdministratorPrincipal, command: PydanticModel, *, operation: ConfirmationOperation,
        prompt: str, error_prefix: str, denial: str,
        unavailable: str,
    ) -> AdministratorPrincipal | InputRequiredResult:
        self.access.require(principal)
        operation_rejected_before_work()
        try:
            caller = _caller(principal)
            decision = await self.transport.confirm(caller, command, operation=operation, prompt=prompt)
            if isinstance(decision, InputRequiredToolResult):
                return decision.input_required
            if decision is ConfirmationDecision.APPROVED:
                current = current_administrator_principal(self.membership_claim)
                self.access.require(current)
                if _caller(current).caller == caller.caller:
                    operation_started()
                    return current
        except ConfirmationUnavailable:
            raise operation_rejected(
                f"{error_prefix}_approval_unavailable",
                unavailable,
                RetryAdvice.NEVER,
            ) from None
        raise operation_rejected(f"{error_prefix}_approval_denied", denial, RetryAdvice.NEVER)
