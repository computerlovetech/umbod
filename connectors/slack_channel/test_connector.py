from collections.abc import Awaitable, Callable
from json import dumps, loads
from pathlib import Path
from typing import Any

import pytest
from connector import check_configuration, connector, list_users, send_message
from pydantic_monty import AsyncMonty
from umbod.config import InMemoryConnectorStoreConfig
from umbod.core.connectors.portable import PortableExecutionError
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.models import ValidatedSource
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore,
    ManagedHttpTargetDeclaration,
    PortableConnectorSubmit,
)
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
)
from umbod.core.connectors.portable.targets import HttpBinding
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.infrastructure.portable_connectors import (
    MontyDraftSourceValidator,
    portable_sdk_mount,
)
from umbod.infrastructure.portable_connectors.offline import open_portable_tool_runtime
from umbod_sdk.connectors.api.http import (
    HttpPostRequest,
    HttpRequest,
    HttpRequestBoundary,
    RawHttpResponse,
)
from umbod_sdk.connectors.http import HttpContext

pytestmark = pytest.mark.asyncio
_CHANNEL = "C0123456789"
_TS = "1712345678.000100"
_CONFIG = {"channel": _CHANNEL}
_ALLOWED_TARGETS = frozenset({"slack"})


class RecordingTransport:
    def __init__(self, response: RawHttpResponse | TimeoutError) -> None:
        self.response = response
        self.requests: list[HttpRequest] = []

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        if isinstance(self.response, TimeoutError):
            raise self.response
        return self.response


def _context(transport: RecordingTransport) -> HttpContext:
    boundary = HttpRequestBoundary(targets=connector.manifest()["http_targets"], transport=transport)
    return HttpContext(dispatch=boundary.dispatch)


def _json_response(payload: dict[str, object]) -> RawHttpResponse:
    return RawHttpResponse(200, dumps(payload).encode())


@pytest.fixture
def source() -> str:
    return Path(__file__).with_name("connector.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("configuration,expected", [
    (_CONFIG, True), ({"channel": "G0123456789"}, True), ({}, False),
    ({"channel": "D0123456789"}, False), ({"channel": "#general"}, False),
    ({"channel": "C0123456789\n"}, False), ({"channel": "C٠123"}, False),
    ({"channel": 123}, False), ({"channel": "C"}, False), ({"channel": "C0123", "extra": "x"}, False),
])
async def test_configuration_check_accepts_only_channel_ids_without_http(
    configuration: dict[str, object], expected: bool,
) -> None:
    transport = RecordingTransport(TimeoutError())

    result = await check_configuration(configuration=configuration, context=_context(transport))
    assert result.valid is expected
    assert set(result.field_messages) == (set() if expected else {"channel"})
    assert not transport.requests


@pytest.mark.parametrize("operation", [list_users, send_message])
async def test_tools_recheck_configured_channel_before_http(
    operation: Callable[..., Awaitable[dict[str, Any]]],
) -> None:
    transport = RecordingTransport(TimeoutError())
    arguments = {"text": "Hello"} if operation is send_message else {}

    result = await operation(configuration={"channel": "#general"}, context=_context(transport), **arguments)

    assert result == {"error": "invalid_configuration"}
    assert not transport.requests


@pytest.mark.parametrize("metadata", [{}, {"response_metadata": {}}, {"response_metadata": {"next_cursor": ""}}])
async def test_list_users_first_page_omits_cursor_and_normalizes_end(metadata: dict[str, object]) -> None:
    transport = RecordingTransport(_json_response({"ok": True, "members": [], **metadata}))

    result = await list_users(configuration=_CONFIG, context=_context(transport))

    assert result == {"members": [], "next_cursor": ""}
    assert transport.requests == [HttpRequest(
        "slack", "GET", ("api", "conversations.members"), (("channel", _CHANNEL), ("limit", "200")), "json",
    )]


