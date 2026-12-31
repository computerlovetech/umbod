from dataclasses import dataclass

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.system_settings.provider_exposure import InternalExposureSettings
from umbod.core.tool_exposure import ExposureState, InternalProvider


@dataclass(frozen=True)
class InternalExposureOperations:
    access: AdministratorAccess
    settings: InternalExposureSettings

    async def read(self, principal: AdministratorPrincipal, provider: InternalProvider) -> ExposureState:
        self.access.require(principal)
        return await self.settings.read(provider)
