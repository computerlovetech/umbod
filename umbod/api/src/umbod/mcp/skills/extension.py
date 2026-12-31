from typing import Any

from fastmcp.skills.extension import SkillsExtension
from fastmcp.skills.models import MCPSkill
from mcp.server.context import ServerRequestContext

from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware
from umbod.mcp.skills.provider import PublishedSkillCatalogProvider


class PublishedSkillsExtension(SkillsExtension):
    def __init__(self, provider: PublishedSkillCatalogProvider, callers: McpCallerSnapshotMiddleware) -> None:
        super().__init__(providers=[provider])
        self._callers = callers

    async def _list_entries(self, context: ServerRequestContext[Any, Any]) -> list[MCPSkill]:
        async with self._callers.skills_scope(context, "skills/list"):
            return await super()._list_entries(context)

    async def _get_entry(self, uri: str, context: ServerRequestContext[Any, Any]) -> MCPSkill | None:
        async with self._callers.skills_scope(context, "skills/get"):
            return await super()._get_entry(uri, context)
