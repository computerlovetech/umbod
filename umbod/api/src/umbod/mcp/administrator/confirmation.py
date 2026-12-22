from dataclasses import dataclass
from typing import Literal

from fastmcp.server.dependencies import get_server

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.callers import CallerSnapshot, GroupMembership, SubjectIdentity
from umbod.mcp.auth.caller import get_caller_context
from umbod.mcp.elicitation import ConfirmationUnavailable, McpConfirmation

from .principal import current_administrator_principal


@dataclass(frozen=True)
class AdministratorConfirmation:
    access: AdministratorAccess
    transport: McpConfirmation
    membership_claim: str

    def caller(self, principal: AdministratorPrincipal) -> CallerSnapshot:
        self.access.require(principal)
        caller = get_caller_context(get_server())
        if not isinstance(caller.subject, SubjectIdentity) or not caller.subject.subject.strip():
            raise ConfirmationUnavailable()
        return CallerSnapshot(caller=caller, groups=GroupMembership(group_ids=principal.memberships))

    def reauthorize(self, caller: CallerSnapshot) -> AdministratorPrincipal | Literal[False]:
        current = current_administrator_principal(self.membership_claim)
        return current if self.caller(current).caller == caller.caller else False
