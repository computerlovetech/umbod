from tests.umbod.core.connectors.downstream_mcp.adapters.credential_fakes import MemoryCredentialStore

import asyncio
from asyncio import CancelledError
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Never, cast

from .client_fakes import shared_http_transport

import httpx2
import pytest
from umbod.infrastructure.mcp.client.client import FastMcpClient
from pydantic import SecretStr

from umbod.core.connectors.downstream_mcp.connection import (
    DownstreamMcpConnectionConfiguration,
    NoAuthConnectionConfiguration,
    OAuthConnectionConfiguration,
    StaticBearerConnectionConfiguration,
)
from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryDeadlineEvidence,
    DiscoveryExceptionEvidence,
    DiscoveryFailureEvidence,
    DiscoveryHttpResponseEvidence,
    ProbeFailureCode,
)
from umbod.core.connectors.downstream_mcp.oauth.provider import OAuthTokenResponseFailure
from umbod.core.connectors.downstream_mcp.probe import ProbeCapabilities, ProbeFailed
from umbod.infrastructure.mcp.client.shared_connection import (
    FastMCPConnectionStrategy,
    FastMCPDownstreamConnectionFactory,
)
from umbod.infrastructure.mcp.client.shared_probe import FastMCPDownstreamConnection


class ProbeClient:
    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.server_capabilities = SimpleNamespace(tools=None, prompts=None, resources=None)
        self.server_info = None

    async def __aenter__(self) -> "ProbeClient":
        if self.error is not None:
            raise self.error
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class ProbeStrategy:
    def __init__(
        self, configuration: DownstreamMcpConnectionConfiguration, error: Exception | None
    ) -> None:
        self.configuration = configuration
        self.error = error

    def create_client(self, *, probe: bool) -> FastMcpClient:
        return cast(FastMcpClient, ProbeClient(self.error))

    def export_authorization(self) -> SecretStr | None:
        return None


class ProbeFactory:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.configurations: list[DownstreamMcpConnectionConfiguration] = []

    def create(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> FastMCPConnectionStrategy:
        self.configurations.append(configuration)
        error = self.error if len(self.configurations) == 1 else None
        return ProbeStrategy(configuration, error)


class FailingSetupFactory:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def create(self, configuration: DownstreamMcpConnectionConfiguration) -> Never:
        raise self.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("oauth_enabled", "authorization", "expected_code", "exception_type"),
    [
        (False, "private-oauth-data", "oauth_disabled", "DownstreamConnectorValidationError"),
        (True, "private-oauth-data", "invalid_mcp_protocol", "ValidationError"),
        (True, '{"endpoint_url":"https://other.example/private-oauth-data"}', "auth_rejected", "SignInRequired"),
    ],
    ids=["oauth-disabled", "malformed-authorization", "mismatched-endpoint"],
)
async def test_probe_reports_sanitized_connection_setup_failure(
    oauth_enabled: bool, authorization: str, expected_code: ProbeFailureCode, exception_type: str,
) -> None:
    factory = FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=oauth_enabled)
    probe = FastMCPDownstreamConnection(1, factory)

    failure = await probe.probe(OAuthConnectionConfiguration(
        endpoint_url="https://tools.example/mcp",
        connector_id="one",
        authorization=SecretStr(authorization),
        persist_refresh=False,
    ))

    assert isinstance(failure, ProbeFailed)
    assert failure.model_dump() == {"status": "failed", "code": expected_code}
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.evidence.reason == expected_code
    assert failure.evidence.stage == "connection_setup"
    (exception,) = failure.evidence.details
    assert isinstance(exception, DiscoveryExceptionEvidence)
    assert exception.exception_type == exception_type
    assert "private-oauth-data" not in failure.evidence.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RuntimeError, CancelledError])
