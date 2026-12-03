from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastmcp import Client
from fastmcp.server.providers.proxy import ProxyPrompt, ProxyResource, ProxyTemplate, ProxyTool
from mcp import types

from .client import FastMcpClient


@dataclass(frozen=True)
class DownstreamMcpProxyClient:
    _session: FastMcpClient


ProxyClientFactory = Callable[[], Awaitable[DownstreamMcpProxyClient]]


def _sdk_client_factory(factory: ProxyClientFactory) -> Callable[[], Awaitable[Client]]:
    async def create() -> Client:
        client = await factory()
        return client._session._client

    return create


def create_proxy_tool(
    factory: ProxyClientFactory, name: str, options: dict[str, Any]
) -> ProxyTool:
    return ProxyTool(client_factory=_sdk_client_factory(factory), name=name, **options)


def create_proxy_prompt(
    factory: ProxyClientFactory, prompt: types.Prompt, component: type[ProxyPrompt]
) -> ProxyPrompt:
    return component.from_mcp_prompt(_sdk_client_factory(factory), prompt)


def create_proxy_resource(
    factory: ProxyClientFactory, resource: types.Resource, component: type[ProxyResource]
) -> ProxyResource:
    return component.from_mcp_resource(_sdk_client_factory(factory), resource)


def create_proxy_template(
    factory: ProxyClientFactory, template: types.ResourceTemplate
) -> ProxyTemplate:
    return ProxyTemplate.from_mcp_template(_sdk_client_factory(factory), template)
