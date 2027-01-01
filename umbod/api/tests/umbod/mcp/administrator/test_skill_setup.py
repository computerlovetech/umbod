from datetime import datetime
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider

from tests.support.skill_snapshot_persistence import skill_source_definition
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.administrator.skills.ownership import setup_owner
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity, UnavailableSubject
from umbod.core.persistence import Database
from umbod.core.skills.setup import Saved, SetupFailure, SkillSourceSetup
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.administrator import principal
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_grants import verified_identity as verified_identity
from tests.umbod.mcp.administrator.application_support import (
    administrator_client,
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)
from tests.umbod.mcp.administrator.skill_source_support import skill_source_client, reader as reader


READ = {"operation": "read_skill_source_setup"}


def test_setup_recognizes_verified_google_subject_without_explicit_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GoogleProvider(
        client_id="client", client_secret="secret", base_url="https://umbod.test",
        jwt_signing_key="setup-test-signing-key",
    )
    token = AccessToken(token="accepted", client_id="client", scopes=[], claims={"sub": "reviewer"})
    monkeypatch.setattr(principal, "get_server", Mock(return_value=Mock(auth=provider)))
    monkeypatch.setattr(principal, "get_access_token", Mock(return_value=token))
    monkeypatch.setattr("umbod.mcp.auth.caller.get_access_token", Mock(return_value=token))
    expected = CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://accounts.google.com"), subject="reviewer"),
    )
    assert principal.current_skill_setup_owner() == setup_owner(expected)


