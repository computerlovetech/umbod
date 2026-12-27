from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator

from tests.umbod.core.connectors.downstream_mcp.personal_oauth_setup.test_administration import (
    CONFIDENTIAL, TimeoutProvider, administration, creator,
)
from tests.umbod.core.connectors.downstream_mcp.test_personal_catalogue_management import command
from tests.support.downstream_mcp_aggregates import delete_aggregate
from umbod.config import AppConfig
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthSettings
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint
from umbod.core.connectors.downstream_mcp.setup import DownstreamSetupService, PendingPersonalCreation
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedRegistration, SetupActor
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.connectors.setup import utc_now
from umbod.core.persistence import PersistenceRuntime
from umbod.review_descriptors import PERSONAL_OAUTH
from umbod.mcp.telemetry import McpTelemetryDependencies

from .administrator.conftest import shared_persistence as shared_persistence
from .administrator.test_connector_setup_check import CONNECTOR, INSPECT, administrator
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)

pytestmark = pytest.mark.asyncio

_SITE = "https://workspace.example"
_ACTOR = SetupActor(workspace_origin=_SITE, issuer="https://issuer.example", subject="deciding-administrator")
_AUTH = {"auth_type": "oauth", "authorization_mode": "personal"}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    config = application_settings()
    config.endpoints.site_base_url = _SITE
    config.endpoints.api_base_url = "https://umbod.example"
    config.personal_connections.enabled = True
    config.personal_connections.identity_namespace = "test:trusted"
    config.personal_connections.oauth_enabled = True
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: PERSONAL_OAUTH.marker)
    return config


def _prepare(key: str, **configuration: Any) -> dict[str, Any]:
    return {"request": {"operation": "prepare_connector_setup", "proposal": {
        "operation": "create", "connector": {"connector_kind": "downstream_mcp"},
        "idempotency_key": key, "configuration": configuration,
    }}}


async def test_recovery_restores_only_the_recorded_handoff_without_rediscovery(
    settings: AppConfig, telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hint = AsyncMock(return_value=ManualHint(reason="unsupported"))
    monkeypatch.setattr("umbod.mcp.connector_setup_operations.discover_personal_hint", hint)
    key = str(uuid4())
    endpoint = "https://personal.example/mcp"
    prefill = {"requested_scopes": [], "client": {"kind": "dynamic_public"}}
    prepare = _prepare(key, authentication=_AUTH, endpoint_url=endpoint, personal_oauth=prefill)
    recover = {"request": {"operation": "recover_setup", "idempotency_key": key}}
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        tools = {tool.name: tool for tool in await client.list_tools()}
        validator = Draft202012Validator(tools["admin_apply"].input_schema)
        assert validator.is_valid(prepare)
        for invalid in (
            _prepare(key, personal_oauth=prefill),
            _prepare(key, authentication=_AUTH, personal_oauth={"client": {"kind": "dynamic_public", "client_id": "input-sentinel"}}),
        ):
            assert not validator.is_valid(invalid)
            rejected = await client.call_tool("admin_apply", invalid, raise_on_error=False)
            assert rejected.is_error and "input-sentinel" not in repr(rejected)
        result = await client.call_tool("admin_apply", prepare)
        Draft202012Validator(tools["admin_apply"].output_schema).validate(result.structured_content)
        handoff = result.structured_content["result"]["result"]
        assert handoff["personal_oauth"] == {
            "prefill": prefill, "metadata": {"kind": "manual_required", "reason": "unsupported"}, "impact": "new_connector",
        }
        restored = await client.call_tool("admin_inspect", recover)
        Draft202012Validator(tools["admin_inspect"].output_schema).validate(restored.structured_content)
        assert restored.structured_content["result"]["result"] == handoff
        monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: None)
        pending = {key: handoff[key] for key in ("status", "setup_id", "mechanism", "expires_at")}
        for tool, request in (("admin_inspect", recover), ("admin_apply", prepare)):
            replay = await client.call_tool(tool, request)
            assert replay.structured_content["result"]["result"] == {**pending, "delivery": "pending"}
        hint.assert_awaited_once()
        assert hint.await_args.args == (endpoint,)
        logs = repr(telemetry.invocation_log_sink.invocation_records())
        assert all(value not in logs for value in (key, endpoint, "input-sentinel", handoff["setup_id"]))


