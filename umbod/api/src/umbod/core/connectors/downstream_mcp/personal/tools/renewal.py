from ..connections import RejectPersonalAuthorization
from ..oauth.refresh.metrics import refresh_metrics
from ..oauth.refresh.models import (
    PersonalRefreshChanged,
    PersonalRefreshClientUnsupported,
    PersonalRefreshConflict,
    PersonalRefreshReconnectRequired,
    PersonalRefreshTemporary,
    PersonalRefreshUnavailable,
    PersonalRefreshUnsupported,
)
from .runtime_models import (
    PersonalAuthorizationRequired,
    PersonalRenewalTemporary,
    PersonalRuntimeBinding,
    PersonalRuntimeUnavailable,
    RenewalNeeded,
)
from .runtime_ports import PersonalRenewal, PersonalRuntimeCredentialSource


class OperationRenewal:
    def __init__(self, renewal: PersonalRenewal, credentials: PersonalRuntimeCredentialSource) -> None:
        self._renewal = renewal
        self._credentials = credentials
        self._attempted = False
        refresh_metrics.record("direct_use")

    @property
    def attempted(self) -> bool:
        return self._attempted

    def consume_attempt(self) -> None:
        if self._attempted:
            raise PersonalAuthorizationRequired("refresh_blocked")
        self._attempted = True

    async def required(self, error: RenewalNeeded) -> str:
        try:
            return await self.exchange(error.binding)
        except PersonalRefreshUnsupported:
            raise error from None

    async def exchange(self, binding: PersonalRuntimeBinding) -> str:
        self.consume_attempt()
        try:
            return await self._renewal.renew(binding.key.connector_id, binding.authorization_revision)
        except PersonalRefreshClientUnsupported:
            raise PersonalAuthorizationRequired("client_unsupported") from None
        except PersonalRefreshConflict:
            raise PersonalAuthorizationRequired("refresh_in_progress") from None
        except PersonalRefreshTemporary:
            raise PersonalRenewalTemporary("Renewal temporarily unavailable") from None
        except (PersonalRefreshReconnectRequired, PersonalRefreshUnavailable):
            raise PersonalAuthorizationRequired("refresh_blocked") from None
        except PersonalRefreshChanged:
            raise PersonalRuntimeUnavailable("Personal authorization changed") from None

    async def rejected(self, binding: PersonalRuntimeBinding) -> str:
        if not self.attempted:
            try:
                return await self.exchange(binding)
            except PersonalRefreshUnsupported:
                pass
        await self._credentials.reject_authorization(RejectPersonalAuthorization(
            key=binding.key, expected_connection_revision=binding.authorization_revision,
        ))
        raise PersonalAuthorizationRequired("rejected")

    async def proactive(self, binding: PersonalRuntimeBinding) -> str:
        try:
            return await self.exchange(binding)
        except PersonalRefreshUnsupported:
            return binding.authorization_revision
