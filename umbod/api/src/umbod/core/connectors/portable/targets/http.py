from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse
from umbod_sdk.connectors.api.http_scope import HttpInvocation

from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetRef

from ..contracts import PortableHttpAccess, PortableManifest
from .registry import TargetKind, TargetRegistration


type HttpDispatch = Callable[[object], Awaitable[dict[str, object]]]


@dataclass(frozen=True)
class HttpTargetInvocation:
    manifest: PortableManifest
    access: PortableHttpAccess
    transport: HttpTransport
    max_calls: int


HTTP: TargetKind[HttpTargetInvocation, HttpDispatch] = TargetKind(HTTP_DECLARATIONS.kind, HttpTargetInvocation)


class _TargetScopedTransport:
    def __init__(self, access: PortableHttpAccess, transport: HttpTransport) -> None:
        self._approved = frozenset(TargetRef(HTTP.kind_id, target_id) for target_id in access.approved_targets)
        self._transport = transport

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        if TargetRef(HTTP.kind_id, request.target) not in self._approved:
            raise HttpPolicyDenied("Portable HTTP target is not approved")
        return await self._transport.send(request)


class _HttpTargetStrategy:
    @asynccontextmanager
    async def open(self, target: HttpTargetInvocation) -> AsyncIterator[HttpDispatch]:
        manifest = target.manifest
        boundary = HttpRequestBoundary(
            targets=manifest["http_targets"],
            transport=_TargetScopedTransport(target.access, target.transport),
            **({"operations": manifest["http_operations"]} if "http_operations" in manifest else {}),
        )
        async with HttpInvocation(boundary) as invocation:
            remaining_calls = target.max_calls

            async def dispatch(request: object) -> dict[str, object]:
                nonlocal remaining_calls
                if remaining_calls == 0:
                    return {"error": "limit_exceeded"}
                remaining_calls -= 1
                return await invocation.dispatch(request)

            yield dispatch


HTTP_TARGET = TargetRegistration(HTTP, _HttpTargetStrategy())