async def test_policy_edit_delivers_only_original_prefill_to_the_recorded_review(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: PERSONAL_OAUTH.marker)
    hint = AsyncMock()
    monkeypatch.setattr("umbod.mcp.connector_setup_operations.discover_personal_hint", hint)
    key = str(uuid4())
    async with administrator(telemetry) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        validator = Draft202012Validator(tools["admin_apply"].input_schema)
        setup = (await client.call_tool("admin_inspect", INSPECT)).structured_content["result"]["result"]["setup"]
        proposal = {
            "operation": "configure", "connector": CONNECTOR, "idempotency_key": key,
            "expected_revision": setup["revision"], "expected_policy_revision": setup["personal_oauth"]["policy"]["revision"],
            "configuration": {"personal_oauth": {}},
        }
        request = {"operation": "update_connector_configuration", "proposal": proposal}
        validator.validate({"request": request})
        for invalid in (
            {**request, "desired_state": {}},
            {**request, "proposal": {**proposal, "expected_policy_revision": 1}},
            {**request, "proposal": {**proposal, "configuration": {"personal_oauth": None}}},
            {**request, "proposal": {**proposal, "configuration": {"personal_oauth": {}, "authentication": _AUTH}}},
            {**request, "proposal": {**proposal, "configuration": {"personal_oauth": {"client_id": "input-sentinel"}}}},
        ):
            assert not validator.is_valid({"request": invalid})
            rejected = await client.call_tool("admin_apply", {"request": invalid}, raise_on_error=False)
            assert rejected.is_error and "input-sentinel" not in repr(rejected)
        result = await client.call_tool("admin_apply", {"request": request})
        Draft202012Validator(tools["admin_apply"].output_schema).validate(result.structured_content)
        handoff = result.structured_content["result"]["result"]
        assert handoff["personal_oauth"] == {
            "prefill": {}, "metadata": {"kind": "manual_required", "reason": "not_requested"},
            "impact": "replacement_unpublishes_and_requires_reauthorization",
        }
        assert handoff["mechanism"] == "browser_review"
        recover = {"request": {"operation": "recover_setup", "idempotency_key": key}}
        restored = await client.call_tool("admin_inspect", recover)
        Draft202012Validator(tools["admin_inspect"].output_schema).validate(restored.structured_content)
        assert restored.structured_content["result"]["result"] == handoff
        read = {"request": {"operation": "read_setup", "setup_id": handoff["setup_id"]}}
        pending = (await client.call_tool("admin_inspect", read)).structured_content["result"]["result"]
        assert pending == {**{k: handoff[k] for k in ("status", "setup_id", "mechanism", "expires_at")}, "delivery": "pending"}
        monkeypatch.setattr("umbod.hosting.review_host.browser_html", lambda descriptor: None)
        replay = await client.call_tool("admin_apply", {"request": request})
        assert replay.structured_content["result"]["result"] == pending
        hint.assert_not_awaited()
        observed = repr((result, restored, telemetry.invocation_log_sink.invocation_records()))
        assert all(value not in observed for value in (
            setup["revision"], proposal["expected_policy_revision"], "installation_id", "client_id", "private-value", "input-sentinel",
        ))


async def test_personal_registration_survives_failed_check_deletion_and_same_id_recreation(
    settings: AppConfig, telemetry: McpTelemetryDependencies, shared_persistence: PersistenceRuntime,
) -> None:
    key = str(uuid4())
    prepare = _prepare(key, authentication=_AUTH)
    database = shared_persistence.database
    async with (
        application(settings, telemetry, shared_persistence=shared_persistence) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        pending = (await client.call_tool("admin_apply", prepare)).structured_content["result"]["result"]
        setup_id = UUID(pending["setup_id"])
        review = await DownstreamSetupService(database, clock=utc_now).browser_review(setup_id, actor=_ACTOR)
        assert isinstance(review, PendingPersonalCreation)
        assert review.endpoint_url == review.display_name == "" and review.authentication.model_dump() == _AUTH
        cipher = ConnectorCiphers.from_settings(settings.connector_security).downstream_mcp
        stores = await create_downstream_mcp_stores(cipher, database, oauth_application_encryption_available=True)
        request = command().model_copy(update={
            "registration_source": ReviewedRegistration(setup_id=setup_id, actor=_ACTOR),
            "oauth_configuration": PersonalOAuthSettings(client=CONFIDENTIAL, requested_scopes=("read",)),
        })
        await administration(stores, TimeoutProvider()).create(creator(stores), request)
        read = {"request": {"operation": "read_setup", "setup_id": str(setup_id)}}
        response = await client.call_tool("admin_inspect", read)
        receipt = response.structured_content["result"]["result"]
        assert receipt["status"] == "registered" and receipt["connector_id"] == "personal"
        observed = receipt["personal_oauth"]
        assert observed["observation"] == "current" and observed["outcome"] == "failed"
        assert observed["setup"]["policy_revision"] == receipt["saved_policy_revision"]
        assert set(observed) == {"observation", "outcome", "next_action", "setup"}
        assert all(value not in repr(response) for value in ("installation_id", "client_id", "private-value", _ACTOR.subject))

        await delete_aggregate(database, "personal")
        recover = {"request": {"operation": "recover_setup", "idempotency_key": key}}
        deleted = await client.call_tool("admin_inspect", recover)
        assert deleted.structured_content["result"]["result"] == {
            **receipt, "personal_oauth": {"observation": "unavailable", "next_action": "inspect_again"},
        }
        await creator(stores).create_personal_oauth(command())
        replay = await client.call_tool("admin_apply", prepare)
        assert replay.structured_content["result"]["result"] == {
            **receipt, "personal_oauth": {"observation": "superseded", "next_action": "inspect_again"},
        }
