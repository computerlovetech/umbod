import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from weakref import ReferenceType, ref

from fastmcp.server.auth import AccessToken, AuthProvider, MultiAuth
from fastmcp.server.auth.auth import TokenVerificationError
from fastmcp.server.dependencies import fastmcp_request_ctx, get_access_token
from pydantic import PrivateAttr, SecretStr, TypeAdapter, ValidationError

from umbod.core.group_grants.registry import (
    BearerBinding,
    IdentityRegistrations,
    GrantTargetNotFound,
    GrantTargetRegistry,
    ManagedCredential,
)
from umbod.core.identity import UuidHex
from umbod.core.persistence import Database

_CREDENTIAL_ID = TypeAdapter(UuidHex)

_OAUTH_SOURCE = "umbod-public-oauth"


@dataclass(frozen=True, slots=True)
class _ManagedBearer:
    kind: str
    binding: BearerBinding
    verify: Callable[[SecretStr], Awaitable[ManagedCredential | None]]


@dataclass(frozen=True, slots=True)
class ManagedAttribution:
    target_kind: str
    target_id: str
    legacy_client_id: bool


@dataclass(frozen=True, slots=True)
class _Issuance:
    issuer: object
    token: ReferenceType[AccessToken]
    client_id: str
    credential: ManagedCredential
    legacy_client_id: bool


@dataclass(frozen=True, slots=True)
class _OAuthIssuance:
    issuer: object
    token: ReferenceType[AccessToken]
    client_id: str
    original_client_id: str | None

    def matches(self, token: AccessToken) -> bool:
        if token.client_id != self.client_id or token.original_client_id != self.original_client_id:
            return False
        original = self.token()
        if original is token:
            return True
        key = "umbod:event-subscriber"
        wire = fastmcp_request_ctx.get()
        if (
            original is None or wire is None or wire._srctx.method != "events/subscribe"
            or key not in token.claims or get_access_token() is not token
        ):
            return False
        claims = {**original.claims, key: token.claims[key]}
        return token == original.model_copy(update={"claims": claims})


class _ManagedAccessToken(AccessToken):
    _issuance: _Issuance = PrivateAttr()


class PublicManagedMultiAuth(MultiAuth):
    def __init__(self, oauth: AuthProvider, bearers: tuple[_ManagedBearer, ...], registry: GrantTargetRegistry) -> None:
        super().__init__(server=oauth, server_source_id=_OAUTH_SOURCE)
        self._bearers = bearers
        self._managed_sources = frozenset(bearer.binding.source for bearer in bearers)
        self._registry = registry
        self._issuer = object()

    @property
    def registry(self) -> GrantTargetRegistry:
        return self._registry

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            bearer = None
            for candidate in self._bearers:
                recognized = candidate.binding.recognizes(token)
                if recognized is False:
                    continue
                if recognized is not True or bearer is not None:
                    return None
                bearer = candidate
            if bearer is None:
                verified = await super().verify_token(token)
                if verified is not None:
                    verified._umbod_oauth = _OAuthIssuance(
                        self._issuer, ref(verified), verified.client_id, verified.original_client_id,
                    )
                return verified
            credential = await bearer.verify(SecretStr(token))
        except Exception:
            raise TokenVerificationError("Credential verification unavailable") from None
        if type(credential) is not ManagedCredential:
            return None
        return self._issue(bearer, credential)

    def subscriber_provider(self, token: AccessToken) -> AuthProvider | None:
        if type(token) is not AccessToken or token.token or not token.original_client_id:
            return None
        expected = [_OAUTH_SOURCE, token.original_client_id, token.claims.get("iss"), token.subject]
        return self.server if token.client_id == json.dumps(expected, separators=(",", ":")) else None

    def _issue(self, bearer: _ManagedBearer, credential: ManagedCredential) -> AccessToken | None:
        if credential.audience != "umbod:mcp":
            return None
        try:
            adapter = self.registry.adapter(credential.target)
            _CREDENTIAL_ID.validate_python(credential.credential_id)
        except GrantTargetNotFound, ValidationError:
            return None
        if adapter.kind != bearer.kind or adapter.verify is None:
            return None
        target_id = credential.target.target_id
        client_id = json.dumps([bearer.binding.source, target_id, None, None], separators=(",", ":"))
        verified = _ManagedAccessToken(
            token="", client_id=client_id, original_client_id=target_id, scopes=list(self.required_scopes),
        )
        verified._issuance = _Issuance(self._issuer, ref(verified), client_id, credential, bearer.binding.legacy_client_id)
        return verified


def create_public_managed_auth(
    oauth: AuthProvider, database: Database, identities: IdentityRegistrations,
) -> PublicManagedMultiAuth:
    bearers = tuple(
        _ManagedBearer(entry.target.kind, entry.bearer, entry.bearer.verifier_factory(database, identities.registry))
        for entry in identities.entries if entry.bearer is not None
    )
    if not all(callable(bearer.verify) for bearer in bearers):
        raise ValueError("Invalid managed bearer verifier")
    return PublicManagedMultiAuth(oauth, bearers, identities.registry)


def _qualified_source(token: object) -> str | None:
    if not isinstance(token, AccessToken):
        return None
    try:
        components = json.loads(token.client_id)
    except (TypeError, ValueError, RecursionError):
        return None
    match components:
        case [str(source), str(), issuer, subject] if (
            (issuer is None or isinstance(issuer, str))
            and (subject is None or isinstance(subject, str))
        ):
            return source
        case _:
            return None


def _verified_issuance(provider: object, token: object) -> _Issuance | None:
    if type(provider) is not PublicManagedMultiAuth or type(token) is not _ManagedAccessToken:
        return None
    issuance = getattr(token, "_issuance", None)
    if (
        type(issuance) is _Issuance and issuance.issuer is provider._issuer and issuance.token() is token
        and token.client_id == issuance.client_id and token.original_client_id == issuance.credential.target.target_id
    ):
        return issuance
    return None


def verified_managed_credential(provider: object, token: object) -> ManagedCredential | None:
    issuance = _verified_issuance(provider, token)
    return issuance.credential if issuance else None


def verified_managed_attribution(provider: object, token: object) -> ManagedAttribution | None:
    issuance = _verified_issuance(provider, token)
    if issuance is None:
        return None
    target = issuance.credential.target
    return ManagedAttribution(target.kind, target.target_id, issuance.legacy_client_id)


def is_managed_access_token(provider: object, token: object) -> bool:
    return type(provider) is PublicManagedMultiAuth and (
        isinstance(token, _ManagedAccessToken) or _qualified_source(token) in provider._managed_sources
    )


def effective_oauth_provider(provider: object, token: object) -> object:
    if isinstance(token, _ManagedAccessToken):
        return None
    if type(provider) is PublicManagedMultiAuth:
        if not isinstance(token, AccessToken) or _qualified_source(token) != _OAUTH_SOURCE:
            return None
        binding = getattr(token, "_umbod_oauth", None)
        if type(binding) is _OAuthIssuance and binding.issuer is provider._issuer and binding.matches(token):
            return provider.server
        return None
    return provider
