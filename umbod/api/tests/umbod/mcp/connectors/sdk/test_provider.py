from __future__ import annotations

from asyncio import timeout
from base64 import b64encode
from hashlib import sha256
from re import fullmatch
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal
from uuid import UUID, uuid4

import mcp.types as mt
import pytest
from tests.support.sdk_configuration import (
    allow_commit,
    begin_saved_check,
    put_binding,
    ready_snapshot,
    remove_saved_binding,
    rotate_binding,
    save_settings,
)
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError
from fastmcp.server.context import Context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from fastmcp.tools.base import Tool
from mcp.shared.exceptions import MCPError
from pydantic import JsonValue
from umbod_sdk.connectors.api.http import HttpRequest, HttpTransport, RawHttpResponse

from tests.support import sdk_provider as harness
from tests.support.connector_permissions import patch_group_permissions
from umbod.core.activation.domain import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.capabilities.descriptions import (
    ClearCapabilityDescriptionOverride,
    ConnectorCapabilityDescriptionKey,
    SetCapabilityDescriptionOverride,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.http_authorization import (
    NoTrustedAuthorization,
    TrustedAuthorization,
    TrustedBearerAuthorization,
)
from umbod.core.connectors.sdk.managed.catalog_store import KeepSettings
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.setup import (
    HttpTargetProposal,
    PrepareSetup,
    Ready,
    WaitingForUser,
    create_sdk_setup,
    http_approvals,
    utc_now,
)
from umbod.core.connectors.sdk.contracts import SdkFailureCode, SdkToolFailure
from umbod.core.connectors.sdk.source import make_source
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.managed.http_authentication import (
    SdkHttpAuthenticationKey,
    UnauthenticatedSdkHttp,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.http_authentication_store import (
    DatabaseSdkHttpAuthenticationStore,
    remove_http_in_session,
)
from umbod.core.connectors.sdk.managed.schema import ManagedTargetKey
from umbod.core.connectors.sdk.managed.http_revision_store import (
    HttpRevisionEvidence,
    HttpRevisionStrategy,
    HttpRevisionWrite,
)
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader,
    EffectiveSdkPin,
    PinnedSdkBundle,
)
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.revision_application import PreparedRevisionSwitch
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionApplicationStore
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.connectors.sdk.ports import SdkExecutionError, SdkOutputError
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.failure_evidence import InvocationExceptionEvidence
from umbod.core.invocation.policy import ConnectorInvocationDenied
from umbod.core.invocation.policy_store import read_ask_policy_keys
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
)
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, GroupConnectorPermissionRecord
from umbod.core.persistence import InsertCommand, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings import create_system_settings_service
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from tests.support.provider_group_mappings import reset_mappings
from umbod.core.system_settings.provider_group_mappings import create_provider_group_mappings_service
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.connectors.approval import require_supported_connector_approval_protocol
from umbod.mcp.tools.gateway.search import ConnectorToolSearchCandidate
from umbod.mcp.connectors.sdk import execution as sdk_execution, http_execution
from umbod.mcp.connectors.sdk.code_names import sdk_code_function
from umbod.mcp.responses.adapter import RESPONSE_METADATA_KEY
from umbod.mcp.signals.events import McpToolInvocationEvent, McpToolInvocationFailed, McpToolInvocationFailureCategory


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_modern_sdk_ask_seals_exact_call_and_dispatches_once(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=exposure) as session:
        operation = "read-item"
        await harness.set_policy(session, operation, "ask", 0)
        name, arguments = harness.tool_call(session, exposure, operation, {"item-value": "one"})
        pending = await session.client.session.call_tool(name, arguments, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        assert RESPONSE_METADATA_KEY not in (pending.meta or {})
        assert pending.request_state is not None and pending.request_state.startswith("v1.")
        assert session.public_name(operation) in pending.input_requests["connector_approval"].params.message
        assert not session.guest.invocations
        declined = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state,
            input_responses={"connector_approval": mt.ElicitResult(action="decline")},
        )
        assert isinstance(declined, mt.CallToolResult) and declined.is_error
        assert declined.structured_content is None
        assert declined.meta is not None
        guidance = declined.meta[RESPONSE_METADATA_KEY]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "sdk_invocation_denied"
        assert guidance["recovery"]["retry"] == "never"
        assert not session.guest.invocations

        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        _, changed = harness.tool_call(session, exposure, operation, {"item-value": "two"})
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await session.client.session.call_tool(
                name, changed, request_state=pending.request_state, input_responses=approval,
            )
        assert not session.guest.invocations
        accepted = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(accepted, mt.CallToolResult) and not accepted.is_error
        assert accepted.structured_content == {"result": {"operation": operation, "arguments": {"item-value": "one"}}}
        replay = await session.client.session.call_tool(
            name, arguments, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(replay, mt.CallToolResult) and replay.is_error
        assert session.guest.invocations == [operation]


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_undeclared_keywords_in_an_open_schema_never_reach_approval(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    monkeypatch.delitem(harness.ARGUMENT_SCHEMA, "additionalProperties")
    async with harness.session(monkeypatch, "all_tools", exposure=exposure) as session:
        await harness.set_policy(session, "read-item", "ask", 0)
        supplied = {"item-value": "one", "undeclared": "private"}
        name, arguments = harness.tool_call(session, exposure, "read-item", supplied)
        result = await session.client.session.call_tool(name, arguments, allow_input_required=True)
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert result.meta is not None
        assert result.meta[RESPONSE_METADATA_KEY]["guidance"]["error"]["code"] == "invalid_arguments"
        assert "private" not in result.model_dump_json()
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_invalid_sdk_arguments_are_rejected_before_approval(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=exposure) as session:
        operation = "read-item"
        await harness.set_policy(session, operation, "ask", 0)
        name, arguments = harness.tool_call(session, exposure, operation, {"item-value": {"private": "not a string"}})
        result = await session.client.session.call_tool(name, arguments, allow_input_required=True)
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert result.structured_content is None
        assert result.meta is not None
        guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
        assert guidance["operation_state"] == "not_started"
        assert guidance["error"]["code"] == "invalid_arguments"
        assert guidance["recovery"]["retry"] == "after_correction"
        assert "Correct the reported arguments" in str(result.content)
        assert "not a string" not in result.model_dump_json()
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ["disable", "unpublish", "configuration", "grant", "policy"])
async def test_modern_sdk_approval_does_not_authorize_a_withdrawn_invocation(
    monkeypatch: pytest.MonkeyPatch, withdrawal: str,
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        revision = await harness.set_policy(session, operation, "ask", 0)
        name = session.public_name(operation)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        await _withdraw_invocation(session, operation, revision, withdrawal)

        result = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state,
            input_responses={"connector_approval": mt.ElicitResult(action="accept", content={"value": True})},
        )
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.invocations


async def _seed_stale_wildcard(session: harness.Session) -> None:
    async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
        await write.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
            group_id=harness.GROUP, connector_id=session.permission_id,
        )))


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["member", "agent"])
async def test_stale_wildcard_cannot_expose_an_enabled_sibling_or_authorize_a_known_name(
    monkeypatch: pytest.MonkeyPatch, caller: Literal["member", "agent"],
) -> None:
    async with harness.session(monkeypatch, "exact", caller) as session:
        await _seed_stale_wildcard(session)
        await session.refresh_permissions()
        listed = {tool.name for tool in await session.client.list_tools()}
        assert session.public_name("hallo_world") in listed
        assert session.public_name("sibling") not in listed
        with pytest.raises(ToolError):
            await session.client.call_tool(session.public_name("sibling"), {})
        assert not session.guest.invocations


async def _revoke_exact_tool_grant(session: harness.Session, operation: str) -> None:
    await patch_group_permissions(session.database, session.group, ConnectorPermissionPatch(
        connectors=(),
        capabilities=(CapabilityPermissionUpdate(
            ConnectorCapabilityRef(session.permission_id, "tool", operation), "disabled",
        ),),
    ))


