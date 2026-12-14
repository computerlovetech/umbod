from collections.abc import Awaitable, Callable
from uuid import UUID

from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, RawHttpResponse

from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
    TrustedHeaderAuthorization,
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

        declared = next(
            (target.token_headers for target in self._snapshot.targets if target.target_id == request.target), {},
        )
        mode = entry.authentication.authentication_type
        if bool(declared) != (mode == "header_token") or not declared.items() >= set(request.token_headers):
            raise HttpPolicyDenied("Portable HTTPS token mapping unavailable")
        reserved = {name.lower() for name in declared.values()}
        if any(name.lower() in reserved for name, _ in request.headers):
            raise HttpPolicyDenied("Portable HTTPS header conflict")

        async def authorize() -> TrustedAuthorization:
            authorization: TrustedAuthorization = NoTrustedAuthorization()
            if mode == "bearer" or request.token_headers:
                key = PortableHttpAuthenticationKey(
                    self._connector_id, self._snapshot.active_revision_id, request.target,
                )
                try:
                    if request.token_headers:
                        tokens = await self._authentication_store.header_tokens_for(key, entry.version, declared)
                        authorization = TrustedHeaderAuthorization(tokens={
                            name: tokens[slot] for slot, name in request.token_headers
                        })
                    else:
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
