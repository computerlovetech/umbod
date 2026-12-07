from tests.support.personal_oauth_diagnostics import RecordingOAuthFailureObserver
from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
import asyncio
from collections.abc import Callable

import pytest
from pydantic import SecretStr

from tests.umbod.core.connectors.downstream_mcp.test_personal_refresh import refresh_store, reservation
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.connections.health_models import PersonalAuthorizationHealthQuery
from umbod.core.connectors.downstream_mcp.personal.connections.inventory_models import PersonalConnectorQuery, PersonalConnectorSelection
from umbod.core.connectors.downstream_mcp.personal.connections.models import Authorized
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.models import CompletePersonalRefresh, FailPersonalRefresh, PersonalRefreshConflict, PersonalRefreshReconnectRequired, PersonalRefreshUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.ports import PersonalRefreshStore
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.provider_models import PersonalOAuthRefreshDenied, RefreshPersonalOAuth
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.service import PersonalRefreshService
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureEvidence
from umbod.core.invocation.diagnostics import NoDownstreamResponse
from umbod.core.persistence import PersistenceBusyError, PersistenceOperationError

__all__ = ["runtime_case", "refresh_store"]


class AvailableInventory:
    async def get(self, query: PersonalConnectorQuery) -> PersonalConnectorSelection:
        return PersonalConnectorSelection(connector_id=query.connector_id, display_name="Personal", capability_description="Personal tools", enabled=True, has_authorization=True)


class ControlledRefreshProvider:
    def __init__(self, result: Callable[[RefreshPersonalOAuth], Authorized], hold: bool = False) -> None:
        self._result = result
        self._hold = hold
        self.started = asyncio.Event()
        self.commands: list[RefreshPersonalOAuth] = []

    async def refresh(self, command: RefreshPersonalOAuth) -> Authorized:
        self.commands.append(command)
        self.started.set()
        if self._hold:
            await asyncio.Event().wait()
        return self._result(command)


def service(case: RuntimeCase, store: PersonalRefreshStore, provider: ControlledRefreshProvider) -> PersonalRefreshService:
    return PersonalRefreshService(captured_personal_caller(case.query.key.principal, case.query.group_ids), AvailableInventory(), store, provider, lambda: case.query.now, failures=RecordingOAuthFailureObserver())


def success(command: RefreshPersonalOAuth) -> Authorized:
    return authorize_personal_grant(command.grant.model_copy(update={"access_token": SecretStr("renewed-token")}))


def denial(command: RefreshPersonalOAuth) -> Authorized:
    raise PersonalOAuthRefreshDenied(OAuthFailureEvidence(
        stage="refresh", reason="provider_rejected", downstream_response=NoDownstreamResponse(),
    ))


def operational_failure(command: RefreshPersonalOAuth) -> Authorized:
    raise RuntimeError("secret-raw-provider-error")


