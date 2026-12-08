from collections.abc import Callable
from datetime import datetime

from .runtime_models import PersonalAuthorizationRejected, PersonalAuthorizationRequired, PersonalRuntimeAuthorizationQuery, PersonalRuntimeUnavailable
from ..connections import RejectPersonalAuthorization
from .runtime_ports import PersonalMcpTransport, PersonalRuntimeCredentialSource
from .models import PersonalToolDiscoveryResult, SavePersonalToolObservation
from .ports import PersonalToolAccessStore


class PersonalToolDiscoveryService:
    def __init__(
        self,
        credentials: PersonalRuntimeCredentialSource,
        access_store: PersonalToolAccessStore,
        transport: PersonalMcpTransport,
        clock: Callable[[], datetime],
    ) -> None:
        self._credentials = credentials
        self._access = access_store
        self._transport = transport
        self._clock = clock

    async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalToolDiscoveryResult:
        admission = await self._access.admit_discovery(query)
        target = await self._credentials.acquire(admission, self._clock)
        try:
            inventory = await self._transport.list_tools(target)
        except PersonalAuthorizationRejected:
            await self._credentials.reject_authorization(RejectPersonalAuthorization(
                key=target.key, expected_connection_revision=target.authorization_revision,
            ))
            raise PersonalAuthorizationRequired("rejected") from None
        try:
            command = SavePersonalToolObservation(
                query=query,
                binding=admission.binding,
                expected_inventory_revision=admission.inventory_revision,
                tools=inventory.tools,
                expires_at=admission.binding.inventory_expires_at,
            )
        except ValueError:
            raise PersonalRuntimeUnavailable("Personal discovery unavailable") from None
        await self._access.save_observation(command, self._clock)
        return PersonalToolDiscoveryResult(status="observed", tool_count=len(inventory.tools))