async def _withdraw_invocation(session: harness.Session, operation: str, revision: int, withdrawal: str) -> None:
    if withdrawal == "disable":
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(
            CapabilityRef("sdk", session.permission_id, "tool", operation), ActivationStatus.DISABLED,
        )
    elif withdrawal == "unpublish":
        publication = await create_connector_publishing_store(session.database)
        await publication.unpublish_connector(session.permission_id)
    elif withdrawal == "configuration":
        await begin_saved_check(session.database, session.connector_id)
    elif withdrawal == "grant":
        await _seed_stale_wildcard(session)
        await _revoke_exact_tool_grant(session, operation)
    else:
        await harness.set_policy(session, operation, "direct", revision)


@pytest.mark.asyncio
@pytest.mark.parametrize(("exposure", "response"), [
    ("deferred", "accept"), ("deferred", "decline"), ("deferred", "grant"),
    ("deferred", "policy"), ("codemode", "accept"), ("codemode", "grant"),
])
async def test_legacy_sdk_ask_honors_elicitation_and_readmits(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["deferred", "codemode"], response: str,
) -> None:
    observed_messages: list[str] = []
    operation = "hallo_world"

    async def decide(message: str, *args: object) -> dict[str, bool] | ElicitResult[dict[str, bool]]:
        observed_messages.append(message)
        assert not session.guest.invocations
        if response == "decline":
            return ElicitResult(action="decline")
        if response != "accept":
            await _withdraw_invocation(session, operation, revision, response)
        return {"value": True}

    async with timeout(10), harness.session(
        monkeypatch, "exact", exposure=exposure, mode="legacy", elicitation_handler=decide,
    ) as session:
        revision = await harness.set_policy(session, operation, "ask", 0)
        if exposure == "codemode":
            code_result = await session.execute_code(f"{session.code_name(operation)}()")
            outcome = code_result["nested_calls"][0]["outcome"]
            assert outcome == ("success" if response == "accept" else "failure")
        else:
            name, arguments = harness.tool_call(session, "deferred", operation, {})
            result = await session.client.call_tool(name, arguments, raise_on_error=False)
            assert result.is_error is (response != "accept")
        assert len(observed_messages) == 1
        assert session.public_name(operation) in observed_messages[0]
        assert session.guest.invocations == ([operation] if response == "accept" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ['{"item-value": "value"}', '{"item-value": 42}'])
async def test_modern_sdk_code_mode_ask_fails_closed(
    monkeypatch: pytest.MonkeyPatch, arguments: str,
) -> None:
    denials: list[str] = []

    def record_shared_denial(context: Context) -> Literal["legacy", "modern"]:
        try:
            return require_supported_connector_approval_protocol(context)
        except ConnectorInvocationDenied as error:
            denials.append(str(error))
            raise

    monkeypatch.setattr(sdk_execution, "require_supported_connector_approval_protocol", record_shared_denial)
    async with harness.session(monkeypatch, "all_tools", exposure="codemode") as session:
        operation = "read-item"
        await harness.set_policy(session, operation, "ask", 0)
        prepared_before_call = list(session.guest.prepared_sources)
        result = await session.execute_code(f"{session.code_name(operation)}(**{arguments})")
        assert result["outcome"] == "failure"
        assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        assert denials == ["Modern codemode approval is unsupported"]
        assert session.guest.prepared_sources == prepared_before_call
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_sdk_ask_cannot_be_approved_with_an_agent_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", "agent") as session:
        operation = "hallo_world"
        await harness.set_policy(session, operation, "ask", 0)
        result = await session.client.session.call_tool(
            session.public_name(operation), {}, allow_input_required=True,
        )
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.invocations


@pytest.fixture
def sdk_http_upstream(monkeypatch: pytest.MonkeyPatch) -> list[HttpRequest]:
    requests: list[HttpRequest] = []

    def create_transport(
        target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
    ) -> HttpTransport:
        class RecordingTransport:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "slack.com"
                authorization = await authorize()
                assert isinstance(authorization, TrustedBearerAuthorization)
                assert authorization.token.get_secret_value() == harness.HTTP_TOKEN
                requests.append(request)
                return RawHttpResponse(200, b"")

        return RecordingTransport()

    monkeypatch.setattr(http_execution, "create_bound_sdk_https_transport", create_transport)
    return requests


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ["authentication", "grant"])
async def test_sdk_http_post_rechecks_access_before_sending(
    monkeypatch: pytest.MonkeyPatch, sdk_http_upstream: list[HttpRequest], withdrawal: str,
) -> None:
    async with harness.session(monkeypatch, "exact", live_http=True) as session:
        name = session.public_name("hallo_world")
        result = await session.client.call_tool(name, {})
        assert result.structured_content == {"result": 200}
        assert sdk_http_upstream == [harness.HTTP_REQUEST]
        authentication = DatabaseSdkHttpAuthenticationStore(session.database, AuthenticatedTextCipher(harness.HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)

        create_transport = http_execution.create_bound_sdk_https_transport
        entered_authorization = False

        def revoke_before_authorizing(
            target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
        ) -> HttpTransport:
            async def revoke_then_authorize() -> TrustedAuthorization:
                nonlocal entered_authorization
                if withdrawal == "grant":
                    await _seed_stale_wildcard(session)
                    await _revoke_exact_tool_grant(session, "hallo_world")
                else:
                    key = SdkHttpAuthenticationKey(session.connector_id, pin.active_revision_id, target)
                    await remove_saved_binding(session.database, key, pin.configured[target].version)
                entered_authorization = True
                return await authorize()

            return create_transport(target, host, revoke_then_authorize)

        monkeypatch.setattr(http_execution, "create_bound_sdk_https_transport", revoke_before_authorizing)
        rejected = await session.client.call_tool(name, {}, raise_on_error=False)
        assert entered_authorization
        assert rejected.is_error
        assert sdk_http_upstream == [harness.HTTP_REQUEST]
        denied = await session.client.call_tool(name, {}, raise_on_error=False)
        assert denied.is_error
        assert sdk_http_upstream == [harness.HTTP_REQUEST]

        provider = session.server.managed_sdk_provider
        assert provider is not None
        await session.refresh_permissions()
        await provider.reconcile()
        assert name not in {tool.name for tool in await session.client.list_tools()}

        if withdrawal == "grant":
            await session.grant_capabilities(ConnectorCapabilityRef(session.permission_id, "tool", "hallo_world"))
        else:
            administration = await create_managed_sdk_administration(
                session.database, session.guest, authentication, supported_deployment=True,
            )
            state = await administration.runtime_state(session.connector_id)
            assert state.published and not state.ready and state.diagnostic == "missing_http_authentication"
            setup = create_sdk_setup(session.database, authentication, clock=utc_now)
            target = HttpTargetProposal("slack", harness.HTTP_AUTHENTICATION.origin, "bearer", "configure")
            review = await setup.prepare(PrepareSetup(session.connector_id, pin.active_revision_id, (target,), uuid4(), KeepSettings.UNCHANGED))
            assert isinstance(review, WaitingForUser) and review.published
            receipt = await setup.approve(
                review.setup_id, http_approvals({"slack": harness.HTTP_AUTHENTICATION}), {}, administration.check_settings, guard=allow_commit,
            )
            assert isinstance(receipt, Ready) and receipt.published
            restored = await authentication.read(session.connector_id)
            assert restored.configured["slack"].version != pin.configured["slack"].version
            assert restored.configured["audit"] == pin.configured["audit"]
        await provider.reconcile()
        assert name in {tool.name for tool in await session.client.list_tools()}
        monkeypatch.setattr(http_execution, "create_bound_sdk_https_transport", create_transport)
        assert (await session.client.call_tool(name, {})).structured_content == {"result": 200}
        assert sdk_http_upstream == [harness.HTTP_REQUEST, harness.HTTP_REQUEST]


@pytest.mark.asyncio
async def test_sdk_http_only_sends_anonymous_requests_for_explicitly_configured_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[HttpRequest] = []

    def create_transport(
        target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]],
    ) -> HttpTransport:
        class RecordingTransport:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "slack.com"
                assert isinstance(await authorize(), NoTrustedAuthorization)
                requests.append(request)
                return RawHttpResponse(200, b"")

        return RecordingTransport()

    monkeypatch.setattr(http_execution, "create_bound_sdk_https_transport", create_transport)
    async with harness.session(monkeypatch, "exact", live_http=True) as session:
        name = session.public_name("hallo_world")
        authentication = DatabaseSdkHttpAuthenticationStore(session.database, AuthenticatedTextCipher(harness.HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)
        key = SdkHttpAuthenticationKey(session.connector_id, pin.active_revision_id, "slack")
        await put_binding(session.database, authentication, key, UnauthenticatedSdkHttp(
            origin=harness.HTTP_AUTHENTICATION.origin, authentication_type="none",
        ))
        result = await session.client.call_tool(name, {})
        assert result.structured_content == {"result": 200}
        assert requests == [harness.HTTP_REQUEST]

        async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
            await remove_http_in_session(write, ManagedTargetKey.for_revision(session.connector_id, pin.active_revision_id, "slack"))
        assert (await session.client.call_tool(name, {}, raise_on_error=False)).is_error
        assert requests == [harness.HTTP_REQUEST]


@pytest.mark.asyncio
async def test_sdk_http_wrong_key_denies_invocation_without_egress(
    monkeypatch: pytest.MonkeyPatch, sdk_http_upstream: list[HttpRequest],
) -> None:
    async with harness.session(monkeypatch, "all_tools", live_http=True) as session:
        name = session.public_name("hallo_world")
        store = DatabaseSdkHttpAuthenticationStore(session.database, AuthenticatedTextCipher(harness.HTTP_SECRET), bearer_encryption_available=True)
        snapshot = await store.read(session.connector_id)
        key = SdkHttpAuthenticationKey(session.connector_id, snapshot.active_revision_id, "slack")
        wrong_store = DatabaseSdkHttpAuthenticationStore(session.database, AuthenticatedTextCipher("wrong-key"), bearer_encryption_available=True)
        await put_binding(session.database, wrong_store, key, harness.HTTP_AUTHENTICATION)

        rejected = await session.client.call_tool(name, {}, raise_on_error=False)

        assert rejected.is_error
        assert not session.guest.invocations
        assert not sdk_http_upstream
        assert harness.HTTP_TOKEN not in str(rejected.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["slack", "audit"])
async def test_sdk_http_ask_cannot_be_replayed_after_authentication_replacement(
    monkeypatch: pytest.MonkeyPatch, sdk_http_upstream: list[HttpRequest], target: str,
) -> None:
    async with harness.session(monkeypatch, "exact", live_http=True) as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        await harness.set_policy(session, operation, "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        assert not sdk_http_upstream
        authentication = DatabaseSdkHttpAuthenticationStore(session.database, AuthenticatedTextCipher(harness.HTTP_SECRET), bearer_encryption_available=True)
        pin = await authentication.read(session.connector_id)
        key = SdkHttpAuthenticationKey(session.connector_id, pin.active_revision_id, target)
        if target == "slack":
            await put_binding(session.database, authentication, key, harness.HTTP_AUTHENTICATION)
        else:
            before = await ready_snapshot(session.database, session.connector_id)
            await rotate_binding(session.database, authentication, key, harness.HTTP_AUTHENTICATION)
            after = await ready_snapshot(session.database, session.connector_id)
            assert before.values == after.values and before.generation != after.generation
            assert (await authentication.read(session.connector_id)).configured["slack"] == pin.configured["slack"]
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}

        rejected = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected, mt.CallToolResult) and rejected.is_error
        assert not sdk_http_upstream

        current = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(current, mt.InputRequiredResult)
        accepted = await session.client.session.call_tool(
            name, {}, request_state=current.request_state, input_responses=approval,
        )
        assert isinstance(accepted, mt.CallToolResult) and not accepted.is_error
        assert sdk_http_upstream == [harness.HTTP_REQUEST]


