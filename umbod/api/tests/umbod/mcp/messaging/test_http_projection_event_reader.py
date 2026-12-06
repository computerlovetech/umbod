import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from messaging.models import MessagingEvent, StreamEvent
from umbod.core.network.http import AsyncHttpStreamResponse, HttpRedirectPolicy, HttpRequest, HttpTimeoutError, NoHttpBody
from umbod.mcp.messaging.projection import TransientProjectionReadError
from umbod.mcp.messaging.transport import HttpProjectionEventReader, ProjectionEventHttpError


pytestmark = pytest.mark.asyncio
_BASE_URL = 'http://api.example.test/prefix/'
_EVENT_BODY = b'[{"sequence":4,"event":{"event_type":"connector.publication.changed","subject":"connector:test","occurred_at":"2026-01-01T00:00:00Z"}}]'


@dataclass(frozen=True)
class EventResponse:
    status_code: int
    headers: Mapping[str, str]
    body: bytes

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield self.body[:8]
        yield self.body[8:]


class EventHttpClient:
    def __init__(self, status_code: int, body: bytes) -> None:
        self._response = EventResponse(status_code, {}, body)
        self.requests: list[HttpRequest] = []

    @asynccontextmanager
    async def stream(self, request: HttpRequest) -> AsyncIterator[AsyncHttpStreamResponse]:
        self.requests.append(request)
        yield self._response

    async def aclose(self) -> None:
        pytest.fail('Event polling does not own the HTTP client')


async def test_list_after_sends_event_request_and_validates_events() -> None:
    client = EventHttpClient(200, _EVENT_BODY)

    events = await HttpProjectionEventReader(_BASE_URL, client).list_after(3, 20)

    assert events == [
        StreamEvent(
            sequence=4,
            event=MessagingEvent(
                event_type='connector.publication.changed',
                subject='connector:test',
                occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            ),
        ),
    ]
    assert client.requests == [
        HttpRequest(
            method='GET',
            url=f'{_BASE_URL}system/events',
            headers={'Accept': 'application/json', 'Accept-Encoding': 'identity'},
            query={'after_sequence': 3, 'limit': 20},
            body=NoHttpBody(),
            timeout=10.0,
            redirects=HttpRedirectPolicy.CLIENT_DEFAULT,
        ),
    ]


@pytest.mark.parametrize('status_code', [302, 401, 403, 404, 500])
async def test_list_after_rejects_unsuccessful_responses_before_parsing(status_code: int) -> None:
    reader = HttpProjectionEventReader(_BASE_URL, EventHttpClient(status_code, b'invalid JSON'))

    with pytest.raises(ProjectionEventHttpError, match=f'HTTP {status_code}'):
        await reader.list_after(0, 10)


@pytest.mark.parametrize('status_code', [502, 503, 504])
async def test_list_after_classifies_temporary_http_failures_before_parsing(status_code: int) -> None:
    reader = HttpProjectionEventReader(_BASE_URL, EventHttpClient(status_code, b'invalid JSON'))

    with pytest.raises(TransientProjectionReadError) as raised:
        await reader.list_after(0, 10)

    cause = raised.value.__cause__
    assert isinstance(cause, ProjectionEventHttpError)
    assert cause.status_code == status_code


class TimedOutEventResponse(EventResponse):
    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        async for chunk in super().aiter_bytes():
            yield chunk
            raise HttpTimeoutError("event transport timed out")


class TimedOutEventHttpClient(EventHttpClient):
    @asynccontextmanager
    async def stream(self, request: HttpRequest) -> AsyncIterator[AsyncHttpStreamResponse]:
        self.requests.append(request)
        yield TimedOutEventResponse(200, {}, _EVENT_BODY)


async def test_list_after_classifies_transport_timeout() -> None:
    reader = HttpProjectionEventReader(_BASE_URL, TimedOutEventHttpClient(200, _EVENT_BODY))

    with pytest.raises(TransientProjectionReadError) as raised:
        await reader.list_after(0, 10)

    assert isinstance(raised.value.__cause__, HttpTimeoutError)


@pytest.mark.parametrize('body', [b'{"events":[]}', b'[{"sequence":4,"event":{}}]'])
async def test_list_after_rejects_invalid_event_list_schema(body: bytes) -> None:
    reader = HttpProjectionEventReader(_BASE_URL, EventHttpClient(200, body))

    with pytest.raises(ValidationError):
        await reader.list_after(0, 10)


async def test_list_after_rejects_invalid_json() -> None:
    reader = HttpProjectionEventReader(_BASE_URL, EventHttpClient(200, b'['))

    with pytest.raises(json.JSONDecodeError):
        await reader.list_after(0, 10)
