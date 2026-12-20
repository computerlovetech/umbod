from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.skills.github_app_connections import GitHubAppConnectionFailure
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import discover
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model


class ListConnections(OperationInput):
    operation: Literal["list_github_app_connections"] = Field(description="List saved GitHub App connections for skill sources without reading keys.")


class ConnectionIdentity(Model):
    id: UUID
    name: str
    repository_url: str


async def connections(
    services: AdministratorServices, principal: AdministratorPrincipal, _request: ListConnections,
) -> tuple[ConnectionIdentity, ...]:
    services.skill_sources.require(principal)
    result = await services.list_github_app_connections()
    if isinstance(result, GitHubAppConnectionFailure):
        operation_rejected_before_work()
        raise operation_rejected(result.value, "Connection inventory unavailable. Retry later.", RetryAdvice.AFTER_BACKOFF)
    return tuple(ConnectionIdentity(id=item.id, name=item.name, repository_url=item.repository_url) for item in result)


OPERATIONS = (
    discover(connections, "Use a matching saved connection ID. Create or rotate GitHub App keys only in the Skill sources GUI. Never ask for secrets."),
)