async def test_probe_propagates_unclassified_setup_failure(error_type: type[BaseException]) -> None:
    error = error_type("connection setup interrupted")
    probe = FastMCPDownstreamConnection(1, FailingSetupFactory(error))

    with pytest.raises(error_type) as raised:
        await probe.probe(NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp"))

    assert raised.value is error


def redirect_factory(endpoint: str, location: str) -> ProbeFactory:
    request = httpx2.Request("POST", endpoint)
    response = httpx2.Response(307, headers={"location": location}, request=request)
    return ProbeFactory(
        httpx2.HTTPStatusError("redirect", request=request, response=response)
    )


@pytest.mark.asyncio
async def test_redirect_never_forwards_a_static_credential_even_to_the_same_origin() -> None:
    endpoint = "https://example.com/mcp"
    factory = redirect_factory(endpoint, endpoint + "/")
    result = await FastMCPDownstreamConnection(1, factory).probe(StaticBearerConnectionConfiguration(
        endpoint_url=endpoint, bearer_token=SecretStr("sentinel"), header_type="custom", custom_header_name="X-Key",
    ))
    assert isinstance(result, ProbeFailed)
    assert result.code == "unsafe_redirect"
    assert len(factory.configurations) == 1


@pytest.mark.asyncio
async def test_safe_redirect_accepts_same_origin_https_trailing_slash() -> None:
    factory = redirect_factory("https://example.com/mcp", "https://example.com/mcp/")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeCapabilities)
    assert str(result.endpoint_url) == "https://example.com/mcp/"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp", "https://example.com/mcp/"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_rejects_cross_origin_before_retry() -> None:
    factory = redirect_factory("https://example.com/mcp", "https://other.example/mcp/")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeFailed)
    assert result.code == "unsafe_redirect"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_accepts_same_origin_loopback_http() -> None:
    factory = redirect_factory("http://localhost:8000/mcp", "http://localhost:8000/mcp/")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="http://localhost:8000/mcp")
    )

    assert isinstance(result, ProbeCapabilities)
    assert str(result.endpoint_url) == "http://localhost:8000/mcp/"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "http://localhost:8000/mcp", "http://localhost:8000/mcp/"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_rejects_malformed_location_port() -> None:
    factory = redirect_factory("https://example.com/mcp", "https://example.com:invalid/mcp/")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeFailed)
    assert result.code == "unsafe_redirect"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_rewrites_proxy_trailing_slash_downgrade_to_https() -> None:
    factory = redirect_factory("https://example.com/mcp", "http://example.com/mcp/")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeCapabilities)
    assert str(result.endpoint_url) == "https://example.com/mcp/"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp", "https://example.com/mcp/"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_rejects_genuine_https_downgrade() -> None:
    factory = redirect_factory("https://example.com/mcp", "http://example.com/other")
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeFailed)
    assert result.code == "unsafe_redirect"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp"
    ]


@pytest.mark.asyncio
async def test_safe_redirect_rejects_proxy_rewrite_when_query_changes() -> None:
    factory = redirect_factory(
        "https://example.com/mcp?page=1", "http://example.com/mcp/?page=2"
    )
    result = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp?page=1")
    )

    assert isinstance(result, ProbeFailed)
    assert result.code == "unsafe_redirect"
    assert [str(item.endpoint_url) for item in factory.configurations] == [
        "https://example.com/mcp?page=1"
    ]