class _InvocationEvents:
    def __init__(self) -> None:
        self.events: list[McpToolInvocationEvent] = []

    def record_invocation_completed(self, event: McpToolInvocationEvent) -> None:
        self.events.append(event)


@pytest.fixture
def invocation_events(monkeypatch: pytest.MonkeyPatch) -> _InvocationEvents:
    events = _InvocationEvents()
    monkeypatch.setattr(
        "umbod.mcp.telemetry.composition.create_default_mcp_tool_invocation_log_sink", lambda: events,
    )
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_discovered_business_output_matches_all_json_results(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=exposure, inventory="results") as session:
        tools = {
            tool.meta["operation_name"]: tool for tool in await session.client.list_tools()
            if tool.meta and tool.meta.get("connector_id") == session.permission_id
        }
        matches: dict[str, Any] = {}
        if exposure != "direct":
            search = await session.client.call_tool("search_tools", {
                "query": "greeting", "connector_ids": [session.permission_id], "limit": 20,
            })
            assert search.structured_content is not None
            matches = {match["operation_name"]: match for match in search.structured_content["matches"]}
        for kind, value in harness.OUTPUTS.items():
            for operation, schema in (("hallo_world", {}), (f"result_{kind}", {"type": kind})):
                session.guest.results[operation] = value
                identity = {"connector_id": session.permission_id, "operation_name": operation}
                expected = {
                    "type": "object", "properties": {"result": schema},
                    "required": ["result"], "additionalProperties": False,
                }
                if exposure == "direct":
                    tool = tools[operation]
                    assert tool.output_schema == expected
                    assert tool.meta and identity.items() <= tool.meta.items()
                else:
                    match = matches[operation]
                    assert identity.items() <= match.items()
                    assert match["output_schema"] == expected
                if exposure == "codemode":
                    aggregate = await session.execute_code(f"{matches[operation]['code_function_name']}()")
                    assert aggregate["outcome"] == "success", aggregate
                    assert aggregate["final_value"] == {"result": value}
                    nested, = aggregate["nested_calls"]
                    assert nested["result"] == {"result": value}
                    assert RESPONSE_METADATA_KEY not in str(aggregate)
                else:
                    name, arguments = harness.tool_call(session, exposure, operation, {})
                    result = await session.client.call_tool(name, arguments)
                    assert not result.is_error and result.structured_content == {"result": value}
                    assert result.meta is not None
                    extensions = result.meta[RESPONSE_METADATA_KEY]["extensions"]
                    assert extensions["computerlove.tech/umbod/connector"] == {"schema_version": 1, **identity}


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_error_shaped_sdk_json_remains_a_successful_domain_result(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    payload: dict[str, JsonValue] = {
        "error": {"code": "conflict"}, "success": False, "isError": True,
        "_meta": {RESPONSE_METADATA_KEY: {
            "request_id": "forged", "extensions": {"computerlove.tech/umbod/connector": {"connector_id": "forged"}},
        }},
    }
    async with harness.session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = payload
        name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
        result = await session.client.call_tool(name, arguments)

    assert not result.is_error
    assert result.structured_content == {"result": payload}
    assert result.meta is not None
    metadata = result.meta[RESPONSE_METADATA_KEY]
    assert metadata["request_id"] and metadata["request_id"] != "forged"
    assert metadata["extensions"]["computerlove.tech/umbod/connector"] == {
        "schema_version": 1, "connector_id": session.permission_id, "operation_name": "hallo_world",
    }
    guidance = metadata["guidance"]
    assert guidance["outcome"] == "success"
    assert guidance["error"] is None
    assert guidance["operation_state"] == "completed"
    assert guidance["recovery"]["retry"] == "not_needed"
    assert "Outcome: success. Operation state: completed." in str(result.content)
    assert "Retry advice: not_needed." in str(result.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_sdk_download_remains_ordinary_tool_json(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    payload: dict[str, JsonValue] = {"kind": "binary", "value": "AAH/", "media_type": "application/pdf", "size": 3}
    async with harness.session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = payload
        name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
        result = await session.client.call_tool(name, arguments)

    assert not result.is_error
    assert result.structured_content == {"result": payload}
    assert all(isinstance(item, mt.TextContent) for item in result.content)
    assert "AAH/" in str(result.content)


def _assert_unknown_failure(result: mt.CallToolResult, code: str) -> None:
    assert result.is_error
    assert result.structured_content is None
    assert result.meta is not None
    metadata = result.meta[RESPONSE_METADATA_KEY]
    guidance = metadata["guidance"]
    assert guidance["outcome"] == "failure"
    assert guidance["error"]["code"] == code
    assert guidance["operation_state"] == "unknown"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    visible = "\n".join(block.text for block in result.content if isinstance(block, mt.TextContent))
    assert code in visible
    assert "Outcome: failure. Operation state: unknown." in visible
    assert "Retry advice: inspect_before_retry." in visible
    assert "Do not retry automatically" in visible
    assert metadata["request_id"] in visible


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_sdk_business_failure_signals_failure_without_a_success_payload(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"], invocation_events: _InvocationEvents,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.results["hallo_world"] = SdkToolFailure(SdkFailureCode.PERMISSION_DENIED)
        name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
        result = await session.client.session.call_tool(name, arguments)
        assert isinstance(result, mt.CallToolResult)
        assert session.guest.invocations == ["hallo_world"]
        _assert_unknown_failure(result, "sdk_permission_denied")
        assert result.meta is not None
        assert result.meta[RESPONSE_METADATA_KEY]["extensions"]["computerlove.tech/umbod/connector"] == {
            "schema_version": 1, "connector_id": session.permission_id, "operation_name": "hallo_world",
        }

    (event,) = (
        event for event in invocation_events.events
        if event.started.tool.tool_name == session.public_name("hallo_world")
    )
    assert isinstance(event, McpToolInvocationFailed)
    assert event.failure_category == McpToolInvocationFailureCategory.TOOL_ERROR


@pytest.mark.asyncio
async def test_code_mode_keeps_sdk_business_failure_in_the_isolated_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure="codemode") as session:
        session.guest.results["read-item"] = SdkToolFailure(SdkFailureCode.CONFLICT)
        result = await session.execute_code(f"{session.code_name('read-item')}(**{{'item-value': 'private-input'}})")
        assert result["outcome"] == "failure"
        (nested,) = result["nested_calls"]
        assert nested["outcome"] == "failure"
        assert nested["arguments"] == {}
        assert "sdk_conflict" in nested["error"]
        assert "inspect_before_retry" in nested["error"]
        assert "Do not retry automatically" in nested["error"]
        assert "private-input" not in str(result)
        assert RESPONSE_METADATA_KEY not in str(result)
        assert "_meta" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "live_http"),
    [(SdkExecutionError, False), (RuntimeError, True), (ConnectorInvocationDenied, True)],
)
async def test_sdk_dispatch_failure_is_generic_to_callers_and_sanitized_in_diagnostics(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception], live_http: bool, invocation_events: _InvocationEvents,
) -> None:
    private_message = "private connector failure detail"

    async def fail() -> None:
        raise error_type(private_message)

    async with harness.session(monkeypatch, "exact", live_http=live_http) as session:
        session.guest.after_invoke = fail
        result = await session.client.session.call_tool(session.public_name("hallo_world"), {})
        assert isinstance(result, mt.CallToolResult)
        _assert_unknown_failure(result, "tool_operation_failed")
        assert private_message not in result.model_dump_json()

    (event,) = invocation_events.events
    assert isinstance(event, McpToolInvocationFailed)
    assert event.failure_category == McpToolInvocationFailureCategory.CONNECTOR_ERROR
    assert isinstance(event.evidence, InvocationExceptionEvidence)
    assert event.evidence.exception_type == error_type.__name__
    assert private_message not in event.evidence.stacktrace


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred"])
async def test_invalid_sdk_output_preserves_completion_without_disclosing_the_result(
    monkeypatch: pytest.MonkeyPatch, exposure: Literal["direct", "deferred"],
) -> None:
    async def invalid_output() -> None:
        raise SdkOutputError("private result")

    async with harness.session(monkeypatch, "exact", exposure=exposure) as session:
        session.guest.after_invoke = invalid_output
        name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
        result = await session.client.session.call_tool(name, arguments)

    assert isinstance(result, mt.CallToolResult) and result.is_error and result.meta is not None
    assert result.structured_content is None
    guidance = result.meta[RESPONSE_METADATA_KEY]["guidance"]
    assert guidance["error"]["code"] == "tool_response_contract_invalid"
    assert guidance["operation_state"] == "completed"
    assert guidance["recovery"]["retry"] == "inspect_before_retry"
    assert "operation already completed" in str(result.content)
    assert "private result" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_policy_change_during_preparation_prevents_sdk_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"

        async def require_approval() -> None:
            await harness.set_policy(session, operation, "ask", 0)

        session.guest.before_prepare = require_approval
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(session.public_name(operation), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


async def _switch_ready_pin(session: harness.Session) -> None:
    store = DatabaseRevisionApplicationStore(
        session.database, HttpRevisionStrategy(DatabaseSdkHttpAuthenticationStore(
            session.database, AuthenticatedTextCipher(harness.HTTP_SECRET), bearer_encryption_available=True,
        )),
    )
    current = await store.read_snapshot(session.connector_id)
    active = current.active_pin
    candidate = await SdkConnectorDrafts(DatabaseDraftStore(session.database)).save_revision(
        AdministratorDraftAuthor(DraftAuthor("issuer", "second-admin")), active.revision.draft_id,
        active.revision.revision_id, make_source("pinned source", {"message.txt": "new message"}),
    )
    assert isinstance(candidate, DraftReceipt)
    assert isinstance(current.evidence, HttpRevisionEvidence)
    await store.switch(PreparedRevisionSwitch(
        current, EffectiveSdkPin(candidate, active.profile_id),
        session.guest.snapshot(),
        HttpRevisionWrite(current.evidence.store, session.connector_id, current.evidence.previous, candidate.revision_id, (), {}),
    ))


@pytest.mark.asyncio
async def test_direct_call_uses_same_contract_current_source_before_discovery_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        await _switch_ready_pin(session)
        result = await session.client.call_tool(session.public_name("hallo_world"), {})
        assert result.structured_content == {"result": "Hallo, world!"}
        assert session.guest.prepared_sources == [make_source("pinned source", {"message.txt": "new message"})]


@pytest.mark.asyncio
async def test_changed_tool_contract_cannot_dispatch_before_discovery_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        session.guest.manifest["tools"][0]["description"] = "New tool contract"
        await _switch_ready_pin(session)
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert not session.guest.prepared_sources
        await session.server.managed_sdk_provider.reconcile()
        result = await session.client.call_tool(session.public_name("hallo_world"), {})
        assert result.structured_content == {"result": "Hallo, world!"}


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_at", ["prepare", "dispatch"])
async def test_active_pin_switch_fences_calls_that_have_not_dispatched(
    monkeypatch: pytest.MonkeyPatch, switch_at: Literal["prepare", "dispatch"],
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"

        async def change_pin() -> None:
            await _switch_ready_pin(session)

        if switch_at == "prepare":
            session.guest.before_prepare = change_pin
            with pytest.raises(ToolError, match="SDK tool is not available"):
                await session.client.call_tool(session.public_name(operation), {})
            assert not session.guest.invocations
        else:
            session.guest.after_invoke = change_pin
            result = await session.client.call_tool(session.public_name(operation), {})
            assert result.structured_content == {"result": "Hallo, world!"}
            assert session.guest.invocations == [operation]
        assert session.guest.prepared_sources == ["pinned source"]


@pytest.mark.asyncio
async def test_pin_changed_before_bundle_read_is_denied_without_preparing_the_guest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        read_bundle = DatabasePinnedSdkSourceReader.read_pinned_bundle

        async def read_after_pin_change(reader: DatabasePinnedSdkSourceReader, connector_id: UUID) -> PinnedSdkBundle:
            await _switch_ready_pin(session)
            return await read_bundle(reader, connector_id)

        monkeypatch.setattr(DatabasePinnedSdkSourceReader, "read_pinned_bundle", read_after_pin_change)
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["settings", "recheck"])
async def test_targetless_ask_is_bound_to_the_ready_generation_under_unchanged_policy(
    monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        await harness.set_policy(session, operation, "ask", 0)
        original = await ready_snapshot(session.database, session.connector_id)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)

        if change == "settings":
            await save_settings(session.database, session.connector_id, {"workspace": "reviewed"})
            current = await ready_snapshot(session.database, session.connector_id)
            assert current.values == {"workspace": "reviewed"}
        else:
            current = await begin_saved_check(session.database, session.connector_id)
            assert current.values == original.values
            readiness = DatabaseManagedSdkReadinessStore(session.database)
            assert await readiness.record_ready(session.connector_id, current.generation)
        assert current.generation != original.generation
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        rejected = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected, mt.CallToolResult) and rejected.is_error
        assert not session.guest.prepared_sources
        assert not session.guest.invocations

        fresh = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(fresh, mt.InputRequiredResult)
        accepted = await session.client.session.call_tool(
            name, {}, request_state=fresh.request_state, input_responses=approval,
        )
        assert isinstance(accepted, mt.CallToolResult) and not accepted.is_error
        assert session.guest.invocations == [operation]
        if change == "settings":
            assert accepted.structured_content == {"result": "reviewed"}


