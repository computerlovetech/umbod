from tests.umbod.core.connectors.downstream_mcp.adapters.credential_fakes import MemoryCredentialStore

import pytest
from pydantic import SecretStr

from umbod.config import OperatorSettings, build_app_config
from .client_fakes import shared_http_transport

from umbod.infrastructure.mcp.client.shared_connection import (
    FastMCPDownstreamConnectionFactory,
)
from umbod.infrastructure import (
    DownstreamMcpConnections,
    create_downstream_mcp_connections,
)
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth import ConnectorOAuth
from umbod.core.connectors.downstream_mcp.adapters.settings import (
    downstream_mcp_infrastructure_settings_from_app_config,
)
from umbod.core.connectors.downstream_mcp.connection import (
    NoAuthConnectionConfiguration,
    OAuthConnectionConfiguration,
    StaticBearerConnectionConfiguration,
)
from umbod.core.connectors.downstream_mcp.models import (
    OAuthConnectorDefinition,
    OAuthCredentialState,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoverDownstreamTools,
    DownstreamConnectorValidationError,
)
from umbod.rest.connectors.downstream_mcp.errors import present_downstream_mcp_error


def connections(enabled: bool = False) -> DownstreamMcpConnections:
    config = build_app_config(
        OperatorSettings(_env_file=None, mcp_downstream_oauth_enabled=enabled)
    )
    return create_downstream_mcp_connections(
        downstream_mcp_infrastructure_settings_from_app_config(config), MemoryCredentialStore()
    )


def definition() -> OAuthConnectorDefinition:
    return OAuthConnectorDefinition(
        connector_id="one",
        display_name="OAuth",
        endpoint_url="https://tools.example/mcp",
        tool_name_prefix="oauth",
        capability_description="Test",
        public_path="/mcp/proxies/one",
    )


def credential() -> OAuthCredentialState:
    return OAuthCredentialState(
        connector_id="one", authorization=SecretStr("must-not-be-read")
    )


@pytest.mark.asyncio
async def test_disabled_blocks_probe_runtime_and_background_discovery() -> None:
    bundle = connections()
    command = DiscoverDownstreamTools(definition=definition(), credential=credential())
    with pytest.raises(DownstreamConnectorValidationError) as error:
        bundle.client_factory.create(command)
    assert error.value.code == "oauth_disabled"
    response = present_downstream_mcp_error(error.value)
    assert response.status_code == 403
    assert response.detail["code"] == "oauth_disabled"
    configuration = OAuthConnectionConfiguration(
        endpoint_url=definition().endpoint_url,
        connector_id="one",
        authorization=credential().authorization,
    )
    probe = await bundle.connection.probe(configuration)
    assert probe.code == "oauth_disabled"
    discovery = await bundle.discovery.discover(command)
    assert discovery.reason == "oauth_disabled"


@pytest.mark.parametrize(
    "configuration",
    [
        NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp"),
        StaticBearerConnectionConfiguration(
            endpoint_url="https://tools.example/mcp", bearer_token=SecretStr("test")
        ),
    ],
)
def test_disabled_still_constructs_non_oauth_clients(
    configuration: NoAuthConnectionConfiguration | StaticBearerConnectionConfiguration,
) -> None:
    strategy = FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False).create(configuration)
    transport = shared_http_transport(lambda: strategy.create_client(probe=False))
    assert transport.auth is None
    if configuration.connection_type == "static_bearer":
        assert transport.headers["Authorization"] == "Bearer test"


def test_enabled_wires_oauth_into_validation_and_runtime() -> None:
    bundle = connections(True)
    authorization = SecretStr('{"endpoint_url":"https://tools.example/mcp"}')
    configuration = OAuthConnectionConfiguration(
        endpoint_url=definition().endpoint_url,
        connector_id="one",
        authorization=authorization,
    )
    strategy = bundle.connection.connection_factory.create(configuration)
    validation = shared_http_transport(lambda: strategy.create_client(probe=False))
    assert isinstance(validation.auth, ConnectorOAuth)
    command = DiscoverDownstreamTools(
        definition=definition(),
        credential=OAuthCredentialState(connector_id="one", authorization=authorization),
    )
    runtime = shared_http_transport(lambda: bundle.client_factory.create(command))
    assert isinstance(runtime.auth, ConnectorOAuth)
