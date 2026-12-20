from dataclasses import dataclass

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.system_settings.provider_exposure import ExposureRejection, InternalExposureSettings
from umbod.core.tool_exposure import ExposureState, InternalProvider
from umbod.mcp.tools.errors import operation_rejected

from .operation_inputs import UpdateInternalExposure


@dataclass(frozen=True)
class InternalExposureOperations:
    access: AdministratorAccess
    settings: InternalExposureSettings

    async def read(self, principal: AdministratorPrincipal, provider: InternalProvider) -> ExposureState:
        self.access.require(principal)
        return await self.settings.read(provider)

    async def update(self, principal: AdministratorPrincipal, command: UpdateInternalExposure) -> ExposureState:
        self.access.require(principal)
        result = await self.settings.update(command.provider, command.expected_revision, command.policy, group_instance="all")
        if isinstance(result, ExposureRejection):
            raise operation_rejected(
                result.code, f"{result.message}. Check read_internal_tool_exposure and list_groups before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
        return result
