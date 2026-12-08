from collections.abc import Callable
from datetime import datetime

from umbod.core.persistence import Database, TransactionMode

from ..personal.connections import RejectPersonalAuthorization
from ..personal.tools import PersonalDiscoveryAdmission, PersonalRuntimeTarget, PersonalRuntimeUnavailable, PersonalToolAdmission
from .personal_binding_policy import PersonalAdmissionRevalidator, PersonalCredentialStrategy


class RevalidatedPersonalCredentialSource:
    def __init__(self, database: Database, admissions: PersonalAdmissionRevalidator, strategy: PersonalCredentialStrategy) -> None:
        self._database = database
        self._admissions = admissions
        self._strategy = strategy

    async def acquire(
        self, admission: PersonalDiscoveryAdmission | PersonalToolAdmission, clock: Callable[[], datetime],
    ) -> PersonalRuntimeTarget:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            binding = await self._admissions.revalidate(session, admission, clock())
            prepared = await self._strategy.prepare(session, binding)
        if isinstance(prepared, PersonalRuntimeTarget):
            target = prepared
        else:
            target = await prepared.resolve()
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                binding = await self._admissions.revalidate(session, admission, clock())
        if (
            target.key != binding.key
            or target.endpoint_url != binding.endpoint_url
            or target.authorization_revision != binding.authorization_revision
            or target.configuration_revision != binding.configuration_revision
        ):
            raise PersonalRuntimeUnavailable("Personal authorization unavailable")
        return target

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None:
        await self._strategy.reject_authorization(command)
