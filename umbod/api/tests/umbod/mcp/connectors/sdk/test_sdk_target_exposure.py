import pytest
from fastmcp.exceptions import ToolError

from tests.support import sdk_provider as harness
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import create_agent_credential_service
from umbod.core.group_grants.models import AgentGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings.target_exposure import replace_target_exposure_in_session
from umbod.core.tool_exposure import Exposure, ExposureMode, ProviderExposure


async def _route(session: harness.Session, mode: ExposureMode, *, enabled: bool) -> None:
    credentials = create_agent_credential_service(session.database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY)
    agent, = await credentials.list_agents(AdministratorPrincipal(memberships=("administrators",)))
    async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
        await replace_target_exposure_in_session(
            write, AgentGrantTarget(kind="agent", agent_id=agent.agent_id),
            enabled=enabled, overrides={f"connector:{session.permission_id}": mode},
            registry=DEFAULT_TARGET_REGISTRY,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("initial", "replacement"), [
    ("direct", "deferred"), ("deferred", "code_mode"), ("code_mode", "direct"),
])
async def test_route_change_during_preparation_prevents_sdk_invocation(
    monkeypatch: pytest.MonkeyPatch, initial: ExposureMode, replacement: ExposureMode,
) -> None:
    async with harness.session(monkeypatch, "exact", "agent") as session:
        await _route(session, initial, enabled=True)

        async def change_route() -> None:
            await _route(session, replacement, enabled=True)

        session.guest.before_prepare = change_route
        code = f"{session.code_name('hallo_world')}()"
        if initial == "code_mode":
            denied = await session.execute_code(code)
            assert [call["outcome"] for call in denied["nested_calls"]] == ["failure"]
        else:
            with pytest.raises(ToolError, match="SDK tool is not available"):
                await session.client.call_tool(*harness.tool_call(session, initial, "hallo_world", {}))
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations

        session.guest.before_prepare = None
        if replacement == "code_mode":
            assert (await session.execute_code(code))["outcome"] == "success"
        else:
            await session.client.call_tool(*harness.tool_call(session, replacement, "hallo_world", {}))
        assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
async def test_gateway_does_not_relabel_a_deferred_call_after_group_policy_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact", "agent", exposure="deferred") as session:
        provider = session.server.managed_sdk_provider
        owns_tool = provider.owns_tool
        policies = {f"connector:{session.permission_id}": ProviderExposure(
            mode="deferred", groups={harness.GROUP: Exposure(mode="code_mode")},
        )}

        async def reload_during_dispatch(name: str) -> bool:
            await seed_provider_exposure(session.database, policies)
            session.server.tool_exposure_runtime.replace_exposure(policies)
            return await owns_tool(name)

        monkeypatch.setattr(provider, "owns_tool", reload_during_dispatch)
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(*harness.tool_call(session, "deferred", "hallo_world", {}))
        assert not session.guest.prepared_sources
        result = await session.execute_code(f"{session.code_name('hallo_world')}()")
        assert result["outcome"] == "success"
        assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
async def test_each_nested_sdk_call_rechecks_the_current_target_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", "agent") as session:
        await _route(session, "code_mode", enabled=True)

        async def disable_gate() -> None:
            await _route(session, "code_mode", enabled=False)

        session.guest.after_invoke = disable_gate
        call = f"{session.code_name('hallo_world')}()"
        result = await session.execute_code(f"{call}\n{call}")
        assert [item["outcome"] for item in result["nested_calls"]] == ["success", "failure"]
        assert session.guest.invocations == ["hallo_world"]
