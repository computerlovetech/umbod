import asyncio
from tests.support.personal_renewal import UnsupportedRenewal
from dataclasses import replace
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from tests.support.tool_exposure import provider_exposure
from umbod.mcp.connectors.downstream_mcp.personal_runtime import McpPersonalCallerProvider, McpPersonalToolRuntime
from typing import cast
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from umbod.core.persistence import PersistenceOperationError, ReadSession
from umbod.core.persistence.ports import RowT, KeyT, ResultT
from umbod.core.persistence.query import Table, Query

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.mcp.tools.gateway.authorization import RestrictedConnectorTools
from fastmcp.server.middleware import AuthMiddleware

from tests.support.native_tool_states import enabled_native_tool_states, native_tool_options
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool, enable_tool, replace_policy
from tests.umbod.mcp.connectors.downstream_mcp.personal_runtime_support import execution_case, renewal_for
from tests.umbod.mcp.connectors.downstream_mcp.test_personal_execution_pipeline import InvocationLog, provider_for
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.downstream_mcp.personal.connections.models import SetPersonalConnectionEnabled
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalToolInventory
from umbod.core.connectors.downstream_mcp.personal.tools.models import PersonalToolDiscoveryQuery, PersonalToolRecord
from umbod.core.connectors.downstream_mcp.personal.tools.ports import PersonalToolDiscoveryReader
from umbod.core.connectors.downstream_mcp.personal.tools.service import PersonalToolDiscoveryService
from umbod.core.invocation import ConnectorInvocation, PermitAllConnectorInvocationPolicy
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.connectors.downstream_mcp.personal_discovery import PersonalDiscoveryOperations
from umbod.mcp.connectors.downstream_mcp.personal_runtime import PersonalDiscoveryMiddleware, PersonalToolReservationMiddleware, personal_tool_permission_check
from umbod.mcp.connectors.downstream_mcp.provider import reset_request_connector_scope, set_request_connector_scope
from tests.support.public_tools import register_public_connector_tools
from umbod.mcp.tools.gateway.runtime import ToolExposureRuntime
from tests.support import InMemoryMcpMetricsRecorder
from umbod.mcp.signals import SignalToolExecutionPipelineFactory
from tests.umbod.mcp.personal_caller_support import personal_settings

__all__ = ["runtime_case"]