@pytest.mark.asyncio
async def test_ask_continuation_does_not_authorize_a_new_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        ask = await harness.set_policy(session, operation, "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        direct = await harness.set_policy(session, operation, "direct", ask)
        await _switch_ready_pin(session)

        rejected = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected, mt.CallToolResult) and rejected.is_error

        assert await harness.set_policy(session, operation, "ask", direct) > ask
        rejected_again = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(rejected_again, mt.CallToolResult) and rejected_again.is_error
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("grant", "caller", "authoring_enabled"),
    [("exact", "member", False), ("exact", "member", True), ("all_tools", "member", False), ("all_tools", "agent", False)],
)
async def test_direct_tools_use_individual_grants_independent_of_authoring(
    monkeypatch: pytest.MonkeyPatch,
    grant: Literal["exact", "all_tools"],
    caller: Literal["member", "agent"],
    authoring_enabled: bool,
) -> None:
    async with harness.session(monkeypatch, grant, caller) as session:
        await create_system_settings_service(session.database).set_sdk_connectors_enabled(
            "administrator", UpdateSdkConnectorSettings(sdk_connectors_enabled=authoring_enabled),
        )
        listed = {
            tool.name: tool.title
            for tool in await session.client.list_tools()
            if tool.name.startswith("sdk.")
        }
        expected = harness.OPERATIONS if grant == "all_tools" else ("hallo_world",)
        assert set(listed) == {session.public_name(operation) for operation in expected}
        assert listed[session.public_name("hallo_world")] == "Hallo world"
        assert not session.guest.prepared_sources
        result = await session.client.call_tool(session.public_name("hallo_world"), {})
        assert result.structured_content == {"result": "Hallo, world!"}
        assert result.content[0].text == "Hallo, world!"
        if grant == "exact":
            with pytest.raises(ToolError):
                await session.client.call_tool(session.public_name("sibling"), {})
            assert session.guest.invocations == ["hallo_world"]


