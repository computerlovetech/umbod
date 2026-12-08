from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager

from umbod.core.skills.ports import SkillSourceReader
from umbod.infrastructure.http import OutboundHttpClientFactory

from .github import PublicGitHubSkillSourceReader


@asynccontextmanager
async def open_public_github_skill_reader() -> AsyncIterator[SkillSourceReader]:
    factory = OutboundHttpClientFactory.hardened(5.0, 5.0, 5.0, 5.0)
    async with aclosing(factory.create()) as client:
        yield PublicGitHubSkillSourceReader(client)