class CountingReader:
    def __init__(self, reader: PersonalToolDiscoveryReader) -> None:
        self.reader = reader
        self.queries: list[PersonalToolDiscoveryQuery] = []

    async def read_available(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        raise AssertionError("MCP discovery must not filter by execution readiness")


    async def read_discoverable(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        self.queries.append(query)
        return await self.reader.read_discoverable(query)


class PausedReader(CountingReader):
    def __init__(self, reader: PersonalToolDiscoveryReader) -> None:
        super().__init__(reader)
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def read_discoverable(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        self.queries.append(query)
        self.started.set()
        try:
            await self.resume.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return await self.reader.read_discoverable(query)


class PausedReadSession:
    def __init__(self, session: ReadSession, started: asyncio.Event, resume: asyncio.Event) -> None:
        self.session = session
        self.started = started
        self.resume = resume

    async def find_one(self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> ResultT | None:
        result = await self.session.find_one(table, query)
        self.started.set()
        await self.resume.wait()
        return result

    async def find_many(self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> Sequence[ResultT]:
        return await self.session.find_many(table, query)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count", (1, 40))
@pytest.mark.parametrize("exposure", ("direct", "scoped", "deferred", "codemode"))
async def test_public_discovery_reads_one_inventory_with_outer_authorization(runtime_case: RuntimeCase, tool_count: int, exposure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    execution = await execution_case(runtime_case)
    execution.transport.inventories[runtime_case.query.key] = PersonalToolInventory(tools=tuple(approved_tool(f"read_{index}") for index in range(tool_count)))
    tools = execution.transport.inventories[runtime_case.query.key].tools
    await replace_policy(runtime_case, tools)
    for tool in tools:
        await enable_tool(runtime_case, tool.identity.downstream_name)
    await PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, execution.transport, lambda: runtime_case.query.now, renewal=UnsupportedRenewal()).discover(runtime_case.query)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as operation:
        owner = operation.owner
    reader = CountingReader(owner.reader)
    owner.reader = reader
    public = FastMCP("personal-budget", middleware=[PersonalDiscoveryMiddleware(provider), AuthMiddleware(auth=personal_tool_permission_check(lambda context: True)), PersonalToolReservationMiddleware(provider)])
    if exposure in ("direct", "scoped"):
        public.add_provider(provider)
    else:
        signals = invocation_signals(InMemoryMcpMetricsRecorder())
        await register_public_connector_tools(public, connector_code_execution_timeout_seconds=30.0, signals=signals, execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()), connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(), connector_publishing_store=runtime_case.bundle.publishing, connector_tool_mappings=[], **native_tool_options(enabled_native_tool_states()), provider_exposure=provider_exposure(exposure, runtime_case.query.key.connector_id))
        cast(ToolExposureRuntime, public.tool_exposure_runtime).add_gateway_provider(provider)

    async def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Discovery must not read authoritative stores")

    for store, method in ((runtime_case.bundle.definitions, "list"), (runtime_case.bundle.definitions, "get"), (runtime_case.bundle.credentials, "get"), (runtime_case.bundle.catalogs, "get"), (runtime_case.bundle.publishing, "is_published")):
        monkeypatch.setattr(store, method, forbidden)
    read_session = runtime_case.database.read_session
    sessions: list[object] = []

    @asynccontextmanager
    async def counted_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            sessions.append(session)
            yield session

    def forbidden_session(*args: object, **kwargs: object) -> None:
        raise AssertionError("Discovery must not reserve a writer session")

    monkeypatch.setattr(runtime_case.database, "read_session", counted_read_session)
    monkeypatch.setattr(runtime_case.database, "session", forbidden_session)
    marker = set_request_connector_scope("personal" if exposure == "scoped" else "")
    try:
        async with Client(public) as client:
            reader.queries.clear()
            sessions.clear()
            await client.list_tools()
            assert len(reader.queries) == 1
            assert len(sessions) == 1
            reader.queries.clear()
            sessions.clear()
            if exposure in ("direct", "scoped"):
                tools = await client.list_tools()
                assert len(tools) == tool_count
            else:
                result = await client.call_tool_mcp("search_tools", {"query": "read", "limit": 50})
                assert not result.is_error
                assert len(result.structured_content["matches"]) == tool_count
    finally:
        reset_request_connector_scope(marker)
    assert len(reader.queries) == 1
    assert len(sessions) == 1
    assert execution.transport.calls == []


@pytest.mark.asyncio
async def test_nested_discovery_singleflights_and_evaluates_current_connector_grants(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as initial:
        owner = initial.owner
    reader = PausedReader(owner.reader)
    owner.reader = reader
    async with provider.discovery_operation() as operation:
        first = asyncio.create_task(provider.list_tools())
        await reader.started.wait()
        second = asyncio.create_task(provider.eligible_search_candidates())
        reader.resume.set()
        assert len(await first) == len(await second) == 1
        assert await operation.contains(execution.command)
        owner.permissions.replace_group_permissions({}, {})
        assert not await operation.contains(execution.command)
        assert await provider.list_tools() == []
    assert len(reader.queries) == 1


@pytest.mark.asyncio
async def test_cancelled_discovery_resets_context_and_next_operation_reloads(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as initial:
        owner = initial.owner
    reader = PausedReader(owner.reader)
    owner.reader = reader
    retained = []

    async def discover() -> None:
        async with provider.discovery_operation() as operation:
            retained.append(operation)
            await asyncio.gather(provider.list_tools(), provider.eligible_search_candidates())

    task = asyncio.create_task(discover())
    await reader.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reader.cancelled.is_set()
    assert not retained[0].active
    assert await retained[0].records() == ()
    reader.resume.set()
    assert len(await provider.list_tools()) == 1
    assert len(reader.queries) == 2


@pytest.mark.asyncio
async def test_operation_application_and_connector_scopes_are_isolated(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as operation:
        owner = operation.owner
    reader = CountingReader(owner.reader)
    owner.reader = reader
    second = PersonalDiscoveryOperations(owner.runtime, owner.callers, reader, owner.permissions, owner.clock, owner.permission_policy)
    async with owner.operation("") as root:
        assert len(await root.records()) == 1
        async with second.operation("") as other_application:
            assert other_application is not root
            assert len(await other_application.records()) == 1
        async with owner.operation("other") as other_scope:
            assert await other_scope.records() == ()
        async with owner.operation("") as nested:
            assert nested is root
    assert len(reader.queries) == 2


@pytest.mark.asyncio
async def test_writer_can_disable_owner_while_discovery_snapshot_is_paused(runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    started = asyncio.Event()
    resume = asyncio.Event()
    read_session = runtime_case.database.read_session

    @asynccontextmanager
    async def paused_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield PausedReadSession(session, started, resume)

    monkeypatch.setattr(runtime_case.database, "read_session", paused_read_session)
    listing = asyncio.create_task(provider.list_tools())
    await started.wait()
    try:
        await asyncio.wait_for(runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=runtime_case.query.key, enabled=False)), timeout=2)
    finally:
        resume.set()
    assert len(await listing) == 1
    assert await provider.list_tools() == []


@pytest.mark.asyncio
async def test_deferred_search_reports_sanitized_snapshot_outage_and_retries(
    runtime_case: RuntimeCase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    public = FastMCP("personal-outage", middleware=[PersonalDiscoveryMiddleware(provider), AuthMiddleware(auth=personal_tool_permission_check(lambda context: True)), PersonalToolReservationMiddleware(provider)])
    signals = invocation_signals(InMemoryMcpMetricsRecorder())
    await register_public_connector_tools(public, connector_code_execution_timeout_seconds=30.0, signals=signals, execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()), connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(), connector_publishing_store=runtime_case.bundle.publishing, connector_tool_mappings=[], **native_tool_options(enabled_native_tool_states()), provider_exposure=provider_exposure("deferred", runtime_case.query.key.connector_id))
    cast(ToolExposureRuntime, public.tool_exposure_runtime).add_gateway_provider(provider)

    read_session = runtime_case.database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise PersistenceOperationError("private database failure sentinel")

    async with Client(public) as client:
        arguments = {"query": "read", "limit": 50}
        with monkeypatch.context() as patch:
            patch.setattr(runtime_case.database, "read_session", failing_read_session)
            failure = await client.call_tool_mcp("search_tools", arguments)
            assert failure.is_error
            assert "Personal tools are temporarily unavailable" in failure.content[0].text
            assert "private database failure sentinel" not in str(failure.model_dump())
        recovered = await client.call_tool_mcp("search_tools", arguments)
        assert not recovered.is_error
        assert len(recovered.structured_content["matches"]) == 1


@pytest.mark.asyncio
async def test_personal_discovery_denies_individual_tool_grants_without_connector_grant(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as operation:
        owner = operation.owner
    owner.permissions.replace_group_permissions({}, {})
    for group in runtime_case.query.group_ids:
        owner.permissions.grant_tool(group, "personal", "read")
    reader = CountingReader(owner.reader)
    owner.reader = reader
    assert await provider.list_tools() == []
    assert reader.queries == []
    for group in runtime_case.query.group_ids:
        owner.permissions.grant_connector(group, "personal")
    assert len(await provider.list_tools()) == 1


@pytest.mark.asyncio
async def test_connector_grant_cannot_substitute_for_current_tool_grant(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    async with provider.discovery_operation() as operation:
        assert await operation.contains(execution.command)
        permissions = operation.owner.permissions
        permissions.replace_group_permissions({"team": ("personal",)}, {})
        permissions.grant_tool("other", "personal", "read")
        permissions.grant_tool("team", "personal", "write")
        assert not await operation.contains(execution.command)
        assert await provider.list_tools() == []
        assert await provider.eligible_search_candidates() == []
        with pytest.raises(ToolError, match="not available"):
            await provider.execute_tool("Personal_read", {"value": "same"})
        assert execution.transport.calls == []


class PausedInvocationPolicy:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.resume = asyncio.Event()

    async def evaluate(self, invocation: ConnectorInvocation) -> None:
        self.started.set()
        await self.resume.wait()


@pytest.mark.asyncio
async def test_public_execution_rechecks_admission_after_discovery_authorization_is_revoked(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    settings = personal_settings(namespace="trusted")
    settings = settings.model_copy(update={"mcp": settings.mcp.model_copy(update={"permission_group_claim": "groups"})})
    callers = McpPersonalCallerProvider(settings, FastMCP())
    runtime = McpPersonalToolRuntime(callers, runtime_case.bundle.personal_tool_access, runtime_case.bundle.personal_runtime_credentials, execution.transport, lambda: runtime_case.query.now, "https://umbod.example", open_renewal=renewal_for(runtime_case))
    policy = PausedInvocationPolicy()
    provider = await provider_for(replace(execution, runtime=runtime, contexts=callers), policy, InvocationLog())
    public = FastMCP("paused-personal-execution", providers=[provider], middleware=[PersonalDiscoveryMiddleware(provider), AuthMiddleware(auth=personal_tool_permission_check(lambda context: True)), PersonalToolReservationMiddleware(provider)])
    identity = AuthenticatedUser(AccessToken(token="owner-upstream", client_id="client", scopes=[], claims={"sub": "owner", "groups": ["team"]}))
    marker = auth_context_var.set(identity)
    try:
        async with Client(public) as client:
            await client.list_tools()
            call = asyncio.create_task(client.call_tool_mcp("Personal_read", {"value": "same"}))
            await policy.started.wait()
            try:
                await runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=runtime_case.query.key, enabled=False))
            finally:
                policy.resume.set()
            assert (await call).is_error
    finally:
        auth_context_var.reset(marker)
    assert execution.transport.calls == []


@pytest.mark.asyncio
async def test_gateway_scope_cannot_find_or_invoke_an_excluded_personal_tool(runtime_case: RuntimeCase) -> None:
    execution = await execution_case(runtime_case)
    provider = await provider_for(execution, PermitAllConnectorInvocationPolicy(), InvocationLog())
    public = FastMCP("personal-restricted")
    signals = invocation_signals(InMemoryMcpMetricsRecorder())
    await register_public_connector_tools(
        public, connector_code_execution_timeout_seconds=30.0, signals=signals,
        execution_pipelines=SignalToolExecutionPipelineFactory(signals, PermitAllConnectorInvocationPolicy()),
        connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
        connector_publishing_store=runtime_case.bundle.publishing, connector_tool_mappings=[],
        **native_tool_options(enabled_native_tool_states()), provider_exposure=provider_exposure("deferred", runtime_case.query.key.connector_id),
    )
    registry = cast(ToolExposureRuntime, public.tool_exposure_runtime)
    registry.add_gateway_provider(provider)
    allowed = RestrictedConnectorTools(frozenset({ConnectorToolRef("personal", "read")}))
    denied = RestrictedConnectorTools(frozenset({ConnectorToolRef("other", "read")}))
    assert [candidate.tool_name for candidate in await registry.eligible_search_candidates(allowed)] == ["Personal_read"]
    assert await registry.eligible_search_candidates(denied) == []
    with pytest.raises(ToolError, match="not available"):
        await registry.execute_tool("Personal_read", {"value": "same"}, denied)
    assert execution.transport.calls == []


def test_explicit_connector_grants_exclude_tool_only_grants() -> None:
    from umbod.core.callers import GroupMembership

    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    permissions.grant_tool("team", "tool-only", "read")
    permissions.grant_connector("team", "connector")
    membership = GroupMembership(group_ids=("team",))
    assert permissions.allowed_connector_ids(membership) == {"tool-only", "connector"}
    assert permissions.explicitly_granted_connector_ids(membership) == {"connector"}
    permissions.replace_group_permissions({}, {})
    assert permissions.explicitly_granted_connector_ids(membership) == set()
