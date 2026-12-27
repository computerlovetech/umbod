from umbod.core.groups.models import GroupInstance

from ..access import AdministratorAccess
from ..connector_configuration.models import AdministratorPrincipal
from .assignments import AdministratorGrantWriteResult, ExplicitGroupGrantAssignment
from .ports import AdministratorGrantWriter


class AdministratorGrantChanges:
    def __init__(
        self, access: AdministratorAccess, writer: AdministratorGrantWriter
    ) -> None:
        self._access = access
        self._writer = writer

    async def grant(
        self,
        principal: AdministratorPrincipal,
        group: GroupInstance,
        assignment: ExplicitGroupGrantAssignment,
    ) -> AdministratorGrantWriteResult:
        self._access.require(principal)
        return await self._writer.grant(group, assignment)

    async def revoke(
        self,
        principal: AdministratorPrincipal,
        group: GroupInstance,
        assignment: ExplicitGroupGrantAssignment,
    ) -> AdministratorGrantWriteResult:
        self._access.require(principal)
        return await self._writer.revoke(group, assignment)
