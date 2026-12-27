import asyncio

import pytest
from pydantic import SecretStr

from tests.support.personal_oauth_diagnostics import RecordingOAuthFailureObserver
from tests.support.personal_runtime_cases import RuntimeCase, install_authorization
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.personal.connections import Authorized
from umbod.core.connectors.downstream_mcp.personal.oauth.grants import (
    AbsentPersonalRefreshToken,
    PersonalOAuthGrant,
    PresentPersonalRefreshToken,
    UnknownPersonalTokenLifetime,
    authorize_personal_grant,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import (
    PersonalOAuthRefreshTemporary,
    PersonalOAuthRefreshUnsupported,
    PersonalRefreshClientUnsupported,
    PersonalRefreshChanged,
    PersonalRefreshConflict,
    PersonalRefreshService,
    PersonalRefreshStore,
    PersonalRefreshSuccessor,
    PersonalRefreshTemporary,
    PersonalRefreshUnavailable,
    PersonalRefreshUnsupported,
    RefreshPersonalOAuth,
    ReservePersonalRenewal,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.metrics import RefreshMetrics
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.refresh import EncryptedPersonalRefreshStore

from .personal_caller_support import captured_personal_caller
from .test_personal_refresh import refresh_store, reservation
from .test_personal_refresh_service import AvailableInventory, ControlledRefreshProvider, operational_failure, service, success
from .test_personal_runtime_authorizations import runtime_case


__all__ = ["refresh_store", "runtime_case"]


class WaitingReplica(EncryptedPersonalRefreshStore):
    def __init__(self, case: RuntimeCase) -> None:
        super().__init__(case.database, AuthenticatedTextCipher("runtime-secret"), lambda: case.query.now)
        self.waiting = asyncio.Event()

    async def successor(self, command: ReservePersonalRenewal) -> PersonalRefreshSuccessor:
        self.waiting.set()
        return await super().successor(command)


class PausedProvider(ControlledRefreshProvider):
    def __init__(self) -> None:
        super().__init__(success)
        self.resume = asyncio.Event()

    async def refresh(self, command: RefreshPersonalOAuth) -> Authorized:
        result = await super().refresh(command)
        await self.resume.wait()
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_replica_joins_one_committed_refresh(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase, manual: bool) -> None:
    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = PausedProvider()
    owner = service(runtime_case, refresh_store, provider)
    replica = WaitingReplica(runtime_case)
    waiter = service(runtime_case, replica, provider)
    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(owner.refresh("personal") if manual else owner.renew("personal", original.revision))
        await provider.started.wait()
        second = tasks.create_task(waiter.renew("personal", original.revision))
        await replica.waiting.wait()
        provider.resume.set()
    current = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    assert current.revision != original.revision
    assert first.result() == (None if manual else current.revision)
    assert second.result() == current.revision
    assert await waiter.renew("personal", original.revision) == current.revision
    assert len(provider.commands) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("manual,expected", [(True, PersonalRefreshUnavailable), (False, PersonalRefreshChanged)])
async def test_disconnect_during_exchange_does_not_restore_authorization(
    refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase, manual: bool, expected: type[Exception],
) -> None:
    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = PausedProvider()
    owner = service(runtime_case, refresh_store, provider)
    async with asyncio.timeout(2):
        task = asyncio.create_task(owner.refresh("personal") if manual else owner.renew("personal", original.revision))
        await provider.started.wait()
        disconnected = await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
        provider.resume.set()
        with pytest.raises(expected):
            await task
    assert await runtime_case.bundle.personal_connections.get(runtime_case.query.key) == disconnected


@pytest.mark.asyncio
async def test_wait_deadline_never_takes_over_claim(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    current = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    await refresh_store.reserve(reservation(runtime_case))
    provider = ControlledRefreshProvider(success)
    metrics = RefreshMetrics()
    waiter = PersonalRefreshService(
        captured_personal_caller(runtime_case.query.key.principal, runtime_case.query.group_ids),
        AvailableInventory(), refresh_store, provider, lambda: runtime_case.query.now,
        failures=RecordingOAuthFailureObserver(), wait_seconds=0.01, metrics=metrics,
    )
    with pytest.raises(PersonalRefreshConflict):
        await waiter.renew("personal", current.revision)
    assert not provider.commands
    assert metrics.snapshot()["conflict"] == 1
    assert metrics.snapshot()["attempt"] == 0


@pytest.mark.asyncio
async def test_identical_reconnect_is_not_a_renewal(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
    await install_authorization(runtime_case, original.authorization)
    assert (await runtime_case.bundle.personal_connections.get(runtime_case.query.key)).revision != original.revision
    provider = ControlledRefreshProvider(success)
    with pytest.raises(PersonalRefreshChanged):
        await service(runtime_case, refresh_store, provider).renew("personal", original.revision)
    assert not provider.commands


@pytest.mark.asyncio
async def test_invalid_client_blocks_repeated_exchange_without_denied_grant(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    def invalid_client(command: RefreshPersonalOAuth) -> Authorized:
        raise PersonalOAuthRefreshUnsupported()

    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = ControlledRefreshProvider(invalid_client)
    for store in (refresh_store, WaitingReplica(runtime_case)):
        with pytest.raises(PersonalRefreshClientUnsupported):
            await service(runtime_case, store, provider).renew("personal", original.revision)
    assert len(provider.commands) == 1
    assert await runtime_case.bundle.personal_connections.get(runtime_case.query.key) == original


@pytest.mark.asyncio
async def test_uncertain_exchange_cannot_be_retried_on_another_replica(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = ControlledRefreshProvider(operational_failure)
    for store in (refresh_store, WaitingReplica(runtime_case)):
        with pytest.raises(PersonalRefreshUnavailable):
            await service(runtime_case, store, provider).renew("personal", original.revision)
    assert len(provider.commands) == 1


@pytest.mark.asyncio
async def test_retired_refresh_token_does_not_prevent_waiters_using_new_access(
    refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase,
) -> None:
    def final_access(command: RefreshPersonalOAuth) -> Authorized:
        return authorize_personal_grant(command.grant.model_copy(update={
            "access_token": SecretStr("final-access"),
            "refresh_token": AbsentPersonalRefreshToken(),
        }))

    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = ControlledRefreshProvider(final_access)
    revision = await service(runtime_case, refresh_store, provider).renew("personal", original.revision)
    waiter = service(runtime_case, WaitingReplica(runtime_case), provider)
    assert await waiter.renew("personal", original.revision) == revision
    target = await runtime_case.store.resolve(runtime_case.query)
    assert target.access_token == SecretStr("final-access")
    with pytest.raises(PersonalRefreshUnsupported):
        await waiter.renew("personal", revision)
    assert len(provider.commands) == 1


@pytest.mark.asyncio
async def test_pre_send_failure_preserves_grant_for_later_rotation_without_expiry(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    def not_sent(command: RefreshPersonalOAuth) -> Authorized:
        raise PersonalOAuthRefreshTemporary()

    def rotate(command: RefreshPersonalOAuth) -> Authorized:
        return authorize_personal_grant(command.grant.model_copy(update={
            "lifetime": UnknownPersonalTokenLifetime(),
            "refresh_token": PresentPersonalRefreshToken(token=SecretStr("rotated")),
        }))

    original = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    provider = ControlledRefreshProvider(not_sent)
    with pytest.raises(PersonalRefreshTemporary):
        await service(runtime_case, refresh_store, provider).renew("personal", original.revision)
    assert len(provider.commands) == 1
    assert await runtime_case.bundle.personal_connections.get(runtime_case.query.key) == original
    retry = service(runtime_case, WaitingReplica(runtime_case), ControlledRefreshProvider(rotate))
    revision = await retry.renew("personal", original.revision)
    current = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    assert revision == current.revision != original.revision
    grant = PersonalOAuthGrant.model_validate_json(current.authorization.authorization.get_secret_value())
    assert grant.lifetime == UnknownPersonalTokenLifetime()
    assert grant.refresh_token == PresentPersonalRefreshToken(token=SecretStr("rotated"))
