from tests.umbod.core.connectors.downstream_mcp.adapters.credential_fakes import MemoryCredentialStore

import httpx2
import pytest
from pydantic import SecretStr
from .client_fakes import shared_http_transport
from umbod.infrastructure.mcp.client.client import create_shared_mcp_client, create_interactive_mcp_client
from umbod.tracing import operation_span, trace_headers

from umbod.core.connectors.downstream_mcp.models import (
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
    OAuthConnectorDefinition,
    OAuthCredentialState,
    StaticBearerConnectorDefinition,
    StaticBearerCredentialState,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage import AuthorizationDocument
from umbod.core.connectors.downstream_mcp.oauth.provider import InteractiveConnectorOAuth
from umbod.infrastructure.mcp.client.shared_client import (
    FastMCPDownstreamClientFactory,
)
from umbod.infrastructure.mcp.client.shared_connection import (
    FastMCPDownstreamConnectionFactory,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("interactive", [False, True])
async def test_mcp_transport_propagates_only_active_child_and_preserves_auth(interactive: bool) -> None:
    url = "https://weather.example/mcp"
    auth = httpx2.BasicAuth("user", "password")
    transport = shared_http_transport(
        lambda: create_interactive_mcp_client(url, auth) if interactive else create_shared_mcp_client(url, True, probe=False, auth=auth)
    )
    assert transport.url == url
    sent: list[dict[str, str]] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(dict(request.headers))
        assert request.headers.get("traceparent") == trace_headers().get("traceparent")
        return httpx2.Response(200)

    assert transport.httpx_client_factory is not None
    async with transport.httpx_client_factory(
        auth=transport.auth, transport=httpx2.MockTransport(respond),
        headers={"traceparent": "untrusted", "baggage": "private", "tracestate": "private"},
    ) as http_client:
        with operation_span("test"):
            parent = trace_headers()["traceparent"]
            await http_client.post(url)
            assert trace_headers()["traceparent"] == parent
        await http_client.post(url)

    assert sent[0]["traceparent"].split("-")[1] == parent.split("-")[1]
    assert sent[0]["traceparent"] != parent
    assert "traceparent" not in sent[1]
    for headers in sent:
        assert headers["authorization"].startswith("Basic ")
        assert "baggage" not in headers and "tracestate" not in headers


def test_factory_creates_no_auth_streamable_http_client_with_tls_verification() -> None:
    factory = FastMCPDownstreamClientFactory(
        FastMCPDownstreamConnectionFactory("/tmp/test-ca.pem", MemoryCredentialStore(), oauth_enabled=False)
    )
    command = DiscoverDownstreamTools(
        definition=NoAuthConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
        ),
        credential=NoAuthCredentialState(connector_id="weather"),
    )

    transport = shared_http_transport(lambda: factory.create(command))
    assert transport.url == command.definition.endpoint_url
    assert transport.verify == "/tmp/test-ca.pem"
    assert transport.auth is None
    assert transport.headers == {}


@pytest.mark.asyncio
async def test_factory_creates_oauth_client_with_isolated_auth_and_network_configuration() -> None:
    credentials = MemoryCredentialStore()
    factory = FastMCPDownstreamClientFactory(
        FastMCPDownstreamConnectionFactory(False, credentials, oauth_enabled=True)
    )
    command = DiscoverDownstreamTools(
        definition=OAuthConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
        ),
        credential=OAuthCredentialState(
            connector_id="weather",
            authorization=SecretStr(
                AuthorizationDocument(endpoint_url="https://weather.example/mcp").model_dump_json()
            ),
        ),
    )

    transport = shared_http_transport(lambda: factory.create(command))
    assert transport.url == command.definition.endpoint_url

    assert isinstance(transport.auth, InteractiveConnectorOAuth)
    assert transport.auth.storage.connector_id == "weather"
    assert transport.headers == {}
    assert transport.verify is False
    assert transport.httpx_client_factory is not None
    async with transport.httpx_client_factory(follow_redirects=True) as http_client:
        assert http_client.follow_redirects is False
        assert http_client.timeout == httpx2.Timeout(30.0, read=300.0)
    assert credentials.reads == credentials.writes == 0


def test_factory_uses_only_connector_owned_static_bearer_token() -> None:
    factory = FastMCPDownstreamClientFactory(FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False))
    command = DiscoverDownstreamTools(
        definition=StaticBearerConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
        ),
        credential=StaticBearerCredentialState(
            connector_id="weather",
            bearer_token="connector-secret",
        ),
    )

    transport = shared_http_transport(lambda: factory.create(command))
    assert transport.url == command.definition.endpoint_url
    assert transport.auth is None
    assert transport.headers == {"Authorization": "Bearer connector-secret"}


def test_factory_sends_basic_token_without_transformation() -> None:
    factory = FastMCPDownstreamClientFactory(FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False))
    command = DiscoverDownstreamTools(
        definition=StaticBearerConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
            header_type="basic",
        ),
        credential=StaticBearerCredentialState(
            connector_id="weather",
            bearer_token="already-encoded",
        ),
    )

    transport = shared_http_transport(lambda: factory.create(command))
    assert transport.url == command.definition.endpoint_url
    assert transport.headers == {"Authorization": "Basic already-encoded"}


def test_factory_rejects_definition_credential_authentication_mismatch() -> None:
    factory = FastMCPDownstreamClientFactory(FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False))
    command = DiscoverDownstreamTools(
        definition=NoAuthConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
        ),
        credential=StaticBearerCredentialState(
            connector_id="weather",
            bearer_token="connector-secret",
        ),
    )

    with pytest.raises(
        ValueError,
        match="connector authentication configuration does not match credential",
    ):
        factory.create(command)


def test_factory_sends_custom_token_unchanged() -> None:
    factory = FastMCPDownstreamClientFactory(FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False))
    command = DiscoverDownstreamTools(
        definition=StaticBearerConnectorDefinition(
            connector_id="weather",
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
            header_type="custom",
            custom_header_name="X-Api-Key",
        ),
        credential=StaticBearerCredentialState(
            connector_id="weather",
            bearer_token="connector-secret",
        ),
    )

    transport = shared_http_transport(lambda: factory.create(command))
    assert transport.url == command.definition.endpoint_url
    assert transport.headers == {"X-Api-Key": "connector-secret"}
