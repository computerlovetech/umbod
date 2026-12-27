from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from pydantic import SecretStr
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpTransport, RawHttpResponse

from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
    TrustedHeaderAuthorization,
)
from umbod.core.connectors.sdk.managed.http_authentication import (
    SdkHttpAuthenticationKey, SdkHttpAuthenticationSnapshot, SdkHttpAuthorizationUnavailable,
    VersionedSdkHttpAuthentication, accepts_metadata,
)
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.oauth import Admission, OAuthTokenProvider, OAuthTokenUnavailable
from umbod.core.connectors.sdk.targets import HttpBinding


type Connect = Callable[[str, str, Callable[[], Awaitable[TrustedAuthorization]]], HttpTransport]


@dataclass(frozen=True, slots=True)
class SdkHttpBindingFactory:
    store: DatabaseSdkHttpAuthenticationStore
    oauth: OAuthTokenProvider
    connect: Connect

    def __call__(
        self, connector_id: UUID, snapshot: SdkHttpAuthenticationSnapshot, revalidate: Admission,
    ) -> HttpBinding:
        origins = {name: entry.authentication.origin for name, entry in snapshot.configured.items()}
        transport = AdmittedSdkHttpsTransport(connector_id, snapshot, revalidate, self)
        return HttpBinding(frozenset(origins), transport, origins)


@dataclass(frozen=True, slots=True)
class AdmittedSdkHttpsTransport:
    connector_id: UUID
    snapshot: SdkHttpAuthenticationSnapshot
    revalidate: Admission
    factory: SdkHttpBindingFactory

    def _binding(self, request: HttpRequest) -> tuple[VersionedSdkHttpAuthentication, dict[str, str]]:
        entry = self.snapshot.configured.get(request.target)
        if entry is None or not entry.available:
            raise HttpPolicyDenied("SDK HTTPS request denied")

        target = next((item for item in self.snapshot.targets if item.target_id == request.target), None)
        if target is None or not accepts_metadata(target, entry.authentication):
            raise HttpPolicyDenied("SDK HTTPS authentication unavailable")
        declared = target.token_headers
        if not declared.items() >= set(request.token_headers):
            raise HttpPolicyDenied("SDK HTTPS token mapping unavailable")
        reserved = {name.lower() for name in declared.values()}
        if any(name.lower() in reserved for name, _ in request.headers):
            raise HttpPolicyDenied("SDK HTTPS header conflict")

        return entry, declared

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        entry, declared = self._binding(request)
        key = SdkHttpAuthenticationKey(self.connector_id, self.snapshot.active_revision_id, request.target)
        authorization: TrustedAuthorization = NoTrustedAuthorization()

        async def authorize() -> TrustedAuthorization:
            nonlocal authorization
            await self.revalidate()
            try:
                authorization = await self._credentials(key, entry, declared, request)
            except (SdkHttpAuthorizationUnavailable, OAuthTokenUnavailable):
                raise HttpPolicyDenied("SDK HTTPS credential unavailable") from None
            await self.revalidate()
            return authorization

        await self.revalidate()
        transport = self.factory.connect(request.target, entry.authentication.origin.removeprefix("https://"), authorize)
        response = await transport.send(request)
        if (
            response.status == 401 and entry.authentication.authentication_type == "oauth2"
            and isinstance(authorization, TrustedBearerAuthorization)
        ):
            self.factory.oauth.reject(key, entry.version, authorization.token)
        return response

    async def _credentials(
        self, key: SdkHttpAuthenticationKey, entry: VersionedSdkHttpAuthentication,
        declared: dict[str, str], request: HttpRequest,
    ) -> TrustedAuthorization:
        store = self.factory.store
        mode = entry.authentication.authentication_type
        if request.token_headers:
            tokens = await store.header_tokens_for(key, entry.version, declared)
            return TrustedHeaderAuthorization(tokens={name: tokens[slot] for slot, name in request.token_headers})
        if mode == "oauth2":
            credentials = await store.oauth2_for(key, entry.version)
            issued = await self.factory.oauth.access_token(key, entry.version, credentials, self.revalidate)
            return TrustedBearerAuthorization(
                token=issued, protected_values=(SecretStr(credentials.client_id), credentials.client_secret),
            )
        if mode == "bearer":
            return TrustedBearerAuthorization(token=await store.bearer_token_for(key, entry.version))
        return NoTrustedAuthorization()
