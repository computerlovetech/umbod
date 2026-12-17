from tests.support.personal_renewal import FixedPersonalCaller
from datetime import datetime, timedelta

import pytest
from pydantic import SecretStr

from tests.umbod.core.connectors.downstream_mcp.test_personal_refresh import command, completion, refresh_store, reservation
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import (
    RuntimeCase, install_authorization, runtime_case,
)
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller
from umbod.core.connectors.downstream_mcp.personal.oauth.grants import (
    ExpiringPersonalToken, PresentPersonalRefreshToken, UnknownPersonalTokenLifetime, authorize_personal_grant,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshStore
from umbod.core.connectors.downstream_mcp.personal.tools import (
    PersonalRuntimeUnavailable, PersonalToolDiscoveryService, PersonalToolRuntimeService,
)
from .runtime_support import ExecutionCase, execution_case

__all__ = ["runtime_case", "refresh_store"]


@pytest.mark.asyncio
async def test_concurrent_invocations_with_previous_inventory_join_committed_renewal(
    runtime_case: RuntimeCase, refresh_store: PersonalRefreshStore,
) -> None:
    execution = await execution_case(runtime_case)
    await refresh_store.reserve(reservation(runtime_case))
    await refresh_store.exchange(command(runtime_case))
    revision = await refresh_store.complete(completion(runtime_case))
    await execution.runtime.execute(execution.command)
    await execution.runtime.execute(execution.command)
    assert [call.target.authorization_revision for call in execution.transport.calls] == [revision, revision]
    assert len(execution.transport.list_requests) == 3


class RotatingRenewal:
    def __init__(self, case: RuntimeCase, now: datetime) -> None:
        self.case = case
        self.now = now
        self.calls = 0

    async def renew(self, connector_id: str, expected_revision: str) -> str:
        self.calls += 1
        key = self.case.query.key
        assert connector_id == key.connector_id
        connections = self.case.bundle.personal_connections
        assert (await connections.get(key)).revision == expected_revision
        grant = self.case.grant.model_copy(update={
            "access_token": SecretStr("replacement"),
            "issued_at": self.now,
            "lifetime": ExpiringPersonalToken(expires_at=self.now + timedelta(seconds=10)),
            "refresh_token": PresentPersonalRefreshToken(token=SecretStr("rotated")),
        })
        await install_authorization(self.case, authorize_personal_grant(grant))
        return (await connections.get(key)).revision


async def short_grant(case: RuntimeCase) -> ExecutionCase:
    grant = case.grant.model_copy(update={
        "lifetime": ExpiringPersonalToken(expires_at=case.query.now + timedelta(seconds=10)),
        "refresh_token": PresentPersonalRefreshToken(token=SecretStr("original")),
    })
    await install_authorization(case, authorize_personal_grant(grant))
    return await execution_case(case)


@pytest.mark.asyncio
@pytest.mark.parametrize(("elapsed", "expected"), [(0, 0), (8.999, 0), (9, 1), (10, 1), (60, 1)])
async def test_short_lived_grant_renews_only_inside_capped_window(
    runtime_case: RuntimeCase, elapsed: float, expected: int,
) -> None:
    execution = await short_grant(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=elapsed)
    renewal = RotatingRenewal(runtime_case, now)
    stores = runtime_case.bundle
    runtime = PersonalToolRuntimeService(
        execution.caller, stores.personal_tool_access, stores.personal_runtime_credentials,
        execution.transport, lambda: now, renewal=renewal, callers=FixedPersonalCaller(execution.caller),
    )
    await runtime.execute(execution.command)
    assert renewal.calls == expected
    call, = execution.transport.calls
    assert call.target.access_token.get_secret_value() == ("replacement" if expected else "owner-token")
    assert call.arguments == execution.command.arguments


@pytest.mark.asyncio
async def test_expired_explicit_discovery_uses_one_load_and_one_exchange(runtime_case: RuntimeCase) -> None:
    execution = await short_grant(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=12)
    renewal = RotatingRenewal(runtime_case, now)
    stores = runtime_case.bundle
    discovery = PersonalToolDiscoveryService(
        stores.personal_runtime_credentials, stores.personal_tool_access, execution.transport, lambda: now,
        renewal=renewal,
    )
    await discovery.discover(runtime_case.query.model_copy(update={"now": now}))
    assert renewal.calls == 1
    load, = execution.transport.list_requests
    assert load.access_token.get_secret_value() == "replacement"


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [False, True])
async def test_no_proactive_exchange_for_valid_nonrenewable_or_unknown_lifetime(
    runtime_case: RuntimeCase, unknown: bool,
) -> None:
    if unknown:
        grant = runtime_case.grant.model_copy(update={
            "lifetime": UnknownPersonalTokenLifetime(),
            "refresh_token": PresentPersonalRefreshToken(token=SecretStr("original")),
        })
        await install_authorization(runtime_case, authorize_personal_grant(grant))
    execution = await execution_case(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=3599)
    renewal = RotatingRenewal(runtime_case, now)
    stores = runtime_case.bundle
    runtime = PersonalToolRuntimeService(
        execution.caller, stores.personal_tool_access, stores.personal_runtime_credentials,
        execution.transport, lambda: now, renewal=renewal, callers=FixedPersonalCaller(execution.caller),
    )
    await runtime.execute(execution.command)
    assert renewal.calls == 0
    assert len(execution.transport.calls) == 1


