import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr

from .managed.http_authentication import OAuth2PortableHttp, PortableHttpAuthenticationKey


type Admission = Callable[[], Awaitable[None]]
type _CacheKey = tuple[PortableHttpAuthenticationKey, UUID]
_EXPIRY_SKEW_SECONDS = 30
_CAPACITY = 256


class OAuthTokenUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("OAuth token unavailable")


class OAuthTokenProvider(Protocol):
    def reject(self, key: PortableHttpAuthenticationKey, version: UUID, token: SecretStr) -> None: ...

    async def access_token(
        self, key: PortableHttpAuthenticationKey, version: UUID,
        credentials: OAuth2PortableHttp, authorize: Admission,
    ) -> SecretStr: ...


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token: SecretStr
    lifetime_seconds: int


type TokenExchange = Callable[[OAuth2PortableHttp, Admission], Awaitable[IssuedToken]]


@dataclass(frozen=True, slots=True)
class _CachedToken:
    token: SecretStr
    reuse_until: float


class CachedOAuthTokenProvider:
    def __init__(self, exchange: TokenExchange, clock: Callable[[], float]) -> None:
        self._exchange = exchange
        self._clock = clock
        self._cache: OrderedDict[_CacheKey, _CachedToken] = OrderedDict()
        self._pending: dict[_CacheKey, asyncio.Future[SecretStr | Exception]] = {}

    async def access_token(
        self, key: PortableHttpAuthenticationKey, version: UUID,
        credentials: OAuth2PortableHttp, authorize: Admission,
    ) -> SecretStr:
        identity = (key, version)
        started = self._clock()
        cached = self._cache.pop(identity, None)
        if cached and started < cached.reuse_until:
            self._cache[identity] = cached
            return cached.token
        if identity in self._pending:
            result = await asyncio.shield(self._pending[identity])
            if isinstance(result, Exception):
                raise result
            return result
        if len(self._pending) >= _CAPACITY:
            raise OAuthTokenUnavailable()
        pending = self._pending[identity] = asyncio.get_running_loop().create_future()
        try:
            issued = await self._exchange(credentials, authorize)
            self._remember(identity, issued, started)
            pending.set_result(issued.token)
            return issued.token
        except Exception as error:
            pending.set_result(error)
            raise
        finally:
            del self._pending[identity]
            if not pending.done():
                pending.set_result(OAuthTokenUnavailable())

    def reject(self, key: PortableHttpAuthenticationKey, version: UUID, token: SecretStr) -> None:
        identity = (key, version)
        cached = self._cache.get(identity)
        if cached and cached.token == token:
            del self._cache[identity]

    def _remember(self, identity: _CacheKey, issued: IssuedToken, started: float) -> None:
        reuse_until = started + issued.lifetime_seconds - _EXPIRY_SKEW_SECONDS
        if reuse_until > self._clock():
            self._cache[identity] = _CachedToken(issued.token, reuse_until)
            if len(self._cache) > _CAPACITY:
                self._cache.popitem(last=False)
