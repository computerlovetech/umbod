from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.capabilities.tools.names import PublicToolIdentitySource
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalToolPolicyConflict, PersonalToolPolicyUnavailable
from umbod.core.connectors.downstream_mcp.personal.tools.activation import ActivatePersonalTools, PersonalToolReview, PersonalTools
from umbod.core.connectors.downstream_mcp.personal.tools.ports import PersonalToolAdministration

from umbod.core.responses import RetryAdvice
from umbod.mcp.tools.errors import operation_rejected

from .operation_inputs import ReadPersonalTools, UpdatePersonalTools


@dataclass(frozen=True)
class PersonalToolOperations:
    access: AdministratorAccess
    settings: PersonalConnectionsConfig
    administration: PersonalToolAdministration
    identities: PublicToolIdentitySource

    @contextmanager
    def _authorize(self, principal: AdministratorPrincipal) -> Iterator[str]:
        self.access.require(principal)
        if not self.settings.enabled:
            raise operation_rejected("personal_connections_unavailable", "Personal connections are disabled on this server.", RetryAdvice.AFTER_CORRECTION)
        try:
            yield self.settings.identity_namespace
        except PersonalToolPolicyConflict:
            raise operation_rejected(
                "personal_tools_conflict",
                "Run read_personal_tools again and review the current revision and candidate fingerprints before retrying.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PersonalToolPolicyUnavailable:
            raise operation_rejected(
                "personal_tools_unavailable", "Use list_connectors to select a current personal MCP connector.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except ValueError:
            raise operation_rejected(
                "invalid_personal_tool_configuration",
                "Check the selected contracts with read_personal_tools and submit at most one change per tool name.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None

    async def review(self, principal: AdministratorPrincipal, request: ReadPersonalTools) -> PersonalTools:
        with self._authorize(principal) as namespace:
            return await self.administration.review(PersonalToolReview(connector_id=request.connector_id, namespace=namespace))

    async def activate(self, principal: AdministratorPrincipal, request: UpdatePersonalTools) -> PersonalTools:
        with self._authorize(principal) as namespace:
            return await self.administration.activate(ActivatePersonalTools(
                connector_id=request.connector_id, namespace=namespace, expected_revision=request.expected_revision,
                operations=request.operations, native_identities=await self.identities.identities(),
            ))
