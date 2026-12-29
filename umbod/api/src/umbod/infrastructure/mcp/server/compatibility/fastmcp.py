from dataclasses import dataclass

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp_types import DiscoverResult, InitializeResult
from starlette.requests import Request

from .composition import ServerCompatibility
from .routing import Eligibility


@dataclass(frozen=True)
class DiscoveryAliases:
    compatibility: ServerCompatibility
    public_request: Eligibility

    @property
    def keys(self) -> frozenset[str]:
        return self.compatibility.capabilities

    async def __call__(self, ctx: ServerRequestContext[object, Request], call_next: CallNext) -> HandlerResult:
        result = await call_next(ctx)
        if ctx.method not in {"initialize", "server/discover"} or not self.public_request(ctx):
            return result
        decision = self.compatibility.resolve(ctx)
        keys = self.keys if decision.allows_events_alias else self.keys - {"events"}
        if not keys:
            return result
        if isinstance(result, (InitializeResult, DiscoverResult)):
            result = result.model_dump(by_alias=True, exclude_none=True, mode="json")
        if not isinstance(result, dict) or not isinstance(capabilities := result.get("capabilities"), dict):
            return result
        aliases = {key: {} for key in keys}
        return {**result, "capabilities": {**aliases, **capabilities}}
