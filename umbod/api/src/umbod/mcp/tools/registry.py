from dataclasses import dataclass
from typing import Protocol

from fastmcp import FastMCP
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers import LocalProvider
from fastmcp.server.providers.base import Provider
from fastmcp.tools import Tool

from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools.registration import McpObservedToolRegistrar


class ToolGateway[T](Protocol):
    def add_gateway_provider(self, provider: T) -> None: ...


@dataclass(frozen=True)
class McpToolRegistry:
    server: FastMCP

    def add_tool(self, tool: Tool) -> Tool:
        return self.server.add_tool(tool)

    def remove_tool(self, name: str) -> None:
        self.server.local_provider.remove_tool(name)

    def observed(self, publisher: McpInvocationPublisher) -> McpObservedToolRegistrar:
        return McpObservedToolRegistrar(self, publisher)

    @staticmethod
    def new_observed_provider(
        publisher: McpInvocationPublisher,
    ) -> tuple[LocalProvider, McpObservedToolRegistrar]:
        provider = LocalProvider()
        return provider, McpObservedToolRegistrar(provider, publisher)

    def mount_gateway[T](self, provider: T, gateway: ToolGateway[T]) -> None:
        gateway.add_gateway_provider(provider)

    def mount(self, provider: Provider, *middleware: Middleware) -> None:
        self.server.add_provider(provider)
        for layer in middleware:
            self.server.add_middleware(layer)