@pytest.mark.parametrize("monty", [False, True])
async def test_list_users_requests_one_page_with_opaque_cursor(source: str, monty: bool) -> None:
    transport = RecordingTransport(_json_response({
        "ok": True, "members": ["U0123456789", "W0123456789"], "response_metadata": {"next_cursor": "next=="},
    }))
    cursor = "previous+/="

    if monty:
        async with open_portable_tool_runtime() as runtime:
            prepared = await runtime.prepare(source)
            result = await runtime.invoke_tool(
                prepared, "list_users", _CONFIG, {"cursor": cursor}, HttpBinding(_ALLOWED_TARGETS, transport),
            )
    else:
        result = await list_users(configuration=_CONFIG, context=_context(transport), cursor=cursor)

    assert result == {"members": ["U0123456789", "W0123456789"], "next_cursor": "next=="}
    assert transport.requests == [HttpRequest(
        "slack", "GET", ("api", "conversations.members"),
        (("channel", _CHANNEL), ("limit", "200"), ("cursor", cursor)), "json",
    )]


@pytest.mark.parametrize("monty", [False, True])
async def test_send_message_posts_plain_text_once_and_returns_slack_channel_and_timestamp(source: str, monty: bool) -> None:
    slack_channel = "C9876543210"
    transport = RecordingTransport(_json_response({"ok": True, "channel": slack_channel, "ts": _TS, "message": {}}))
    text = "Hello *team* & <!here>"

    if monty:
        async with open_portable_tool_runtime() as runtime:
            prepared = await runtime.prepare(source)
            result = await runtime.invoke_tool(
                prepared, "send_message", _CONFIG, {"text": text}, HttpBinding(_ALLOWED_TARGETS, transport),
            )
    else:
        result = await send_message(configuration=_CONFIG, context=_context(transport), text=text)

    assert result == {"channel": slack_channel, "ts": _TS}
    request, = transport.requests
    assert isinstance(request, HttpPostRequest)
    assert (request.target, request.method, request.path, request.query) == ("slack", "POST", ("api", "chat.postMessage"), ())
    assert loads(request.body) == {
        "channel": _CHANNEL, "text": "Hello *team* &amp; &lt;!here&gt;", "mrkdwn": False,
        "parse": "none", "unfurl_links": False, "unfurl_media": False,
    }


@pytest.mark.parametrize("text", ["", " \n", "x" * 4001])
async def test_send_message_rejects_blank_or_oversized_text_without_http(text: str) -> None:
    transport = RecordingTransport(TimeoutError())

    assert await send_message(configuration=_CONFIG, context=_context(transport), text=text) == {"error": "invalid_text"}
    assert not transport.requests


@pytest.mark.parametrize("response,expected", [
    (_json_response({"ok": False, "error": "not_in_channel"}),
     {"error": "slack_rejected", "slack_error": "not_in_channel"}),
    (_json_response({"ok": False, "error": "private upstream details"}), {"error": "slack_error"}),
    (RawHttpResponse(429, b"private upstream details"), {"error": "slack_http_error", "status": 429}),
    (RawHttpResponse(302, b"private upstream details"), {"error": "redirect_disallowed"}),
    (RawHttpResponse(204, b""), {"error": "invalid_response"}),
    (RawHttpResponse(200, b"not JSON"), {"error": "invalid_response"}),
    (_json_response({"ok": True, "channel": _CHANNEL}), {"error": "response_contract_mismatch"}),
    (_json_response({"ok": True, "channel": _CHANNEL, "ts": "17.invalid"}), {"error": "response_contract_mismatch"}),
    (_json_response({"ok": True, "channel": "D99999", "ts": _TS}), {"error": "response_contract_mismatch"}),
])
async def test_send_message_sanitizes_failed_responses_without_retrying(
    response: RawHttpResponse, expected: dict[str, object],
) -> None:
    transport = RecordingTransport(response)

    result = await send_message(configuration=_CONFIG, context=_context(transport), text="Hello")

    assert result == expected
    assert len(transport.requests) == 1


@pytest.mark.parametrize("payload,expected", [
    ({"ok": False, "error": "invalid_cursor"}, {"error": "slack_rejected", "slack_error": "invalid_cursor"}),
    ({"ok": False}, {"error": "response_contract_mismatch"}),
    ({"ok": "true", "members": []}, {"error": "response_contract_mismatch"}),
    ({"ok": True, "members": [123]}, {"error": "response_contract_mismatch"}),
    ({"ok": True, "members": [], "response_metadata": {"next_cursor": 4}}, {"error": "response_contract_mismatch"}),
    ({"ok": True, "members": [], "response_metadata": {"next_cursor": "🌐" * 321}}, {"error": "response_contract_mismatch"}),
])
async def test_list_users_does_not_return_invalid_envelopes(
    payload: dict[str, object], expected: dict[str, str],
) -> None:
    transport = RecordingTransport(_json_response(payload))

    assert await list_users(configuration=_CONFIG, context=_context(transport)) == expected
    assert len(transport.requests) == 1