@pytest.mark.asyncio
async def test_service_exchanges_exactly_once_and_never_discovers(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    provider = ControlledRefreshProvider(success)
    await service(runtime_case, refresh_store, provider).refresh("personal")
    assert len(provider.commands) == 1
    assert provider.commands[0].timeout_seconds == 20
    assert provider.commands[0].grant.key == runtime_case.query.key


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_result,expected,reason", [(denial, PersonalRefreshReconnectRequired, "refresh_denied"), (operational_failure, PersonalRefreshUnavailable, "refresh_uncertain")])
async def test_failure_is_secret_free_and_durable(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase, provider_result: Callable[[RefreshPersonalOAuth], Authorized], expected: type[Exception], reason: str) -> None:
    provider = ControlledRefreshProvider(provider_result)
    failures = RecordingOAuthFailureObserver()
    refresh = PersonalRefreshService(
        captured_personal_caller(runtime_case.query.key.principal, runtime_case.query.group_ids),
        AvailableInventory(), refresh_store, provider, lambda: runtime_case.query.now, failures=failures,
    )
    with pytest.raises(expected) as caught:
        await refresh.refresh("personal")
    assert failures.failures == [("personal", OAuthFailureEvidence(
        stage="refresh", reason="provider_rejected" if provider_result is denial else "unexpected_failure",
        downstream_response=NoDownstreamResponse(),
    ))]
    assert "secret-raw" not in str(caught.value)
    assert len(provider.commands) == 1
    health = await runtime_case.bundle.personal_authorization_health.get(PersonalAuthorizationHealthQuery(key=runtime_case.query.key, now=runtime_case.query.now))
    assert health.model_dump() == {"state": "reconnect_required", "reason": reason}


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [PersistenceBusyError, PersistenceOperationError])
async def test_completion_persistence_failure_preserves_old_grant_and_records_sanitized_uncertainty(
    refresh_store: PersonalRefreshStore,
    runtime_case: RuntimeCase,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[RuntimeError],
) -> None:
    async def unavailable_completion(command: CompletePersonalRefresh) -> None:
        raise error_type("private-persistence-error")

    monkeypatch.setattr(refresh_store, "complete", unavailable_completion)
    old = await runtime_case.bundle.personal_connections.get(runtime_case.query.key)
    failures = RecordingOAuthFailureObserver()
    refresh = PersonalRefreshService(
        captured_personal_caller(runtime_case.query.key.principal, runtime_case.query.group_ids),
        AvailableInventory(), refresh_store, ControlledRefreshProvider(success), lambda: runtime_case.query.now, failures=failures,
    )

    with pytest.raises(PersonalRefreshUnavailable) as caught:
        await refresh.refresh("personal")
    assert "private-persistence-error" not in str(caught.value)
    assert failures.failures == [("personal", OAuthFailureEvidence(
        stage="refresh", reason="unexpected_failure", downstream_response=NoDownstreamResponse(),
    ))]
    health = await runtime_case.bundle.personal_authorization_health.get(PersonalAuthorizationHealthQuery(key=runtime_case.query.key, now=runtime_case.query.now))
    assert health.model_dump() == {"state": "reconnect_required", "reason": "refresh_uncertain"}
    assert await runtime_case.bundle.personal_connections.get(runtime_case.query.key) == old


@pytest.mark.asyncio
async def test_actual_cancellation_is_preserved_after_durable_uncertainty(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    provider = ControlledRefreshProvider(success, hold=True)
    task = asyncio.create_task(service(runtime_case, refresh_store, provider).refresh("personal"))
    await provider.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    health = await runtime_case.bundle.personal_authorization_health.get(PersonalAuthorizationHealthQuery(key=runtime_case.query.key, now=runtime_case.query.now))
    assert health.model_dump() == {"state": "reconnect_required", "reason": "refresh_uncertain"}
    assert len(provider.commands) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_secondary_recovery_failure_preserves_primary_refresh_outcome(
    refresh_store: PersonalRefreshStore,
    runtime_case: RuntimeCase,
    monkeypatch: pytest.MonkeyPatch,
    cancelled: bool,
) -> None:
    async def unavailable_recovery(command: FailPersonalRefresh) -> None:
        raise PersistenceOperationError("private recovery failure")

    monkeypatch.setattr(refresh_store, "fail", unavailable_recovery)
    failures = RecordingOAuthFailureObserver()
    provider = ControlledRefreshProvider(denial, hold=cancelled)
    refresh = PersonalRefreshService(
        captured_personal_caller(runtime_case.query.key.principal, runtime_case.query.group_ids),
        AvailableInventory(), refresh_store, provider, lambda: runtime_case.query.now, failures=failures,
    )
    task = asyncio.create_task(refresh.refresh("personal"))
    if cancelled:
        await provider.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(PersonalRefreshReconnectRequired):
            await task
    reasons = [failure.reason for _, failure in failures.failures]
    assert reasons == (["unexpected_failure"] if cancelled else ["provider_rejected", "unexpected_failure"])
    assert "private recovery failure" not in repr(failures.failures)


@pytest.mark.asyncio
async def test_conflict_is_rejected_before_any_provider_contact(refresh_store: PersonalRefreshStore, runtime_case: RuntimeCase) -> None:
    await refresh_store.reserve(reservation(runtime_case))
    provider = ControlledRefreshProvider(success)
    with pytest.raises(PersonalRefreshConflict):
        await service(runtime_case, refresh_store, provider).refresh("personal")
    assert not provider.commands
