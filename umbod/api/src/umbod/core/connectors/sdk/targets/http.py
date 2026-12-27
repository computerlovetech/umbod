from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse
from umbod_sdk.connectors.api.http_scope import HttpInvocation
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetRef

from ..contracts import SdkManifest
from .bindings import TargetCall
from .registry import TargetKind, TargetRegistration


type HttpDispatch = Callable[[object], Awaitable[dict[str, object]]]


@dataclass(frozen=True)
class HttpTargetInvocation:
    manifest: SdkManifest
    binding: HttpBinding


HTTP: TargetKind[HttpTargetInvocation, HttpDispatch] = TargetKind(HTTP_DECLARATIONS.kind, HttpTargetInvocation)


@dataclass(frozen=True, slots=True)
class HttpBinding:
    approved_targets: frozenset[str]
    transport: HttpTransport = field(repr=False)
    origins: Mapping[str, str] = field(repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "origins", MappingProxyType(dict(self.origins)))

    def __call__(self, manifest: SdkManifest) -> TargetCall[HttpTargetInvocation, HttpDispatch]:
        return TargetCall(HTTP, HttpTargetInvocation(manifest, self))


class _DeniedTransport:
    async def send(self, request: HttpRequest) -> RawHttpResponse:
        del request
        raise HttpPolicyDenied("Managed SDK tools have no HTTP access")


OFFLINE_HTTP = HttpBinding(frozenset(), _DeniedTransport(), {})


class _TargetScopedTransport:
    def __init__(self, binding: HttpBinding) -> None:
        self._approved = frozenset(TargetRef(HTTP.kind_id, target_id) for target_id in binding.approved_targets)
        self._transport = binding.transport

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        if TargetRef(HTTP.kind_id, request.target) not in self._approved:
            raise HttpPolicyDenied("SDK HTTP target is not approved")
        return await self._transport.send(request)


@dataclass(frozen=True, slots=True)
class _HttpTargetStrategy:
    max_calls: int

    @asynccontextmanager
    async def open(self, target: HttpTargetInvocation) -> AsyncIterator[HttpDispatch]:
        manifest = target.manifest
        boundary = HttpRequestBoundary(
            targets=manifest["http_targets"],
            transport=_TargetScopedTransport(target.binding),
            **({"operations": manifest["http_operations"]} if "http_operations" in manifest else {}),
        )
        async with HttpInvocation(boundary) as invocation:
            remaining_calls = self.max_calls

            async def dispatch(request: object) -> dict[str, object]:
                nonlocal remaining_calls
                if remaining_calls == 0:
                    return {"error": "limit_exceeded"}
                remaining_calls -= 1
                if target.binding is OFFLINE_HTTP:
                    return {"error": "policy_denied"}
                return await invocation.dispatch(request)

            yield dispatch


def http_target(max_calls: int) -> TargetRegistration[HttpTargetInvocation, HttpDispatch]:
    if type(max_calls) is not int or max_calls < 0:
        raise ValueError("Invalid SDK HTTP call limit")
    return TargetRegistration(HTTP, _HttpTargetStrategy(max_calls))
