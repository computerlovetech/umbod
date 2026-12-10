from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager

from umbod.core.skills.github_app_ports import GitHubAppCredentialsReader
from umbod.infrastructure.http import OutboundHttpClientFactory

from .github import GitHubSkillSourceReader


@asynccontextmanager
async def open_github_skill_reader(
    connections: GitHubAppCredentialsReader,
) -> AsyncIterator[GitHubSkillSourceReader]:
    factory = OutboundHttpClientFactory.hardened(5.0, 5.0, 5.0, 5.0)
    async with aclosing(factory.create()) as client:
        yield GitHubSkillSourceReader(client, connections)