@pytest.mark.asyncio
async def test_exception_classification_terminates_for_cyclic_exception_chain() -> None:
    outer_error = RuntimeError("outer")
    transport_error = httpx2.ConnectError("connection failed")
    outer_error.__cause__ = transport_error
    transport_error.__context__ = outer_error
    connection = FastMCPDownstreamConnection(1, ProbeFactory(outer_error))

    result = await connection.probe(
        NoAuthConnectionConfiguration(endpoint_url="https://example.com/mcp")
    )

    assert isinstance(result, ProbeFailed)
    assert result.code == "unreachable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (401, "auth_rejected", "auth_rejected"),
        (403, "auth_rejected", "auth_rejected"),
        (503, "unreachable", "downstream_http_error"),
    ],
)
async def test_shared_transport_keeps_rejected_http_status_without_retrying(
    status: int, code: ProbeFailureCode, reason: str,
) -> None:
    requests: list[bytes] = []
    secret = "private-response-body"

    async def reject(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with asyncio.timeout(3):
            headers = await reader.readuntil(b"\r\n\r\n")
            requests.append(headers.splitlines()[0])
            body = f'{{"error":"{secret}"}}'.encode()
            writer.write(
                f"HTTP/1.1 {status} Rejected\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

    factory = FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False)
    async with await asyncio.start_server(reject, "127.0.0.1", 0) as server:
        endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
        failure = await FastMCPDownstreamConnection(3, factory).probe(
            NoAuthConnectionConfiguration(endpoint_url=endpoint)
        )

    assert isinstance(failure, ProbeFailed)
    assert requests == [b"POST /mcp HTTP/1.1"]
    assert failure.code == code
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.evidence.reason == reason
    assert DiscoveryHttpResponseEvidence(status_code=status) in failure.evidence.details
    assert secret not in failure.evidence.model_dump_json()


@pytest.mark.asyncio
async def test_probe_transport_extends_httpx_default_read_timeout() -> None:
    strategy = FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False).create(
        NoAuthConnectionConfiguration(endpoint_url="http://127.0.0.1:8000/mcp")
    )
    transport = shared_http_transport(lambda: strategy.create_client(probe=False))
    assert transport.httpx_client_factory is not None

    async with transport.httpx_client_factory() as client:
        assert client.timeout == httpx2.Timeout(30.0, read=300.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline, succeeds", [(2.0, True), (0.1, False)])
async def test_catalog_respects_probe_deadline(deadline: float, succeeds: bool) -> None:
    import socket

    import uvicorn
    from fastmcp import FastMCP
    from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
    from mcp.types import ListToolsRequest
    from fastmcp.tools import Tool

    class SlowCatalog(Middleware):
        async def on_list_tools(
            self,
            context: MiddlewareContext[ListToolsRequest],
            call_next: CallNext[ListToolsRequest, Sequence[Tool]],
        ) -> Sequence[Tool]:
            await asyncio.sleep(0.3)
            return await call_next(context)

    fixture = FastMCP("slow-catalog", middleware=[SlowCatalog()])

    @fixture.tool
    def echo(text: str) -> str:
        return text

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        server = uvicorn.Server(uvicorn.Config(fixture.http_app(path="/mcp"), log_level="error"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                    await asyncio.sleep(0.01)
            probe = FastMCPDownstreamConnection(deadline, FastMCPDownstreamConnectionFactory(True, MemoryCredentialStore(), oauth_enabled=False))
            result = await probe.probe(NoAuthConnectionConfiguration(endpoint_url=endpoint))
            if succeeds:
                assert isinstance(result, ProbeCapabilities)
                assert [tool.name for tool in result.capabilities.tools] == ["echo"]
            else:
                assert isinstance(result, ProbeFailed)
                assert result.code == "timeout"
                assert isinstance(result.evidence, DiscoveryFailureEvidence)
                assert result.evidence.reason == "timeout"
                assert result.evidence.stage == "list_capabilities"
                assert DiscoveryDeadlineEvidence(timeout_ms=100) in result.evidence.details
                assert any(isinstance(detail, DiscoveryExceptionEvidence) for detail in result.evidence.details)
        finally:
            server.should_exit = True
            await task

@pytest.mark.asyncio
async def test_nested_unauthorized_response_is_not_reported_as_invalid_mcp() -> None:
    response = httpx2.Response(401, request=httpx2.Request("POST", "https://tools.example/mcp"))
    error = httpx2.HTTPStatusError("unauthorized", request=response.request, response=response)

    class UnauthorizedClient:
        async def __aenter__(self) -> "UnauthorizedClient":
            raise ExceptionGroup("transport", [error])

        async def __aexit__(self, *args: object) -> None:
            return None

    class UnauthorizedConnection:
        def __init__(self) -> None:
            self.configuration: DownstreamMcpConnectionConfiguration = (
                NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp")
            )

        def create(
            self, configuration: DownstreamMcpConnectionConfiguration
        ) -> FastMCPConnectionStrategy:
            self.configuration = configuration
            return self

        def create_client(self, *, probe: bool) -> FastMcpClient:
            return cast(FastMcpClient, UnauthorizedClient())

        def export_authorization(self) -> SecretStr | None:
            return None

    failure = await FastMCPDownstreamConnection(1, UnauthorizedConnection()).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp")
    )
    assert isinstance(failure, ProbeFailed)
    assert failure.code == "auth_rejected"
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert DiscoveryHttpResponseEvidence(status_code=401) in failure.evidence.details


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected_code"),
    [(503, "unreachable"), (500, "invalid_mcp_protocol"), (429, "invalid_mcp_protocol")],
)
async def test_downstream_http_failure_records_status_without_downstream_secrets(
    status_code: int, expected_code: ProbeFailureCode,
) -> None:
    secret = "downstream-probe-secret"
    endpoint = f"https://tools.example/mcp?token={secret}"
    response = httpx2.Response(status_code, request=httpx2.Request("POST", endpoint), text=secret)
    error = httpx2.HTTPStatusError(secret, request=response.request, response=response)
    factory = ProbeFactory(ExceptionGroup(secret, [error]))

    failure = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url=endpoint)
    )

    assert isinstance(failure, ProbeFailed)
    assert len(factory.configurations) == 1
    assert failure.code == expected_code
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.evidence.reason == "downstream_http_error"
    assert failure.evidence.stage == "initialize"
    assert DiscoveryHttpResponseEvidence(status_code=status_code) in failure.evidence.details
    exception = next(item for item in failure.evidence.details if isinstance(item, DiscoveryExceptionEvidence))
    assert "HTTPStatusError" in exception.stacktrace
    assert secret not in failure.evidence.model_dump_json()
    assert failure.model_dump() == {"status": "failed", "code": expected_code}


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_seconds", (1.0, float("inf")))
async def test_unexpected_error_is_distinct_from_protocol_failure_in_diagnostics(timeout_seconds: float) -> None:
    factory = ProbeFactory(RuntimeError("private implementation details"))

    failure = await FastMCPDownstreamConnection(timeout_seconds, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp")
    )

    assert isinstance(failure, ProbeFailed)
    assert failure.code == "invalid_mcp_protocol"
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.evidence.reason == "unexpected_failure"
    exception = next(item for item in failure.evidence.details if isinstance(item, DiscoveryExceptionEvidence))
    assert exception.exception_type == "RuntimeError"
    assert "private implementation details" not in exception.stacktrace
    assert (DiscoveryDeadlineEvidence(timeout_ms=1000) in failure.evidence.details) is (timeout_seconds == 1.0)