async def _search_matches(session: harness.Session) -> set[str]:
    result = await session.client.call_tool("search_tools", {"query": "hallo_world", "connector_ids": [session.permission_id]})
    assert result.structured_content is not None
    return {item["tool_name"] for item in result.structured_content["matches"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_capability_description_override_only_changes_reconciled_granted_discovery(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    ungranted = False
    async with harness.session(
        monkeypatch, "exact", exposure=exposure, ungranted_message=lambda: ungranted,
    ) as session:
        key = ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=session.permission_id)
        store = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(session.database).create()
        provider = session.server.managed_sdk_provider

        async def discovery(query: str) -> tuple[list[dict[str, Any]], str]:
            tools = {tool.name: tool.description for tool in await session.client.list_tools()}
            result = await session.client.call_tool("search_tools", {
                "query": query, "connector_ids": [session.permission_id],
            })
            assert result.structured_content is not None
            return result.structured_content["matches"], tools["search_tools"]

        base_matches, base_manifest = await discovery("handbook")
        assert "Authored greeting handbook" in base_manifest
        assert [match["tool_name"] for match in base_matches] == [session.public_name("hallo_world")]

        await store.set(SetCapabilityDescriptionOverride(
            key=key, description="Curated paprika", expected_revision=0,
        ))
        assert await discovery("paprika") == ([], base_manifest)
        await provider.reconcile()
        override_matches, override_manifest = await discovery("paprika")
        assert "Curated paprika" in override_manifest
        assert "Authored greeting handbook" not in override_manifest
        assert len(override_matches) == 1
        assert {key: value for key, value in override_matches[0].items() if key != "relevance_score"} == {
            key: value for key, value in base_matches[0].items() if key != "relevance_score"
        }
        assert override_matches[0]["description"] == "Run hallo_world"

        ungranted = True
        hidden_matches, hidden_manifest = await discovery("paprika")
        assert hidden_matches == []
        assert "Curated paprika" not in hidden_manifest
        assert session.permission_id not in hidden_manifest

        ungranted = False
        await store.clear(ClearCapabilityDescriptionOverride(key=key, expected_revision=1))
        await provider.reconcile()
        assert await discovery("handbook") == (base_matches, base_manifest)
        assert await discovery("paprika") == ([], base_manifest)
        assert session.guest.prepared_sources == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("grant", "caller"), [("exact", "member"), ("all_tools", "member"), ("exact", "oidc")])
async def test_deferred_search_and_execution_use_the_same_sdk_grants(
    monkeypatch: pytest.MonkeyPatch, grant: Literal["exact", "all_tools"], caller: Literal["member", "oidc"],
) -> None:
    async with harness.session(monkeypatch, grant, caller, exposure="deferred") as session:
        listed = {tool.name: tool for tool in await session.client.list_tools()}
        assert not any(name.startswith("sdk.") for name in listed)
        assert "Greeting" in listed["search_tools"].description
        assert session.public_name("hallo_world") in await _search_matches(session)
        assert not session.guest.prepared_sources
        result = await session.client.call_tool("execute_tool", {
            "tool_name": session.public_name("hallo_world"), "arguments": {},
        })
        assert result.structured_content == {"result": "Hallo, world!"}
        if grant == "exact":
            assert session.public_name("sibling") not in await _search_matches(session)
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {
                    "tool_name": session.public_name("sibling"), "arguments": {},
                })
            assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("grant", "caller"), [("exact", "member"), ("all_tools", "member"), ("exact", "oidc"), ("exact", "agent")])
async def test_code_mode_search_and_execution_keep_canonical_identity(
    monkeypatch: pytest.MonkeyPatch, grant: Literal["exact", "all_tools"], caller: Literal["member", "oidc", "agent"],
) -> None:
    async with harness.session(monkeypatch, grant, caller, exposure="codemode") as session:
        operation = "hallo_world"
        public_name = session.public_name(operation)
        alias = session.code_name(operation)
        listed = {tool.name: tool for tool in await session.client.list_tools()}
        assert public_name not in listed and alias not in listed and "execute_tool" not in listed
        response = await session.client.call_tool("search_tools", {"query": operation, "connector_ids": [session.permission_id]})
        assert response.structured_content is not None
        match = next(item for item in response.structured_content["matches"] if item["tool_name"] == public_name)
        assert match["code_function_name"] == alias
        assert fullmatch(r"sdk\.greeting\.hallo_world\.[0-9a-f]{16}", public_name)
        assert fullmatch(r"umbod_sdk_greeting_hallo_world_[0-9a-f]{16}", alias)
        assert match["input_schema"] == harness.SCHEMA
        assert not session.guest.prepared_sources
        for name in (public_name, alias):
            with pytest.raises(ToolError):
                await session.client.call_tool(name, {})
        result = await session.execute_code(f"{alias}()")
        assert result["outcome"] == "success"
        assert result["final_value"] == {"result": "Hallo, world!"}
        assert [call["tool_name"] for call in result["nested_calls"]] == [public_name]
        if grant == "exact":
            result = await session.execute_code(f"{session.code_name('sibling')}()")
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
            assert session.guest.invocations == [operation]


