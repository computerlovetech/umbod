import json
from enum import Enum, auto
from typing import Literal

from pydantic import TypeAdapter

from messaging.in_memory import InMemoryEventCheckpointStoreFactory, InMemoryEventCheckpointStoreMessages
from messaging.models import StreamEvent
from messaging.ports import EventCheckpointStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.network.http import AsyncHttpClient, HttpRedirectPolicy, HttpRequest, HttpTimeoutError, NoHttpBody
from umbod.core.persistence import Database
from umbod.mcp.messaging.projection import ProjectionEventReader, TransientProjectionReadError


_RETRYABLE_EVENT_HTTP_STATUSES = frozenset({502, 503, 504})


class ProjectionEventHttpError(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f'Projection event GET failed with HTTP {status_code}')
        self.status_code = status_code


class HttpProjectionEventReader:
    def __init__(self, api_base_url: str, client: AsyncHttpClient) -> None:
        self._base_url = api_base_url.rstrip('/')
        self._client = client

    async def list_after(self, sequence: int, limit: int) -> list[StreamEvent]:
        request = HttpRequest(
            method='GET',
            url=f'{self._base_url}/system/events',
            headers={'Accept': 'application/json', 'Accept-Encoding': 'identity'},
            query={'after_sequence': sequence, 'limit': limit},
            body=NoHttpBody(),
            timeout=10.0,
            redirects=HttpRedirectPolicy.CLIENT_DEFAULT,
        )
        try:
            async with self._client.stream(request) as response:
                if not 200 <= response.status_code < 300:
                    error = ProjectionEventHttpError(response.status_code)
                    if response.status_code in _RETRYABLE_EVENT_HTTP_STATUSES:
                        raise TransientProjectionReadError("Projection event source temporarily unavailable") from error
                    raise error
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
        except HttpTimeoutError as error:
            raise TransientProjectionReadError("Projection event read timed out") from error
        return TypeAdapter(list[StreamEvent]).validate_python(json.loads(body))


class DatabaseProjectionEventReader:
    def __init__(self, database: Database) -> None:
        self._stream = DatabaseEventStream(database)

    async def list_after(self, sequence: int, limit: int) -> list[StreamEvent]:
        return await self._stream.list_after_types(sequence, limit, (
            'connector.publication.changed',
            'connector.configuration.changed',
            'connector.capability_activation.changed',
            'connector.invocation_policy.changed',
            'connector.capability_description_override.changed',
            'connector.discovery.changed',
            'mcp.group_permission.changed',
            'mcp.provider_exposure.changed',
            'filesystem.discovery_changed',
        ))


class McpHttpClientDisabled(Enum):
    DISABLED = auto()


class McpMessagingAdapterFactory:
    def __init__(self, transport: Literal['http', 'sql'], api_base_url: str, database: Database, http_client: AsyncHttpClient | McpHttpClientDisabled) -> None:
        self._transport = transport
        self._api_base_url = api_base_url
        self._database = database
        self._http_client = http_client

    def create_checkpoint_store(self) -> EventCheckpointStore:
        return InMemoryEventCheckpointStoreFactory(InMemoryEventCheckpointStoreMessages()).create()

    def create_projection_reader(self) -> ProjectionEventReader:
        if self._transport == 'sql':
            return DatabaseProjectionEventReader(self._database)
        if isinstance(self._http_client, McpHttpClientDisabled):
            raise ValueError('HTTP projection event polling requires an HTTP client')
        return HttpProjectionEventReader(self._api_base_url, self._http_client)