@pytest.mark.asyncio
async def test_oauth_token_failure_keeps_safe_status_without_changing_auth_classification() -> None:
    factory = ProbeFactory(OAuthTokenResponseFailure("token exchange failed", 400))

    failure = await FastMCPDownstreamConnection(1, factory).probe(
        NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp")
    )

    assert isinstance(failure, ProbeFailed)
    assert failure.code == "auth_rejected"
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.evidence.reason == "auth_rejected"
    assert DiscoveryHttpResponseEvidence(status_code=400) in failure.evidence.details


class FailingCatalogClient(ProbeClient):
    def __init__(self) -> None:
        super().__init__(None)
        self.server_capabilities.tools = True

    async def list_tools(self) -> Never:
        self._raise_http_error(503)

    async def __aexit__(self, *args: object) -> None:
        self._raise_http_error(429)

    @staticmethod
    def _raise_http_error(status_code: int) -> Never:
        request = httpx2.Request("POST", "https://tools.example/mcp")
        response = httpx2.Response(status_code, request=request)
        raise httpx2.HTTPStatusError("private response", request=request, response=response)


class FailingCatalogFactory(ProbeStrategy):
    def create(self, configuration: DownstreamMcpConnectionConfiguration) -> FastMCPConnectionStrategy:
        self.configuration = configuration
        return self

    def create_client(self, *, probe: bool) -> FastMcpClient:
        return cast(FastMcpClient, FailingCatalogClient())


@pytest.mark.asyncio
async def test_probe_preserves_original_listing_failure_if_cleanup_also_fails() -> None:
    configuration = NoAuthConnectionConfiguration(endpoint_url="https://tools.example/mcp")
    probe = FastMCPDownstreamConnection(1, FailingCatalogFactory(configuration, None))

    failure = await probe.probe(configuration)

    assert isinstance(failure, ProbeFailed)
    assert isinstance(failure.evidence, DiscoveryFailureEvidence)
    assert failure.code == "unreachable"
    assert failure.evidence.reason == "downstream_http_error"
    assert failure.evidence.stage == "list_capabilities"
    assert DiscoveryHttpResponseEvidence(status_code=503) in failure.evidence.details
    assert DiscoveryHttpResponseEvidence(status_code=429) not in failure.evidence.details
    exception = next(item for item in failure.evidence.details if isinstance(item, DiscoveryExceptionEvidence))
    assert "in list_tools" in exception.stacktrace
    assert "in __aexit__" not in exception.stacktrace