@pytest.mark.asyncio
async def test_code_mode_aliases_preserve_exact_operation_and_json_argument_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure="codemode", second_provider=True) as session:
        response = await session.client.call_tool("search_tools", {"query": "read item", "connector_ids": [session.permission_id]})
        assert response.structured_content is not None
        matches = {match["operation_name"]: match for match in response.structured_content["matches"]}
        for operation in harness.PARAMETERIZED_OPERATIONS:
            match = matches[operation]
            alias = match["code_function_name"]
            assert alias == session.code_name(operation)
            assert match["input_schema"] == harness.ARGUMENT_SCHEMA
            result = await session.execute_code(f"{alias}(arguments=False, **{{'item-value': 'one'}})")
            assert result["outcome"] == "success"
            assert result["final_value"] == {
                "result": {"operation": operation, "arguments": {"item-value": "one", "arguments": False}},
            }
        assert session.guest.invocations == list(harness.PARAMETERIZED_OPERATIONS)

        other_id, = session.other_ids
        other_permission = sdk_permission_id(other_id)
        await session.grant_capabilities(ConnectorCapabilityRef(other_permission, "tool", "read-item"))
        await session.server.managed_sdk_provider.reconcile()
        response = await session.client.call_tool("search_tools", {"query": "read item", "connector_ids": [other_permission]})
        assert response.structured_content is not None
        other = next(match for match in response.structured_content["matches"] if match["operation_name"] == "read-item")
        assert other["code_function_name"] != matches["read-item"]["code_function_name"]
        result = await session.execute_code(f"{other['code_function_name']}(**{{'item-value': 'two'}})")
        assert result["outcome"] == "success"
        assert [call["tool_name"] for call in result["nested_calls"]] == [sdk_public_tool_name(other_id, "greeting", "read-item")]


@pytest.mark.asyncio
async def test_retired_routes_and_arguments_wrapper_do_not_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        retired = f"sdk.{session.connector_id.hex}.hallo_world"
        assert retired not in {tool.name for tool in await session.client.list_tools()}
        with pytest.raises(ToolError):
            await session.client.call_tool(retired, {})
        assert not session.guest.invocations
    async with harness.session(monkeypatch, "all_tools", exposure="codemode") as session:
        retired = f"umbod_sdk_{session.connector_id.hex}_{b'hallo_world'.hex()}"
        assert (await session.execute_code(f"{retired}()"))["outcome"] == "failure"
        wrapped = f"{session.code_name('read-item')}(arguments={{'item-value': 'wrong'}})"
        assert (await session.execute_code(wrapped))["outcome"] == "failure"
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_hidden_upload_collision_keeps_previous_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", inventory="mixed") as session:
        provider = session.server.managed_sdk_provider
        claims = await provider.configured_tool_name_claims()
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(CapabilityRef("sdk", session.permission_id, "tool", "upload"), ActivationStatus.ENABLED)

        def collide(connector_id: UUID, declared_connector_id: str, operation_name: str) -> str:
            return sdk_public_tool_name(connector_id, declared_connector_id, "hallo_world")

        monkeypatch.setattr("umbod.mcp.connectors.sdk.uploads.sdk_public_tool_name", collide)
        with pytest.raises(ValueError, match="SDK tool names are ambiguous"):
            await provider.reconcile()
        assert await provider.configured_tool_name_claims() == claims
        assert session.public_name("hallo_world") in {tool.name for tool in await session.client.list_tools()}


@pytest.mark.asyncio
async def test_hidden_alias_collision_cannot_replace_verified_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        provider = session.server.managed_sdk_provider

        def collide(connector_id: UUID, declared_connector_id: str, operation_name: str) -> str:
            return sdk_code_function(connector_id, declared_connector_id, "sibling")

        monkeypatch.setattr("umbod.mcp.connectors.sdk.provider.sdk_code_function", collide)
        with pytest.raises(ValueError, match="SDK code names are ambiguous"):
            await provider.reconcile()
        result = await session.execute_code(f"{session.code_name('hallo_world')}()")
        assert result["outcome"] == "success"
        assert session.guest.invocations == ["hallo_world"]


class _CompetingCodeCandidate:
    def __init__(self, name: str, schema: dict[str, Any] = harness.SCHEMA) -> None:
        self._name = name
        self._schema = schema
        self.called = False

    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return [ConnectorToolSearchCandidate(
            tool_name=self._name, description="Competing tool", connector_id="other",
            operation_name="competing", input_schema=self._schema,
        )]

    async def configured_tool_name_claims(self) -> tuple[str, ...]:
        return (self._name,)

    async def owns_tool(self, tool_name: str) -> bool:
        return tool_name == self._name

    async def execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        self.called = True
        return ToolResult(structured_content={"result": "wrong tool"})


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["sdk.123.retired", "sdk-upload.retired"])
async def test_reserved_names_cannot_fall_through_to_an_external_gateway(
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure="deferred") as session:
        competitor = _CompetingCodeCandidate(name)
        session.server.tool_exposure_runtime.add_gateway_provider(competitor)
        with pytest.raises(ToolError, match="Unknown tool"):
            await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        assert not competitor.called


@pytest.mark.asyncio
async def test_an_unrelated_tool_with_non_python_argument_names_does_not_block_code_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        competitor = _CompetingCodeCandidate("other_tool", harness.ARGUMENT_SCHEMA)
        session.server.tool_exposure_runtime.add_gateway_provider(competitor)
        result = await session.execute_code(f"{session.code_name('hallo_world')}()")
        assert result["outcome"] == "success"
        assert result["final_value"] == {"result": "Hallo, world!"}
        assert not competitor.called


class _HiddenCodeCandidate(_CompetingCodeCandidate):
    async def eligible_search_candidates(self) -> list[ConnectorToolSearchCandidate]:
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", [False, True])
async def test_reserved_alias_cannot_dispatch_to_a_competing_tool(monkeypatch: pytest.MonkeyPatch, hidden: bool) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        alias = session.code_name("hallo_world")
        competitor = _HiddenCodeCandidate(alias.replace("_", "-")) if hidden else _CompetingCodeCandidate(alias)
        session.server.tool_exposure_runtime.add_gateway_provider(competitor)
        assert session.public_name("hallo_world") not in await _search_matches(session)
        result = await session.execute_code(f"{alias}()")
        assert result["outcome"] == "failure"
        assert not result["nested_calls"]

        await _revoke_exact_tool_grant(session, "hallo_world")
        await session.refresh_permissions()
        result = await session.execute_code(f"{alias}()")
        assert result["outcome"] == "failure"
        assert not result["nested_calls"]
        assert not competitor.called
        assert not session.guest.prepared_sources


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_anonymous_wrappers_do_not_expose_published_sdk_tools(monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=exposure, anonymous=True) as session:
        name = session.public_name("hallo_world")
        assert name not in await _search_matches(session)
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}()")
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
        else:
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        assert not session.guest.prepared_sources
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_code_mode_readmits_on_each_nested_call(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        async def revoke() -> None:
            await _revoke_exact_tool_grant(session, "hallo_world")

        session.guest.after_invoke = revoke
        call = f"{session.code_name('hallo_world')}()"
        result = await session.execute_code(f"{call}\n{call}")
        assert result["outcome"] == "failure"
        assert [call["outcome"] for call in result["nested_calls"]] == ["success", "failure"]
        assert session.guest.prepared_sources == ["pinned source"]
        assert session.guest.invocations == ["hallo_world"]


@pytest.mark.asyncio
async def test_deferred_denies_known_name_before_cached_grant_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="deferred") as session:
        name = session.public_name("hallo_world")
        assert name in await _search_matches(session)
        await _revoke_exact_tool_grant(session, "hallo_world")

        assert name in await _search_matches(session)
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        assert not session.guest.prepared_sources
        await session.refresh_permissions()
        assert name not in await _search_matches(session)


