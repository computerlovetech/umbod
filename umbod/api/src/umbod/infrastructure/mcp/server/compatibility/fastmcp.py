from collections.abc import Callable
from dataclasses import dataclass

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp_types import DiscoverResult, InitializeResult
from starlette.requests import Request


@dataclass(frozen=True)
class DiscoveryAliases:
    keys: frozenset[str]
    eligible: Callable[[ServerRequestContext[object, Request]], bool]

    async def __call__(self, ctx: ServerRequestContext[object, Request], call_next: CallNext) -> HandlerResult:
        result = await call_next(ctx)
        if ctx.method not in {"initialize", "server/discover"} or not self.eligible(ctx):
            return result
        if isinstance(result, (InitializeResult, DiscoverResult)):
            result = result.model_dump(by_alias=True, exclude_none=True, mode="json")
        if not isinstance(result, dict) or not isinstance(capabilities := result.get("capabilities"), dict):
            return result
        aliases = {key: {} for key in self.keys}
        return {**result, "capabilities": {**aliases, **capabilities}}