async def test_largest_accepted_cursor_can_be_sent_back_even_with_multibyte_text() -> None:
    cursor = "🌐" * 320
    channel = "C" + "0" * 63
    transport = RecordingTransport(_json_response({
        "ok": True, "members": [], "response_metadata": {"next_cursor": cursor},
    }))
    context = _context(transport)

    result = await list_users(configuration={"channel": channel}, context=context)
    followup = await list_users(configuration={"channel": channel}, context=context, cursor=result["next_cursor"])

    assert followup["next_cursor"] == cursor
    assert len(transport.requests) == 2
    assert transport.requests[-1].query[-1] == ("cursor", cursor)


async def test_monty_send_message_preserves_unknown_delivery_without_retry(source: str) -> None:
    transport = RecordingTransport(TimeoutError("private upstream details"))

    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        result = await runtime.invoke_tool(
            prepared, "send_message", _CONFIG, {"text": "Hello"}, HttpBinding(_ALLOWED_TARGETS, transport),
        )

    assert result == {"error": "outcome_unknown"}
    assert len(transport.requests) == 1


async def test_monty_checks_configuration_and_rejects_extra_public_inputs(source: str) -> None:
    transport = RecordingTransport(TimeoutError())
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert prepared.manifest == loads(dumps(connector.manifest()))
        assert (await runtime.check_configuration(prepared, _CONFIG)).valid
        rejected = await runtime.check_configuration(prepared, {"channel": "#general"})
        assert not rejected.valid
        assert rejected.field_messages == {
            "channel": "Enter a Slack channel ID starting with C or G, followed by capital letters or digits.",
        }
        with pytest.raises(PortableExecutionError, match="Invalid portable configuration"):
            await runtime.check_configuration(prepared, {**_CONFIG, "extra": "x"})
        with pytest.raises(PortableExecutionError, match="Invalid portable tool arguments"):
            await runtime.invoke_tool(prepared, "list_users", _CONFIG, {"limit": 201}, HttpBinding(_ALLOWED_TARGETS, transport))
        with pytest.raises(PortableExecutionError, match="Invalid portable tool arguments"):
            await runtime.invoke_tool(
                prepared, "send_message", _CONFIG, {"text": "Hello", "channel": "G0123456789"}, HttpBinding(_ALLOWED_TARGETS, transport),
            )
    assert not transport.requests


async def test_local_draft_validation_and_submission_pin_inactive_slack_target(source: str) -> None:
    persistence = ConfiguredPersistenceRuntimeProvider(InMemoryConnectorStoreConfig()).create()
    try:
        await persistence.readiness.ensure_ready()
        database = persistence.database
        drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
        author = AdministratorDraftAuthor(DraftAuthor("https://issuer.example", "offline-admin"))
        revision = await drafts.create(author, source)
        with portable_sdk_mount() as mount:
            async with AsyncMonty(max_processes=1) as pool:
                validator = MontyDraftSourceValidator(pool, mount, 8)
                validation = PortableDraftValidation(drafts, validator, max_concurrent_validations=1)
                report = await validation.validate_revision(author, revision.draft_id, revision.revision_id)
                assert isinstance(report.outcome, ValidatedSource), report.outcome
                assert report.outcome.manifest.manifest_version == 2
                assert report.outcome.manifest.http_targets == connector.manifest()["http_targets"]
                service = PortableConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
                receipt = await service.submit(author, revision.draft_id, revision.revision_id)
        assert receipt.status == "inactive"
        assert receipt.revision_id == revision.revision_id
        pinned = await DatabasePinnedPortableSourceReader(database).read_pinned_bundle(receipt.connector_id)
        assert pinned.source.source == source
        assert pinned.targets.for_kind(HTTP_INVENTORY).declarations == (ManagedHttpTargetDeclaration(
            target_id="slack", description=connector.manifest()["http_targets"]["slack"],
        ),)
    finally:
        await persistence.shutdown()