@pytest.mark.asyncio
async def test_stale_discovery_cannot_admit_a_revoked_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        name = session.public_name("hallo_world")
        await _revoke_exact_tool_grant(session, "hallo_world")

        assert name in {tool.name for tool in await session.client.list_tools()}
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(name, {})
        assert not session.guest.prepared_sources

        await session.refresh_permissions()
        assert name not in {tool.name for tool in await session.client.list_tools()}


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawal", ["unpublish", "disable", "configuration"])
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_stale_discovery_cannot_admit_tools_after_runtime_state_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch,
    withdrawal: str,
    exposure: harness.Exposure,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=exposure) as session:
        name = session.public_name("hallo_world")
        if withdrawal == "unpublish":
            publication = await create_connector_publishing_store(session.database)
            await publication.unpublish_connector(session.permission_id)
        elif withdrawal == "disable":
            activation = await create_capability_activation_store(session.database)
            await activation.set_status(
                CapabilityRef("sdk", session.permission_id, "tool", "hallo_world"),
                ActivationStatus.DISABLED,
            )
        else:
            await begin_saved_check(session.database, session.connector_id)

        names = {tool.name for tool in await session.client.list_tools()} if exposure == "direct" else await _search_matches(session)
        assert name in names
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}()")
            assert result["outcome"] == "failure"
            assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        else:
            tool_name, arguments = (
                ("execute_tool", {"tool_name": name, "arguments": {}})
                if exposure == "deferred"
                else (name, {})
            )
            with pytest.raises(ToolError, match="SDK tool is not available"):
                await session.client.call_tool(tool_name, arguments)
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_agent_direct_sdk_read_grants_replace_each_other_without_sibling_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact", "agent", inventory="reads") as session:
        name = session.public_name("hallo_world")
        root = f"umbod-managed://{session.connector_id}/hello/world"
        await session.replace_agent_grants(0, ConnectorCapabilityRef(session.permission_id, "prompt", "hallo_world"))
        assert (await session.client.get_prompt(name)).messages[0].content.text == "Prompt greeting"
        with pytest.raises(MCPError):
            await session.client.read_resource(root)
        await session.replace_agent_grants(1, ConnectorCapabilityRef(session.permission_id, "resource", "hello://world"))
        assert (await session.client.read_resource(root))[0].text == "hello://world"
        with pytest.raises(MCPError):
            await session.client.get_prompt(name)
        with pytest.raises(MCPError):
            await session.client.read_resource(root + "/Ada")
        await session.replace_agent_grants(
            2, ConnectorCapabilityRef(session.permission_id, "resource_template", "hello://world/{person}"),
        )
        assert (await session.client.read_resource(root + "/Ada"))[0].text == "hello://world/Ada"
        with pytest.raises(MCPError):
            await session.client.read_resource(root)
        assert session.guest.invocations == ["prompt:hallo_world", "hello://world", "hello://world/Ada"]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["member", "agent"])
async def test_read_only_projection_and_fresh_revocation_for_every_read_kind(
    monkeypatch: pytest.MonkeyPatch, caller: Literal["member", "agent"],
) -> None:
    async with harness.session(monkeypatch, "exact", caller, inventory="reads") as session:
        identity = session.permission_id
        name = session.public_name("hallo_world")
        root = f"umbod-managed://{session.connector_id}/hello/world"
        assert name not in {prompt.name for prompt in await session.client.list_prompts()}
        refs = (
            ConnectorCapabilityRef(identity, "prompt", "hallo_world"),
            ConnectorCapabilityRef(identity, "resource", "hello://world"),
            ConnectorCapabilityRef(identity, "resource_template", "hello://world/{person}"),
        )
        await session.grant_capabilities(*refs)
        assert name in {prompt.name for prompt in await session.client.list_prompts()}
        assert root in {str(entry.uri) for entry in await session.client.list_resources()}
        assert root + "/{person}" in {entry.uri_template for entry in await session.client.list_resource_templates()}
        assert not session.guest.prepared_sources
        assert (await session.client.get_prompt(name)).messages[0].content.text == "Prompt greeting"
        assert (await session.client.read_resource(root))[0].text == "hello://world"
        assert (await session.client.read_resource(root + "/Ada"))[0].text == "hello://world/Ada"
        await patch_group_permissions(session.database, session.group, ConnectorPermissionPatch(
            connectors=(), capabilities=tuple(CapabilityPermissionUpdate(ref, "disabled") for ref in refs),
        ))
        with pytest.raises(MCPError):
            await session.client.get_prompt(name)
        for uri in (root, root + "/Ada"):
            with pytest.raises(MCPError):
                await session.client.read_resource(uri)
        assert session.guest.invocations == ["prompt:hallo_world", "hello://world", "hello://world/Ada"]


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["deferred", "codemode"])
async def test_disabled_upload_forces_direct_without_granting_same_named_prompt(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure=exposure, inventory="mixed") as session:
        name = session.public_name("hallo_world")
        assert name in {tool.name for tool in await session.client.list_tools()}
        assert name not in {prompt.name for prompt in await session.client.list_prompts()}
        assert name not in await _search_matches(session)
        if exposure == "deferred":
            with pytest.raises(ToolError):
                await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
        else:
            assert (await session.execute_code(f"{session.code_name('hallo_world')}()"))["outcome"] == "failure"
        await harness.set_policy(session, "hallo_world", "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_exact_regrant_does_not_restore_pending_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact") as session:
        operation = "hallo_world"
        name = session.public_name(operation)
        await harness.set_policy(session, operation, "ask", 0)
        pending = await session.client.session.call_tool(name, {}, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        await _revoke_exact_tool_grant(session, operation)
        await session.grant_capabilities(ConnectorCapabilityRef(session.permission_id, "tool", operation))
        result = await session.client.session.call_tool(
            name, {}, request_state=pending.request_state,
            input_responses={"connector_approval": mt.ElicitResult(action="accept", content={"value": True})},
        )
        assert isinstance(result, mt.CallToolResult) and result.is_error
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_changed_inactive_sibling_contract_rejects_the_whole_runtime_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "exact", inventory="mixed") as session:
        session.guest.manifest["tools"][-1]["upload"] = "replacement"
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.usefixtures("upload_bundle")
async def test_ask_hides_managed_upload_workflow_but_not_sibling_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", "agent", inventory="mixed") as session:
        identity = session.permission_id
        await session.grant_capabilities(
            ConnectorCapabilityRef(identity, "tool", "upload"),
            ConnectorCapabilityRef(identity, "prompt", "hallo_world"),
            ConnectorCapabilityRef(identity, "resource", "hello://world"),
            ConnectorCapabilityRef(identity, "resource_template", "hello://world/{person}"),
        )
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(CapabilityRef("sdk", identity, "tool", "upload"), ActivationStatus.ENABLED)
        await session.server.managed_sdk_provider.reconcile()
        picker = session.public_name("upload")
        client = session.client
        opened = await client.call_tool(picker, {})
        assert opened.structured_content is not None
        submit = opened.structured_content["submit"]
        read = session.public_name("hallo_world")
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert set(tools) == {picker, submit, read}
        ui = tools[picker].meta["ui"]["resourceUri"]
        root = f"umbod-managed://{session.connector_id}/hello/world"
        assert {str(entry.uri) for entry in await client.list_resources()} == {root, ui}

        await harness.set_policy(session, "upload", "ask", 0)
        session.server.caller_snapshot_middleware.replace_ask_policies(await read_ask_policy_keys(session.database))
        assert [tool.name for tool in await client.list_tools()] == [read]
        assert [prompt.name for prompt in await client.list_prompts()] == [read]
        assert [str(entry.uri) for entry in await client.list_resources()] == [root]
        assert [entry.uri_template for entry in await client.list_resource_templates()] == [root + "/{person}"]
        with pytest.raises(MCPError):
            await client.read_resource(ui)
        for name in (picker, submit):
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool(name, {})
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.usefixtures("upload_bundle")
async def test_submit_rechecks_ticket_and_ask_and_dispatches_only_identical_bytes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async with harness.session(monkeypatch, "exact", inventory="mixed") as session:
        assert session.guest.maximum_bytes == 8
        await session.grant_capabilities(ConnectorCapabilityRef(session.permission_id, "tool", "upload"))
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(CapabilityRef("sdk", session.permission_id, "tool", "upload"), ActivationStatus.ENABLED)
        await session.server.managed_sdk_provider.reconcile()
        picker = session.public_name("upload")
        submit = "sdk-upload." + sha256(f"sdk.{session.connector_id.hex}.upload".encode()).hexdigest()
        data = b"%PDF-123"
        encoded = b64encode(data).decode()
        file = {"name": "same.pdf", "size": len(data), "type": "application/pdf", "data": encoded}

        async def open_picker() -> str:
            result = await session.client.call_tool(picker, {})
            payload = result.structured_content
            assert payload is not None
            ticket = payload["ticket"]
            assert fullmatch(r"[0-9a-f]{64}", ticket)
            assert payload == {"submit": submit, "ticket": ticket, "maximum_bytes": 8}
            return ticket

        old_grant = await open_picker()
        await _revoke_exact_tool_grant(session, "upload")
        await session.grant_capabilities(ConnectorCapabilityRef(session.permission_id, "tool", "upload"))
        await session.server.managed_sdk_provider.reconcile()
        assert (await session.client.call_tool(submit, {"ticket": old_grant, "file": file}, raise_on_error=False)).is_error
        assert not session.guest.invocations
        retired = await open_picker()
        ref = CapabilityRef("sdk", session.permission_id, "tool", "upload")
        await activation.set_status(ref, ActivationStatus.DISABLED)
        await activation.set_status(ref, ActivationStatus.ENABLED)
        assert (await session.client.call_tool(submit, {"ticket": retired, "file": file}, raise_on_error=False)).is_error
        stale = await open_picker()
        await harness.set_policy(session, "upload", "ask", 0)
        assert (await session.client.call_tool(submit, {"ticket": stale, "file": file}, raise_on_error=False)).is_error
        arguments = {"ticket": await open_picker(), "file": file}
        await session.grant_capabilities(
            ConnectorCapabilityRef(session.permission_id, "tool", "upload"),
            ConnectorCapabilityRef(session.permission_id, "prompt", "hallo_world"),
        )
        pending = await session.client.session.call_tool(submit, arguments, allow_input_required=True)
        assert isinstance(pending, mt.InputRequiredResult)
        approval = {"connector_approval": mt.ElicitResult(action="accept", content={"value": True})}
        changed = {**arguments, "file": {**file, "data": b64encode(b"%PDF-456").decode()}}
        with pytest.raises(MCPError):
            await session.client.session.call_tool(
                submit, changed, request_state=pending.request_state, input_responses=approval,
            )
        assert not session.guest.invocations
        result = await session.client.session.call_tool(
            submit, arguments, request_state=pending.request_state, input_responses=approval,
        )
        assert isinstance(result, mt.CallToolResult) and result.structured_content == {"result": sha256(data).hexdigest()}
        assert session.guest.invocations == ["upload"]
        assert encoded not in repr(pending) + repr(result) + caplog.text