@pytest.mark.asyncio
async def test_failed_rediscovery_retains_new_grant_for_explicit_load(runtime_case: RuntimeCase) -> None:
    execution = await short_grant(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=12)
    renewal = RotatingRenewal(runtime_case, now)
    stores = runtime_case.bundle
    runtime = PersonalToolRuntimeService(
        execution.caller, stores.personal_tool_access, stores.personal_runtime_credentials,
        execution.transport, lambda: now, renewal=renewal, callers=FixedPersonalCaller(execution.caller),
    )
    inventory = execution.transport.inventories.pop(runtime_case.query.key)
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime.execute(execution.command)
    assert not execution.transport.calls
    execution.transport.inventories[runtime_case.query.key] = inventory
    discovery = PersonalToolDiscoveryService(
        stores.personal_runtime_credentials, stores.personal_tool_access, execution.transport, lambda: now,
        renewal=renewal,
    )
    await discovery.discover(runtime_case.query.model_copy(update={"now": now}))
    failed, recovered = execution.transport.list_requests
    assert failed.authorization_revision == recovered.authorization_revision
    assert recovered.access_token.get_secret_value() == "replacement"
    assert renewal.calls == 1


@pytest.mark.asyncio
async def test_deactivated_tool_cannot_use_renewed_credential_even_for_rediscovery(runtime_case: RuntimeCase) -> None:
    execution = await short_grant(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=12)
    stores = runtime_case.bundle

    class DeactivatingRenewal(RotatingRenewal):
        async def renew(self, connector_id: str, expected_revision: str) -> str:
            revision = await super().renew(connector_id, expected_revision)
            await stores.activations.set_status(
                CapabilityRef("downstream_mcp", connector_id, "tool", "read"), ActivationStatus.DISABLED,
            )
            return revision

    renewal = DeactivatingRenewal(runtime_case, now)
    runtime = PersonalToolRuntimeService(
        execution.caller, stores.personal_tool_access, stores.personal_runtime_credentials,
        execution.transport, lambda: now, renewal=renewal, callers=FixedPersonalCaller(execution.caller),
    )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime.execute(execution.command)
    assert renewal.calls == 1
    assert not execution.transport.list_requests
    assert not execution.transport.calls


@pytest.mark.asyncio
async def test_removed_group_during_renewal_prevents_rediscovery_and_dispatch(runtime_case: RuntimeCase) -> None:
    execution = await short_grant(runtime_case)
    now = runtime_case.query.now + timedelta(seconds=12)
    renewal = RotatingRenewal(runtime_case, now)
    stores = runtime_case.bundle

    class RemovedMembership:
        async def get_caller(self) -> PersonalCaller:
            groups = execution.caller.groups.model_copy(update={"group_ids": ()})
            return execution.caller.model_copy(update={"groups": groups})

    runtime = PersonalToolRuntimeService(
        execution.caller, stores.personal_tool_access, stores.personal_runtime_credentials,
        execution.transport, lambda: now, renewal=renewal, callers=RemovedMembership(),
    )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime.execute(execution.command)
    assert renewal.calls == 1
    assert not execution.transport.list_requests
    assert not execution.transport.calls
