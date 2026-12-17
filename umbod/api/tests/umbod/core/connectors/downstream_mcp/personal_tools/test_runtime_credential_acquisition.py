import asyncio
from tests.support.personal_renewal import FixedPersonalCaller, UnsupportedRenewal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from unittest.mock import Mock

import pytest
from pydantic import SecretStr

from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, install_authorization, runtime_case
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.personal.connections import UnavailablePersonalCaller
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools import (
    PersonalAuthorizationRequired,
    PersonalDiscoveryAdmission,
    PersonalRuntimeCredentialSource,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
    PersonalToolAdmission,
    PersonalToolCall,
    PersonalToolDiscoveryService,
    PersonalToolInventory,
    PersonalToolResult,
    PersonalToolRuntimeService,
)
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE
from umbod.core.persistence import DatabaseSession, DeleteQuery, NoFilter, TransactionMode

from .runtime_support import execution_case

__all__ = ["runtime_case"]


def guard_transport_transactions(runtime_case: RuntimeCase, transport: InMemoryPersonalMcpTransport, monkeypatch: pytest.MonkeyPatch) -> None:
    original_session = runtime_case.database.session
    original_list = transport.list_tools
    original_call = transport.call_tool
    active_sessions = 0

    @asynccontextmanager
    async def tracked_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        nonlocal active_sessions
        async with original_session(mode=mode) as session:
            active_sessions += 1
            try:
                yield session
            finally:
                active_sessions -= 1

    async def list_tools(target: PersonalRuntimeTarget) -> PersonalToolInventory:
        assert active_sessions == 0
        return await original_list(target)

    async def call_tool(command: PersonalToolCall) -> PersonalToolResult:
        assert active_sessions == 0
        return await original_call(command)

    monkeypatch.setattr(runtime_case.database, "session", tracked_session)
    monkeypatch.setattr(transport, "list_tools", list_tools)
    monkeypatch.setattr(transport, "call_tool", call_tool)


@pytest.mark.asyncio
async def test_discovery_and_invocation_share_the_saved_grant_and_dispatch_outside_transactions(runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    query = runtime_case.query
    credentials = Mock(spec=PersonalRuntimeCredentialSource, wraps=bundle.personal_runtime_credentials)
    transport = execution.transport
    guard_transport_transactions(runtime_case, transport, monkeypatch)
    discovery = PersonalToolDiscoveryService(credentials, bundle.personal_tool_access, transport, lambda: query.now, renewal=UnsupportedRenewal())
    runtime = PersonalToolRuntimeService(execution.caller, bundle.personal_tool_access, credentials, transport, lambda: query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(execution.caller))

    assert (await discovery.discover(query)).tool_count == 1
    record, = await read_available(bundle, query)
    command = execution.command.model_copy(update={"inventory_revision": record.inventory_revision})
    assert (await runtime.execute(command)).result["structuredContent"] == {"owner": "owner"}

    discover_call, invoke_call = credentials.acquire.await_args_list
    discover_admission = discover_call.args[0]
    invoke_admission = invoke_call.args[0]
    assert isinstance(discover_admission, PersonalDiscoveryAdmission)
    assert isinstance(invoke_admission, PersonalToolAdmission)
    assert discover_call.args[1]() == invoke_call.args[1]() == query.now
    assert discover_admission.binding == invoke_admission.binding
    assert discover_admission.binding.key == query.key
    assert not hasattr(discover_admission.binding, "access_token")
    assert not hasattr(invoke_admission, "target")
    assert "owner-token" not in repr((discover_admission, invoke_admission))
    expected_token = runtime_case.grant.access_token
    assert transport.list_requests[0].access_token == transport.calls[0].target.access_token == expected_token
    assert transport.list_requests[0].key == transport.calls[0].target.key == query.key


@pytest.mark.asyncio
async def test_discovery_withdrawn_connector_permission_skips_credentials_and_transport(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    query = runtime_case.query
    credentials = Mock(spec=PersonalRuntimeCredentialSource, wraps=bundle.personal_runtime_credentials)
    discovery = PersonalToolDiscoveryService(credentials, bundle.personal_tool_access, execution.transport, lambda: query.now, renewal=UnsupportedRenewal())
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))

    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await discovery.discover(query)

    assert type(caught.value) is PersonalRuntimeUnavailable
    credentials.acquire.assert_not_awaited()
    assert execution.transport.list_requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("denial", ("unavailable_caller", "unknown_tool", "mismatched_fingerprint"))