class _RetainedSdkToolCaller(Middleware):
    def __init__(self, name: str) -> None:
        self._name = name
        self._tool: Tool | None = None

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        self._tool = next(tool for tool in tools if tool.name == self._name)
        return tools

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        if self._tool is not None and context.message.name == self._name:
            return await self._tool.run(context.message.arguments or {})
        return await call_next(context)


@pytest.mark.asyncio
async def test_a_retained_tool_object_readmits_after_disabling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "all_tools") as session:
        name = session.public_name("hallo_world")
        session.server.middleware.insert(0, _RetainedSdkToolCaller(name))
        await session.client.list_tools()
        activation = await create_capability_activation_store(session.database)
        await activation.set_status(
            CapabilityRef("sdk", session.permission_id, "tool", "hallo_world"),
            ActivationStatus.DISABLED,
        )
        await session.server.managed_sdk_provider.reconcile()

        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(name, {})
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_withdrawal_during_source_preparation_prevents_handler_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "all_tools") as session:
        async def revoke() -> None:
            await _revoke_exact_tool_grant(session, "hallo_world")

        session.guest.before_prepare = revoke
        with pytest.raises(ToolError, match="SDK tool is not available"):
            await session.client.call_tool(session.public_name("hallo_world"), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "codemode"])
async def test_oidc_membership_withdrawal_during_preparation_prevents_handler_execution(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    async with harness.session(monkeypatch, "all_tools", "oidc", exposure=exposure) as session:
        mappings = create_provider_group_mappings_service(session.database)

        saved = await mappings.get("administrator")

        async def remove_membership() -> None:
            await reset_mappings(session.database, saved)

        session.guest.before_prepare = remove_membership
        if exposure == "codemode":
            result = await session.execute_code(f"{session.code_name('hallo_world')}()")
            assert result["outcome"] == "failure"
            assert [call["outcome"] for call in result["nested_calls"]] == ["failure"]
        else:
            with pytest.raises(ToolError, match="SDK tool is not available"):
                await session.client.call_tool(session.public_name("hallo_world"), {})
        assert session.guest.prepared_sources == ["pinned source"]
        assert not session.guest.invocations


@pytest.mark.asyncio
async def test_connector_scoped_request_cannot_discover_or_call_a_sdk_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with harness.session(monkeypatch, "all_tools") as session:
        handle = set_request_connector_scope("downstream")
        try:
            name = session.public_name("hallo_world")
            assert name not in {tool.name for tool in await session.client.list_tools()}
            with pytest.raises(ToolError):
                await session.client.call_tool(name, {})
        finally:
            reset_request_connector_scope(handle)
        assert not session.guest.invocations


@pytest.mark.asyncio
@pytest.mark.parametrize("exposure", ["direct", "deferred", "codemode"])
async def test_stateful_session_checks_the_scope_of_each_http_message(
    monkeypatch: pytest.MonkeyPatch, exposure: harness.Exposure,
) -> None:
    scoped = False

    def current_scope() -> bool:
        return scoped

    async with timeout(10):
        async with harness.session(monkeypatch, "all_tools", scoped_message=current_scope, exposure=exposure) as session:
            name = session.public_name("hallo_world")

            async def discovered_names() -> set[str]:
                if exposure == "direct":
                    return {tool.name for tool in await session.client.list_tools()}
                return await _search_matches(session)

            assert name in await discovered_names()
            if exposure == "codemode":
                result = await session.execute_code(f"{session.code_name('hallo_world')}()")
                assert result["outcome"] == "success"
            else:
                tool_name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
                assert not (await session.client.call_tool(tool_name, arguments)).is_error
            assert len(session.guest.invocations) == 1
            session.guest.invocations.clear()
            scoped = True
            assert name not in await discovered_names()
            if exposure == "codemode":
                result = await session.execute_code(f"{session.code_name('hallo_world')}()")
                assert result["outcome"] == "failure"
                assert not result["nested_calls"]
            else:
                tool_name, arguments = harness.tool_call(session, exposure, "hallo_world", {})
                denial = "not found or not authorized" if exposure == "direct" else "Unknown tool"
                with pytest.raises(ToolError, match=denial):
                    await session.client.call_tool(tool_name, arguments)
            assert not session.guest.invocations


@pytest.mark.asyncio
async def test_stateful_code_mode_binds_the_current_messages_verified_group_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    ungranted = False

    def current_ungranted() -> bool:
        return ungranted

    async with timeout(10):
        async with harness.session(monkeypatch, "exact", ungranted_message=current_ungranted, exposure="codemode") as session:
            name = session.public_name("hallo_world")
            call = f"{session.code_name('hallo_world')}()"
            assert name in await _search_matches(session)
            assert (await session.execute_code(call))["outcome"] == "success"

            ungranted = True
            assert name not in await _search_matches(session)
            result = await session.execute_code(call)
            assert result["outcome"] == "failure"
            assert not result["nested_calls"]
            assert session.guest.invocations == ["hallo_world"]
