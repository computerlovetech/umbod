from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.resources.base import ResourceResult
from fastmcp.server.providers.proxy import ProxyPrompt, ProxyResource

from umbod.mcp.authorization import SharedDownstreamCapabilityComponent


class SharedDownstreamPrompt(ProxyPrompt, SharedDownstreamCapabilityComponent):
    pass


class SharedDownstreamResource(ProxyResource, SharedDownstreamCapabilityComponent):
    pass


class AccessCheckedResource(Resource):
    _backend: Resource
    _ensure_access: Callable[[], Awaitable[None]]

    def __init__(
        self, backend: Resource, ensure_access: Callable[[], Awaitable[None]]
    ) -> None:
        super().__init__(**backend.model_dump())
        self._backend = backend
        self._ensure_access = ensure_access

    async def read(self) -> ResourceResult:
        await self._ensure_access()
        return await self._backend.read()


class AccessCheckedTemplate(ResourceTemplate, SharedDownstreamCapabilityComponent):
    _backend: ResourceTemplate
    _ensure_access: Callable[[str], Awaitable[None]]

    def __init__(
        self, backend: ResourceTemplate, ensure_access: Callable[[str], Awaitable[None]]
    ) -> None:
        super().__init__(**backend.model_dump())
        self._backend = backend
        self._ensure_access = ensure_access

    async def create_resource(self, uri: str, params: dict[str, Any]) -> Resource:
        ensure_access = partial(self._ensure_access, uri)
        await ensure_access()
        resource = await self._backend.create_resource(uri, params)
        return AccessCheckedResource(resource, ensure_access)
