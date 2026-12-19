from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import SecretStr

from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, RawHttpResponse

from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
    TrustedHeaderAuthorization,
)
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationKey, PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable, accepts_metadata,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.oauth import OAuthTokenProvider, OAuthTokenUnavailable
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.targets import OFFLINE_HTTP, HttpBinding
from umbod.infrastructure import create_bound_portable_https_transport

from .target_execution import ExecutionTarget, Revalidate


def http_execution_target(
    store: DatabasePortableHttpAuthenticationStore, oauth: OAuthTokenProvider,
) -> ExecutionTarget[PortableHttpAuthenticationSnapshot]:
    def bind(connector_id: UUID, snapshot: PortableHttpAuthenticationSnapshot, current: Revalidate) -> HttpBinding:
        if not snapshot.targets:
            return OFFLINE_HTTP

        async def revalidate() -> None:
            if not await current():
                raise HttpPolicyDenied("Portable HTTP access denied")

        transport = AdmittedPortableHttpsTransport(connector_id, snapshot, store, revalidate, oauth)
        return HttpBinding(frozenset(snapshot.configured), transport)

    return ExecutionTarget(HTTP_INVENTORY, "http_authentication_versions", store.read_in_session, bind)


class AdmittedPortableHttpsTransport:
    def __init__(
        self,
        connector_id: UUID,
        snapshot: PortableHttpAuthenticationSnapshot,
        authentication_store: DatabasePortableHttpAuthenticationStore,
        revalidate: Callable[[], Awaitable[None]],
        oauth: OAuthTokenProvider,
    ) -> None:
        self._connector_id = connector_id
        self._snapshot = snapshot
        self._authentication_store = authentication_store
        self._revalidate = revalidate
        self._oauth = oauth

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        entry = self._snapshot.configured.get(request.target)
        if entry is None or not entry.available:
            raise HttpPolicyDenied("Portable HTTPS request denied")

        target = next((item for item in self._snapshot.targets if item.target_id == request.target), None)
        if target is None or not accepts_metadata(target, entry.authentication):
            raise HttpPolicyDenied("Portable HTTPS authentication unavailable")
        declared = target.token_headers
        mode = entry.authentication.authentication_type
        if not declared.items() >= set(request.token_headers):
            raise HttpPolicyDenied("Portable HTTPS token mapping unavailable")
        reserved = {name.lower() for name in declared.values()}
        if any(name.lower() in reserved for name, _ in request.headers):
            raise HttpPolicyDenied("Portable HTTPS header conflict")

        key = PortableHttpAuthenticationKey(self._connector_id, self._snapshot.active_revision_id, request.target)
        issued: SecretStr | None = None

        async def authorize() -> TrustedAuthorization:
            nonlocal issued
            authorization: TrustedAuthorization = NoTrustedAuthorization()
            try:
                if request.token_headers:
                    tokens = await self._authentication_store.header_tokens_for(key, entry.version, declared)
                    authorization = TrustedHeaderAuthorization(tokens={
                        name: tokens[slot] for slot, name in request.token_headers
                    })
                elif mode == "oauth2":
                    credentials = await self._authentication_store.oauth2_for(key, entry.version)
                    issued = await self._oauth.access_token(key, entry.version, credentials, self._revalidate)
                    authorization = TrustedBearerAuthorization(
                        token=issued, protected_values=(SecretStr(credentials.client_id), credentials.client_secret),
                    )
                elif mode == "bearer":
                    token = await self._authentication_store.bearer_token_for(key, entry.version)
                    authorization = TrustedBearerAuthorization(token=token)
            except (PortableHttpAuthorizationUnavailable, OAuthTokenUnavailable):
                raise HttpPolicyDenied("Portable HTTPS credential unavailable") from None
            await self._revalidate()
            return authorization

        await self._revalidate()
        transport = create_bound_portable_https_transport(
            request.target, entry.authentication.origin.removeprefix("https://"), authorize,
        )
        response = await transport.send(request)
        if response.status == 401 and issued is not None:
            self._oauth.reject(key, entry.version, issued)
        return response