def _prepare() -> dict[str, Any]:
    return {
        "operation": "prepare_skill_source_setup", "idempotency_key": str(uuid4()),
        "proposal": {"action": "create", "source": skill_source_definition("private-branch").model_dump(mode="json")},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("gateway", [False, True])
@pytest.mark.usefixtures("verified_identity")
async def test_prepare_and_recover_return_only_the_browser_handoff(
    telemetry: McpTelemetryDependencies, reader: AsyncMock, gateway: bool,
) -> None:
    settings = application_settings()
    request = _prepare()

    async def provision(database: Database) -> None:
        if gateway:
            await seed_provider_exposure(database, {
                "internal:administrator": ProviderExposure(groups={"administrators": Exposure(mode="deferred")}),
            })

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        async def call(tool: str, payload: dict[str, Any]) -> dict[str, Any]:
            args = {"request": payload}
            if gateway:
                response = await client.call_tool("execute_tool", {"tool_name": tool, "arguments": args})
            else:
                response = await client.call_tool(tool, args)
            assert "private-branch" not in repr(response)
            return response.structured_content["result"]["result"]

        pending = await call("admin_apply", request)
        setup_id = str(UUID(pending["setup_id"]))
        assert pending == {
            "setup_id": setup_id, "status": "waiting_for_user", "expires_at": pending["expires_at"],
            "review_url": f"{settings.endpoints.site_base_url.rstrip('/')}/setup/skills/{setup_id}",
        }
        assert datetime.fromisoformat(pending["expires_at"]).tzinfo is not None
        assert await call("admin_inspect", {**READ, "idempotency_key": request["idempotency_key"]}) == pending
        assert await call("admin_inspect", {**READ, "setup_id": setup_id}) == pending
        assert await call("admin_apply", request) == pending
        records = telemetry.invocation_log_sink.invocation_records()
        calls = [record for record in records if record.attributes["mcp.tool.name"] in {"admin_apply", "admin_inspect"}]
        assert len(calls) == 4
        for private in ("enduser.id", "mcp.client.id", "mcp.session.id_hash", "private-branch", setup_id, request["idempotency_key"]):
            assert private not in repr(calls)
        assert await call("admin_discover", {"operation": "list_skill_sources"}) == {"items": [], "total": 0}
    reader.verify_access.assert_not_awaited()
    reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_update_requires_saved_version_and_does_not_replace_configuration(telemetry: McpTelemetryDependencies) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        request = _prepare()
        proposal = request["proposal"]
        proposal.update(action="update", source_id=source_id)
        invalid = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        assert invalid.is_error
        proposal["expected_configuration_version"] = 2
        pending = await client.call_tool("admin_apply", {"request": request})
        assert pending.structured_content["result"]["result"]["status"] == "waiting_for_user"
        saved = await client.call_tool("admin_inspect", {"request": {"operation": "read_skill_source", "source_id": source_id}})
        assert saved.structured_content["result"]["result"]["source"]["config"]["ref"] == "release"


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_setup_rejects_secrets_approval_and_ambiguous_recovery(telemetry: McpTelemetryDependencies) -> None:
    prepare = _prepare()
    prepare["proposal"]["source"]["config"]["access"]["private_key"] = "private-probe"
    async with administrator_client(telemetry) as client:
        for tool, request in (
            ("admin_apply", prepare), ("admin_apply", {**_prepare(), "approve": True}),
            ("admin_inspect", READ), ("admin_inspect", {**READ, "setup_id": str(uuid4()), "idempotency_key": str(uuid4())}),
        ):
            result = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            assert result.is_error and result.structured_content is None
            assert "private-probe" not in repr(result)
            guidance = result.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["error"]["code"] == "invalid_arguments"
            assert guidance["operation_state"] == "not_started"
            assert guidance["recovery"]["retry"] == "after_correction"


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_recovery_is_shared_between_verified_administrators_but_rejects_agents(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _prepare()
    async with administrator_client(telemetry) as client:
        pending = await client.call_tool("admin_apply", {"request": request})
        setup_id = pending.structured_content["result"]["result"]["setup_id"]
        other = CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://other.example.test"), subject="caller"),
        )
        agent = CallerContext(authentication=AuthenticationProvenance.MANAGED_CREDENTIAL, subject=UnavailableSubject(kind="unavailable"))
        for field in ({"setup_id": setup_id}, {"idempotency_key": request["idempotency_key"]}):
            monkeypatch.setattr("umbod.mcp.administrator.principal.get_caller_context", Mock(return_value=other))
            result = await client.call_tool("admin_inspect", {"request": {**READ, **field}})
            assert result.structured_content["result"]["result"] == pending.structured_content["result"]["result"]
            monkeypatch.setattr("umbod.mcp.administrator.principal.get_caller_context", Mock(return_value=agent))
            denied = await client.call_tool("admin_inspect", {"request": {**READ, **field}}, raise_on_error=False)
            assert denied.is_error and denied.structured_content is None
            assert denied.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "verified_administrator_required"
            assert setup_id not in repr(denied)
        denied = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        assert denied.is_error and denied.structured_content is None
        assert denied.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "verified_administrator_required"


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_uncertain_prepare_recovers_saved_receipt_without_resubmitting(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _prepare()
    saved = Saved(setup_id=uuid4(), status="saved", source_id=uuid4(), configuration_version=3)
    prepare = AsyncMock(return_value=SetupFailure.UNCONFIRMED)
    monkeypatch.setattr(SkillSourceSetup, "prepare", prepare)
    key = UUID(request["idempotency_key"])
    recovery = AsyncMock(return_value=SetupFailure.UNAVAILABLE)
    monkeypatch.setattr(SkillSourceSetup, "recover", recovery)
    async with administrator_client(telemetry) as client:
        failed = await client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
        assert failed.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "inspect_before_retry"
        assert "read_skill_source_setup" in repr(failed.content) and "idempotency_key" in repr(failed.content)
        recover = {"request": {**READ, "idempotency_key": request["idempotency_key"]}}
        unavailable = await client.call_tool("admin_inspect", recover, raise_on_error=False)
        assert unavailable.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "after_backoff"
        recovery.assert_awaited_once_with(key)

        recovery.reset_mock()
        recovery.return_value = saved
        recovered = await client.call_tool("admin_inspect", recover)
        recovery.assert_awaited_once_with(key)
        assert recovered.structured_content["result"]["result"] == saved.model_dump(mode="json")
        prepare.assert_awaited_once_with(ANY, key, ANY)
