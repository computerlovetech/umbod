import gzip

import httpx2
import pytest

from tests.umbod.core.connectors.downstream_mcp.adapters.test_oauth_service import (
    MemoryHost,
)
from umbod.infrastructure.mcp_oauth import create_oauth_service


@pytest.mark.asyncio
async def test_composed_discovery_uses_fresh_httpx2_clients_and_ignores_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[httpx2.AsyncClient] = []
    requested: list[str] = []
    endpoint = "https://tools.example/mcp"
    metadata_url = "https://tools.example/.well-known/oauth-protected-resource/mcp"

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.extensions["timeout"] == dict.fromkeys(
            ("connect", "read", "write", "pool"), 8
        )
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        address = str(request.url)
        requested.append(address)
        if address == endpoint:
            return httpx2.Response(
                302,
                headers={
                    "Location": "https://tools.example/redirect-target",
                    "Set-Cookie": "session=ignored; Path=/",
                },
            )
        if address == metadata_url:
            return httpx2.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                content=gzip.compress(
                    b'{"resource":"https://tools.example/mcp",'
                    b'"authorization_servers":["https://tools.example"],'
                    b'"scopes_supported":["read"]}'
                ),
            )
        return httpx2.Response(404)

    class MockTransportClient(httpx2.AsyncClient):
        def __init__(
            self,
            *,
            base_url: str,
            trust_env: bool,
            follow_redirects: bool,
            timeout: httpx2.Timeout,
            limits: httpx2.Limits,
        ) -> None:
            assert base_url == ""
            assert trust_env is True
            assert follow_redirects is False
            assert limits == httpx2.Limits(
                max_connections=100, max_keepalive_connections=20
            )
            super().__init__(
                base_url=base_url,
                trust_env=trust_env,
                follow_redirects=follow_redirects,
                timeout=timeout,
                limits=limits,
                transport=httpx2.MockTransport(handle),
            )
            clients.append(self)

    monkeypatch.setattr(httpx2, "AsyncClient", MockTransportClient)
    service = create_oauth_service(MemoryHost())
    try:
        for count in (1, 2):
            preview = await service.discover("fixture")
            assert preview["registration"] == "unknown"
            assert preview["canonical_endpoint"] == endpoint
            assert preview["available_scopes"] == ["read"]
            assert len(clients) == count
            assert all(client.is_closed for client in clients)
        expected = [
            endpoint,
            metadata_url,
            "https://tools.example/.well-known/oauth-authorization-server",
            "https://tools.example/.well-known/openid-configuration",
        ]
        assert requested == expected * 2
    finally:
        await service.close()
