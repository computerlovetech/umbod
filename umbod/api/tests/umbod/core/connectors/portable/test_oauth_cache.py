import asyncio
from dataclasses import replace
from time import monotonic
from uuid import uuid4

import pytest
from pydantic import SecretStr

from umbod.core.connectors.portable.managed.http_authentication import OAuth2PortableHttp, PortableHttpAuthenticationKey
from umbod.core.connectors.portable.oauth import (
    Admission, CachedOAuthTokenProvider, IssuedToken, OAuthTokenUnavailable,
)


_KEY = PortableHttpAuthenticationKey(uuid4(), uuid4(), "api")
_VERSION = uuid4()
_CREDENTIALS = OAuth2PortableHttp(
    origin="https://api.example.test", authentication_type="oauth2", token_endpoint="https://auth.example.test/token",
    client_id="client", client_secret=SecretStr("private"), scopes=[],
)


async def admit() -> None:
    pass


class Exchange:
    def __init__(self) -> None:
        self.calls = 0
        self.lifetime = 120
        self.now = 0.0

    async def __call__(self, credentials: OAuth2PortableHttp, authorize: Admission) -> IssuedToken:
        self.calls += 1
        await authorize()
        return IssuedToken(SecretStr(f"issued-{self.calls}"), self.lifetime)


@pytest.mark.asyncio
async def test_delayed_rejection_cannot_evict_a_new_access_token() -> None:
    exchange = Exchange()
    provider = CachedOAuthTokenProvider(exchange, monotonic)
    first = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    provider.reject(_KEY, _VERSION, first)
    current = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert current != first
    provider.reject(_KEY, _VERSION, first)
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) == current
    assert exchange.calls == 2


@pytest.mark.asyncio
async def test_cached_token_expires_early_relative_to_exchange_start() -> None:
    exchange = Exchange()
    provider = CachedOAuthTokenProvider(exchange, lambda: exchange.now)

    async def delay() -> None:
        exchange.now = 15.0

    first = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, delay)
    exchange.now = 89.0
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) == first
    exchange.now = 90.0
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) != first


@pytest.mark.asyncio
@pytest.mark.parametrize("lifetime", [0, 10, 30])
async def test_unknown_or_short_lifetime_is_not_cached(lifetime: int) -> None:
    exchange = Exchange()
    exchange.lifetime = lifetime
    provider = CachedOAuthTokenProvider(exchange, monotonic)
    first = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) != first


@pytest.mark.asyncio
async def test_cache_is_partitioned_by_connector_revision_target_and_version() -> None:
    exchange = Exchange()
    provider = CachedOAuthTokenProvider(exchange, monotonic)
    first = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    for key in (
        replace(_KEY, connector_id=uuid4()), replace(_KEY, expected_active_revision_id=uuid4()),
        replace(_KEY, target_id="other"),
    ):
        assert await provider.access_token(key, _VERSION, _CREDENTIALS, admit) != first
    assert await provider.access_token(_KEY, uuid4(), _CREDENTIALS, admit) != first


@pytest.mark.asyncio
async def test_token_cache_evicts_old_entries() -> None:
    provider = CachedOAuthTokenProvider(Exchange(), monotonic)
    first = await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit)
    for _ in range(256):
        await provider.access_token(_KEY, uuid4(), _CREDENTIALS, admit)
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) != first


@pytest.mark.asyncio
async def test_concurrent_misses_share_one_exchange_despite_waiter_cancellation() -> None:
    exchange = Exchange()
    provider = CachedOAuthTokenProvider(exchange, monotonic)
    resume = asyncio.Event()
    calls = [
        asyncio.create_task(provider.access_token(_KEY, _VERSION, _CREDENTIALS, resume.wait)) for _ in range(3)
    ]
    await asyncio.sleep(0)
    calls[1].cancel()
    resume.set()
    assert await calls[0] == await calls[2]
    with pytest.raises(asyncio.CancelledError):
        await calls[1]
    assert exchange.calls == 1


@pytest.mark.asyncio
async def test_concurrent_failure_is_shared_but_not_retained() -> None:
    exchange = Exchange()
    provider = CachedOAuthTokenProvider(exchange, monotonic)

    async def deny() -> None:
        await asyncio.sleep(0)
        raise OAuthTokenUnavailable()

    results = await asyncio.gather(
        *(provider.access_token(_KEY, _VERSION, _CREDENTIALS, deny) for _ in range(3)), return_exceptions=True,
    )
    assert all(isinstance(result, OAuthTokenUnavailable) for result in results)
    assert exchange.calls == 1
    assert await provider.access_token(_KEY, _VERSION, _CREDENTIALS, admit) == SecretStr("issued-2")
