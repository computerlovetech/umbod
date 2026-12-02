from collections.abc import Awaitable, Callable
from uuid import UUID

from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, RawHttpResponse

from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
)
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationKey, PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.infrastructure import create_bound_portable_https_transport


class AdmittedPortableHttpsTransport:
    def __init__(
        self,
        connector_id: UUID,
        snapshot: PortableHttpAuthenticationSnapshot,
        authentication_store: DatabasePortableHttpAuthenticationStore,
        revalidate: Callable[[], Awaitable[None]],
    ) -> None:
        self._connector_id = connector_id
        self._snapshot = snapshot
        self._authentication_store = authentication_store
        self._revalidate = revalidate

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        entry = self._snapshot.configured.get(request.target)
        if entry is None or not entry.available:
            raise HttpPolicyDenied("Portable HTTPS request denied")

        async def authorize() -> TrustedAuthorization:
            authorization: TrustedAuthorization = NoTrustedAuthorization()
            if entry.authentication.authentication_type == "bearer":
                key = PortableHttpAuthenticationKey(
                    self._connector_id, self._snapshot.active_revision_id, request.target,
                )
                try:
                    token = await self._authentication_store.bearer_token_for(key, entry.version)
                    authorization = TrustedBearerAuthorization(token=token)
                except PortableHttpAuthorizationUnavailable:
                    raise HttpPolicyDenied("Portable HTTPS credential unavailable") from None
            await self._revalidate()
            return authorization

        await self._revalidate()
        transport = create_bound_portable_https_transport(
            request.target, entry.authentication.origin.removeprefix("https://"), authorize,
        )
        return await transport.send(request)
