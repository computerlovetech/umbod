from fastmcp import FastMCP
from fastmcp.server.providers.base import Provider

from umbod.mcp.skills.provider import PublishedSkillCatalogProvider


type ManagedRouteOwner = Provider | None


def external_route_providers(server: FastMCP, managed: ManagedRouteOwner) -> tuple[Provider, ...]:
    return tuple(
        provider for provider in server.providers
        if provider is not managed and type(provider) is not PublishedSkillCatalogProvider
    )
