from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from pydantic import ValidationError

from umbod.core.capabilities.tools.refs import ConnectorToolRef
from umbod.core.connectors.native.tools.runtime_state import ConnectorToolRuntimeState
from umbod.core.network.http import (
    AsyncHttpClient,
    AsyncHttpStreamResponse,
    HttpRedirectPolicy,
    HttpRequest,
    NoHttpBody,
)
from umbod.mcp.connectors.native.infrastructure.runtime_state_http import (
    RuntimeStateHttpError,
)
from umbod.mcp.connectors.native.runtime_state import (
    ConnectorRuntimeState,
    HttpConnectorRuntimeStateReader,
)
from umbod.mcp.connectors.native.tools.infrastructure.http_clients import (
    HttpConnectorToolRuntimeStateReader,
)

_BASE_URL = "http://internal-api/prefix/"
_TOOL_KEY = ConnectorToolRef("calendar", "read")
_CONNECTOR_BODY = b'{"connector_id":"calendar","display_name":"Calendar","available":true,"published":false,"configuration":{"region":"eu"}}'
_TOOL_BODY = b'{"connector_id":"calendar","operation_name":"read","status":"enabled"}'

pytestmark = pytest.mark.asyncio


@dataclass(frozen=True)
class RuntimeStateResponse:
    status_code: int
    headers: Mapping[str, str]
    body: bytes

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield self.body[:8]
        yield self.body[8:]


class RuntimeStateHttpClient:
    def __init__(self, status_code: int, body: bytes) -> None:
        self._response = RuntimeStateResponse(status_code, {}, body)
        self.requests: list[HttpRequest] = []

    @asynccontextmanager
    async def stream(
        self, request: HttpRequest
    ) -> AsyncIterator[AsyncHttpStreamResponse]:
        self.requests.append(request)
        yield self._response

    async def aclose(self) -> None:
        pytest.fail("Readers must not own the HTTP client")


def _get_connector(client: AsyncHttpClient) -> Awaitable[ConnectorRuntimeState | None]:
    return HttpConnectorRuntimeStateReader(
        _BASE_URL, client
    ).get_connector_runtime_state("calendar")


def _list_connectors(client: AsyncHttpClient) -> Awaitable[list[ConnectorRuntimeState]]:
    return HttpConnectorRuntimeStateReader(
        _BASE_URL, client
    ).list_connector_runtime_states()


def _get_tool(client: AsyncHttpClient) -> Awaitable[ConnectorToolRuntimeState | None]:
    return HttpConnectorToolRuntimeStateReader(_BASE_URL, client).get_runtime_state(
        _TOOL_KEY
    )


@pytest.mark.parametrize(
    "lookup,path,body,expected",
    [
        (
            _get_connector,
            "calendar/runtime-state",
            _CONNECTOR_BODY,
            ConnectorRuntimeState(
                connector_id="calendar",
                display_name="Calendar",
                available=True,
                published=False,
                configuration={"region": "eu"},
            ),
        ),
        (
            _list_connectors,
            "runtime-state",
            b"[" + _CONNECTOR_BODY + b"]",
            [
                ConnectorRuntimeState(
                    connector_id="calendar",
                    display_name="Calendar",
                    available=True,
                    published=False,
                    configuration={"region": "eu"},
                )
            ],
        ),
        (
            _get_tool,
            "calendar/tool/read",
            _TOOL_BODY,
            ConnectorToolRuntimeState(_TOOL_KEY, "enabled"),
        ),
    ],
)
async def test_readers_send_exact_runtime_get_and_map_dtos(
    lookup: Callable[[AsyncHttpClient], Awaitable[object]],
    path: str,
    body: bytes,
    expected: object,
) -> None:
    client = RuntimeStateHttpClient(201, body)

    assert await lookup(client) == expected
    assert client.requests == [
        HttpRequest(
            method="GET",
            url=f"{_BASE_URL}system/connectors/{path}",
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            query={},
            body=NoHttpBody(),
            timeout=10.0,
            redirects=HttpRedirectPolicy.CLIENT_DEFAULT,
        )
    ]


@pytest.mark.parametrize("lookup", [_get_connector, _get_tool])
async def test_missing_individual_state_returns_none(
    lookup: Callable[[AsyncHttpClient], Awaitable[object]],
) -> None:
    assert await lookup(RuntimeStateHttpClient(404, b"not JSON")) is None


async def test_missing_runtime_state_list_fails() -> None:
    with pytest.raises(RuntimeStateHttpError, match="HTTP 404"):
        await _list_connectors(RuntimeStateHttpClient(404, b"[]"))


@pytest.mark.parametrize("lookup", [_get_connector, _list_connectors, _get_tool])
@pytest.mark.parametrize("status_code", [302, 500])
async def test_readers_reject_unfollowed_redirects_and_other_http_failures(
    lookup: Callable[[AsyncHttpClient], Awaitable[object]],
    status_code: int,
) -> None:
    with pytest.raises(RuntimeStateHttpError, match=f"HTTP {status_code}"):
        await lookup(RuntimeStateHttpClient(status_code, b"not JSON"))


@pytest.mark.parametrize(
    "lookup,body",
    [
        (_get_connector, b'{"connector_id":"calendar"}'),
        (_list_connectors, b'[{"connector_id":"calendar"}]'),
        (_get_tool, _TOOL_BODY.replace(b'"enabled"', b'"unknown"')),
    ],
)
async def test_readers_validate_successful_response_dtos(
    lookup: Callable[[AsyncHttpClient], Awaitable[object]],
    body: bytes,
) -> None:
    with pytest.raises(ValidationError):
        await lookup(RuntimeStateHttpClient(200, body))