async def test_denied_invocation_skips_credentials_and_transport(runtime_case: RuntimeCase, denial: Literal["unavailable_caller", "unknown_tool", "mismatched_fingerprint"]) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    credentials = Mock(spec=PersonalRuntimeCredentialSource, wraps=bundle.personal_runtime_credentials)
    command = execution.command
    caller = execution.caller if denial != "unavailable_caller" else UnavailablePersonalCaller(kind="unavailable")
    if denial == "unknown_tool":
        command = command.model_copy(update={"identity": command.identity.model_copy(update={"capability_key": "unknown"})})
    if denial == "mismatched_fingerprint":
        command = command.model_copy(update={"fingerprint": "0" * 64})
    runtime = PersonalToolRuntimeService(caller, bundle.personal_tool_access, credentials, execution.transport, lambda: runtime_case.query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(caller))

    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal tool unavailable$") as caught:
        await runtime.execute(command)

    assert type(caught.value) is PersonalRuntimeUnavailable
    credentials.acquire.assert_not_awaited()
    assert execution.transport.calls == execution.transport.list_requests == []


@pytest.mark.asyncio
async def test_discovery_grant_rotation_between_admission_and_acquisition_prevents_dispatch(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    query = runtime_case.query
    credentials = Mock(spec=PersonalRuntimeCredentialSource, wraps=bundle.personal_runtime_credentials)
    replacement = runtime_case.grant.model_copy(update={"access_token": SecretStr("replacement-token")})

    async def rotate_grant(admission: PersonalDiscoveryAdmission, clock: Callable[[], datetime]) -> PersonalRuntimeTarget:
        await install_authorization(runtime_case, authorize_personal_grant(replacement))
        return await bundle.personal_runtime_credentials.acquire(admission, clock)

    credentials.acquire.side_effect = rotate_grant
    discovery = PersonalToolDiscoveryService(credentials, bundle.personal_tool_access, execution.transport, lambda: query.now, renewal=UnsupportedRenewal())

    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await discovery.discover(query)

    assert type(caught.value) is PersonalRuntimeUnavailable
    credentials.acquire.assert_awaited_once()
    assert execution.transport.list_requests == []
    assert (await runtime_case.store.resolve(query)).access_token == replacement.access_token


@pytest.mark.asyncio
async def test_invocation_inventory_rotation_between_admission_and_acquisition_prevents_dispatch(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    query = runtime_case.query
    credentials = Mock(spec=PersonalRuntimeCredentialSource, wraps=bundle.personal_runtime_credentials)
    discovery = PersonalToolDiscoveryService(bundle.personal_runtime_credentials, bundle.personal_tool_access, execution.transport, lambda: query.now, renewal=UnsupportedRenewal())

    async def rotate_inventory(admission: PersonalToolAdmission, clock: Callable[[], datetime]) -> PersonalRuntimeTarget:
        await discovery.discover(query)
        return await bundle.personal_runtime_credentials.acquire(admission, clock)

    credentials.acquire.side_effect = rotate_inventory
    runtime = PersonalToolRuntimeService(execution.caller, bundle.personal_tool_access, credentials, execution.transport, lambda: query.now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(execution.caller))

    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal tool unavailable$") as caught:
        await runtime.execute(execution.command)

    assert type(caught.value) is PersonalRuntimeUnavailable
    credentials.acquire.assert_awaited_once()
    assert len(execution.transport.list_requests) == 1
    assert execution.transport.calls == []
    current, = await read_available(bundle, query)
    assert current.inventory_revision != execution.command.inventory_revision


@pytest.mark.asyncio
@pytest.mark.parametrize(("transaction_number", "expected_dispatches"), ((2, 0), (3, 1)))
async def test_discovery_cannot_acquire_or_save_after_expiry_while_waiting_for_transaction(
    runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, transaction_number: int, expected_dispatches: int
) -> None:
    execution = await execution_case(runtime_case)
    bundle = runtime_case.bundle
    query = runtime_case.query
    admission = await bundle.personal_tool_access.admit_discovery(query)
    original_session = runtime_case.database.session
    now = query.now
    attempts = 0
    waiting = asyncio.Event()
    proceed = asyncio.Event()

    @asynccontextmanager
    async def delayed_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        nonlocal attempts
        attempts += 1
        if attempts == transaction_number:
            waiting.set()
            await proceed.wait()
        async with original_session(mode=mode) as session:
            yield session

    monkeypatch.setattr(runtime_case.database, "session", delayed_session)
    service = PersonalToolDiscoveryService(bundle.personal_runtime_credentials, bundle.personal_tool_access, execution.transport, lambda: now, renewal=UnsupportedRenewal())
    async with asyncio.TaskGroup() as tasks:
        async def discover() -> str:
            with pytest.raises(PersonalAuthorizationRequired) as caught:
                await service.discover(query)
            return caught.value.reason

        discovery = tasks.create_task(discover())
        await asyncio.wait_for(waiting.wait(), timeout=3)
        now = admission.binding.inventory_expires_at
        proceed.set()

    assert discovery.result() == "expired"
    assert len(execution.transport.list_requests) == expected_dispatches
    assert (await bundle.personal_tool_access.admit_discovery(query)).inventory_revision == admission.inventory_revision
