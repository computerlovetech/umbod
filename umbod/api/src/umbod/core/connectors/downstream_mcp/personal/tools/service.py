from collections.abc import Callable
from datetime import datetime

from .models import (
    MissingInventoryRevision, PersonalDiscoveryAdmission, PersonalInventoryRevision, PersonalToolDiscoveryResult,
    PresentInventoryRevision, SavePersonalToolObservation,
)
from .ports import PersonalToolAccessStore
from .renewal import OperationRenewal
from .runtime_models import (
    PersonalAuthorizationRejected,
    PersonalInventoryRefreshRequired,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeUnavailable,
    RenewalNeeded,
)
from .runtime_ports import PersonalMcpTransport, PersonalRenewal, PersonalRuntimeCredentialSource


class PersonalToolDiscoveryService:
    def __init__(
        self,
        credentials: PersonalRuntimeCredentialSource,
        access_store: PersonalToolAccessStore,
        transport: PersonalMcpTransport,
        clock: Callable[[], datetime],
        *,
        renewal: PersonalRenewal,
    ) -> None:
        self._credentials = credentials
        self._access = access_store
        self._transport = transport
        self._clock = clock
        self._renewal = renewal

    async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalToolDiscoveryResult:
        renewal = OperationRenewal(self._renewal, self._credentials)
        try:
            admission = await self._access.admit_discovery(query)
            if admission.binding.renewal_due(self._clock()):
                revision = await renewal.proactive(admission.binding)
                return await self.reload(query, revision, renewal, previous_inventory=MissingInventoryRevision(kind="missing"))
            return await self._load(admission)
        except RenewalNeeded as error:
            revision = await renewal.required(error)
        except PersonalAuthorizationRejected:
            revision = await renewal.rejected(admission.binding)
        return await self.reload(query, revision, renewal, previous_inventory=MissingInventoryRevision(kind="missing"))

    async def reload(
        self, query: PersonalRuntimeAuthorizationQuery, revision: str, renewal: OperationRenewal,
        *, previous_inventory: PersonalInventoryRevision,
    ) -> PersonalToolDiscoveryResult:
        current = query.model_copy(update={"now": self._clock()})
        admission = await self._access.admit_discovery(current)
        if admission.binding.authorization_revision != revision:
            raise PersonalRuntimeUnavailable("Personal authorization changed")
        if isinstance(previous_inventory, PresentInventoryRevision) and admission.inventory_revision != previous_inventory:
            raise PersonalInventoryRefreshRequired()
        try:
            return await self._load(admission)
        except PersonalAuthorizationRejected:
            await renewal.rejected(admission.binding)
            raise PersonalRuntimeUnavailable("Personal discovery rejected") from None

    async def _load(self, admission: PersonalDiscoveryAdmission) -> PersonalToolDiscoveryResult:
        target = await self._credentials.acquire(admission, self._clock)
        inventory = await self._transport.list_tools(target)
        try:
            command = SavePersonalToolObservation(
                query=admission.query,
                binding=admission.binding,
                expected_inventory_revision=admission.inventory_revision,
                tools=inventory.tools,
                expires_at=admission.binding.inventory_expires_at,
            )
        except ValueError:
            raise PersonalRuntimeUnavailable("Personal discovery unavailable") from None
        await self._access.save_observation(command, self._clock)
        return PersonalToolDiscoveryResult(status="observed", tool_count=len(inventory.tools))
