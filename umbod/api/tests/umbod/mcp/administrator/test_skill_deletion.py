from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.types import CallToolResult, ElicitRequest, InputRequiredResult

from tests.support.skill_snapshot_persistence import configure_skill_source, preview_skill_snapshot, skill_source_definition
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_skill_sources import SOURCES, telemetry as telemetry, verified_identity as verified_identity
from tests.umbod.mcp.administrator.application_support import application, application_settings, transport
from tests.umbod.mcp.administrator.review_support import APPROVE, unexpected_prompt
from tests.umbod.mcp.administrator.skill_source_support import COMMIT


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("verified_identity")]


@asynccontextmanager
async def _source_application(
    telemetry: McpTelemetryDependencies,
) -> AsyncIterator[tuple[StreamableHttpTransport, ConfiguredSkillSource, DatabaseSkillSnapshotStore]]:
    settings = application_settings()
    settings.oidc.issuer_url = "https://issuer.example.test"
    sources: list[tuple[ConfiguredSkillSource, DatabaseSkillSnapshotStore]] = []

    async def provision(database: Database) -> None:
        initial = await configure_skill_source(database)
        source = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(initial.id, 1, skill_source_definition("release"))
        assert isinstance(source, ConfiguredSkillSource)
        sources.append((source, DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)))

    async with application(settings, telemetry, provision=provision) as app:
        source, store = sources[0]
        yield transport(app, settings.mcp.test_bearer_token), source, store


def _delete(source: ConfiguredSkillSource) -> dict[str, object]:
    return {"operation": "delete_skill_source", "source_id": str(source.id), "expected_configuration_version": 2}


async def _present(client: Client[Any], source: ConfiguredSkillSource) -> bool:
    response = await client.call_tool("admin_discover", {"request": SOURCES})
    return any(item["id"] == str(source.id) for item in response.structured_content["result"]["result"]["items"])


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "denied"])
async def test_skill_source_deletion_requires_human_approval(telemetry: McpTelemetryDependencies, approved: bool) -> None:
    prompts: list[str] = []

    async def elicit(message: str, *args: object) -> dict[str, bool]:
        prompts.append(message)
        return {"value": approved}

    async with (
        _source_application(telemetry) as (connection, source, _),
        Client(connection, elicitation_handler=elicit) as client,
    ):
        response = await client.call_tool("admin_apply", {"request": _delete(source)}, raise_on_error=False)
        assert len(prompts) == 1 and "Team skills" in prompts[0]
        assert await _present(client, source) is not approved
        if approved:
            assert response.structured_content == {"result": {
                "operation": "delete_skill_source", "result": {"source_id": str(source.id), "deleted": True},
            }}
        else:
            assert response.is_error


async def test_unverified_caller_cannot_inspect_or_consume_pending_approval(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with (
        _source_application(telemetry) as (connection, source, _),
        Client(connection, elicitation_handler=unexpected_prompt) as client,
    ):
        request = {"request": _delete(source)}
        pending = await client.session.call_tool("admin_apply", request, allow_input_required=True)
        assert isinstance(pending, InputRequiredResult) and pending.input_requests
        key = "admin_delete_skill_source_approval"
        prompt = pending.input_requests[key]
        assert isinstance(prompt, ElicitRequest)
        identifier = prompt.params.message.split("Review ID: ")[1].rstrip(".")

        async def approve() -> CallToolResult:
            result = await client.session.call_tool(
                "admin_apply", request, request_state=pending.request_state, input_responses={key: APPROVE},
            )
            assert isinstance(result, CallToolResult)
            return result

        with monkeypatch.context() as patch:
            patch.setattr("umbod.mcp.administrator.skill_sources.current_administrator_is_verified", lambda: False)
            inspect = await client.call_tool("admin_inspect", {"request": {
                "operation": "read_interaction", "interaction_id": identifier,
            }}, raise_on_error=False)
            for refused in (inspect, await approve()):
                assert refused.is_error and "Team skills" not in repr(refused)
                assert refused.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "verified_administrator_required"
        assert not (await approve()).is_error
        assert not await _present(client, source)


async def test_replacing_pending_preview_during_confirmation_invalidates_approval(telemetry: McpTelemetryDependencies) -> None:
    async with _source_application(telemetry) as (connection, source, store):
        original = await preview_skill_snapshot(store, source, COMMIT)
        replacements: list[str] = []

        async def elicit(message: str, *args: object) -> dict[str, bool]:
            replacement = await preview_skill_snapshot(store, source, "b" * 40)
            replacements.append(replacement.candidate_id)
            return {"value": True}

        async with Client(connection, elicitation_handler=elicit) as client:
            response = await client.call_tool("admin_apply", {"request": _delete(source)}, raise_on_error=False)
            assert len(replacements) == 1 and replacements[0] != original.candidate_id
            assert response.is_error
            assert response.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "skill_source_changed"
            assert await _present(client, source)


@pytest.mark.parametrize("override", [{"expected_configuration_version": 1}, {"approved": True}], ids=["stale", "forged"])
async def test_invalid_deletion_is_rejected_before_confirmation(
    telemetry: McpTelemetryDependencies, override: dict[str, object],
) -> None:
    async def unexpected(*args: object) -> dict[str, bool]:
        pytest.fail("No approval request expected")

    async with (
        _source_application(telemetry) as (connection, source, _),
        Client(connection, elicitation_handler=unexpected) as client,
    ):
        request = {**_delete(source), **override}
        response = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        assert response.is_error
        assert await _present(client, source)
