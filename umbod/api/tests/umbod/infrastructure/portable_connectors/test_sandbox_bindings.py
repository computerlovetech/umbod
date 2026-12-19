from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from pydantic_monty import AsyncMonty
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse
from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.connectors.portable import PortableConnectorRuntime, PortableExecutionError, PortableExecutionLimits, PortableManifest
from umbod.core.connectors.portable.targets import (
    HttpBinding, InvocationBindings, TargetCall, TargetKind, TargetRegistration, TargetRegistry, http_target,
)
from umbod.infrastructure.portable_connectors import MontyPortableSandbox, portable_sdk_mount
from umbod.infrastructure.portable_connectors.bindings import HTTP_BINDING, PORTABLE_BINDINGS, MontyBinding, MontyBindings


@dataclass(frozen=True)
class _Lookup:
    label: str


type _Resolve = Callable[[int], str]


class _Strategy:
    @asynccontextmanager
    async def open(self, invocation: _Lookup) -> AsyncIterator[_Resolve]:
        def resolve(index: int) -> str:
            return f"{invocation.label}:{index}"

        yield resolve


async def _lookup(resolve: _Resolve, request: object) -> str:
    if type(request) is not int:
        return "invalid"
    return resolve(request)


_FIRST: TargetKind[_Lookup, _Resolve] = TargetKind(TargetKindId("first"), _Lookup)
_SECOND: TargetKind[_Lookup, _Resolve] = TargetKind(TargetKindId("second"), _Lookup)
_BINDING = MontyBinding(_FIRST, "first_binding", _lookup)
_OTHER = MontyBinding(_SECOND, "second_binding", _lookup)
_REGISTRY = TargetRegistry(TargetRegistration(_FIRST, _Strategy()), TargetRegistration(_SECOND, _Strategy()))


@pytest.mark.asyncio
async def test_runtime_composes_http_and_lookup_in_one_verified_tool_invocation() -> None:
    source = Path(__file__).with_name("fixtures").joinpath("issue_tracker.py").read_text()
    source = (
        "from first_binding import dispatch as lookup\n"
        "assert (await lookup(0)) == {'error': 'invocation_closed'}\n"
    ) + source.replace(
        'path=["projects", configuration["project"], "issues"]',
        'path=["projects", (await lookup(7)).replace(":", "-"), "issues"]',
    )

    class Transport:
        async def send(self, request: HttpRequest) -> RawHttpResponse:
            assert request.path == ("projects", "issue_tracker-7", "issues")
            return RawHttpResponse(200, b"[42]")

    def lookup(manifest: PortableManifest) -> TargetCall[_Lookup, _Resolve]:
        return TargetCall(_FIRST, _Lookup(manifest["connector_id"]))

    registry = TargetRegistry(http_target(max_calls=1), TargetRegistration(_FIRST, _Strategy()))
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=1) as pool:
            sandbox = MontyPortableSandbox(pool, mount, MontyBindings(HTTP_BINDING, _BINDING))
            runtime = PortableConnectorRuntime(sandbox, PortableExecutionLimits(5), registry)
            prepared = await runtime.prepare(source)
            result = await runtime.invoke_tool(
                prepared, "read", {"project": "unused"}, {}, lookup, HttpBinding(frozenset({"tracker"}), Transport()),
            )
    assert result == {"status": 200, "body": {"kind": "json", "value": [42]}}


@pytest.mark.asyncio
async def test_monty_routes_distinct_host_bindings_only_during_invocation() -> None:
    source = Path(__file__).with_name("fixtures").joinpath("greeting.py").read_text()
    source = (
        "from first_binding import dispatch as first\n"
        "from second_binding import dispatch as second\n"
        "assert (await first(0)) == {'error': 'invocation_closed'}\n"
        "assert (await second(0)) == {'error': 'invocation_closed'}\n"
    ) + source.replace(
        'return configuration["prefix"] + ", " + name',
        'return (await first(1)) + "/" + (await second(2))',
    )
    bindings = InvocationBindings(TargetCall(_FIRST, _Lookup("left")), TargetCall(_SECOND, _Lookup("right")))
    modules = MontyBindings(HTTP_BINDING, _BINDING, _OTHER)
    captured = bindings.sandbox.callback(_FIRST, _lookup)
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=1) as pool:
            sandbox = MontyPortableSandbox(pool, mount, modules)
            async with sandbox.open(source, bindings.sandbox) as session:
                await session.manifest()
                async with bindings.activate(_REGISTRY):
                    result = await session.run("tool:greet", {"configuration": {"prefix": "hi"}, "name": "Ada"})
                    assert result == "left:1/right:2"
                assert await captured(1) == {"error": "invocation_closed"}
    with pytest.raises(PortableExecutionError, match="cannot be activated"):
        async with bindings.activate(_REGISTRY):
            pytest.fail("Reactivated a completed invocation")


@pytest.mark.asyncio
async def test_partial_activation_and_handler_failure_leave_no_live_callbacks() -> None:
    calls = (TargetCall(_FIRST, _Lookup("left")), TargetCall(_SECOND, _Lookup("right")))
    partial = InvocationBindings(*calls)
    with pytest.raises(PortableExecutionError, match="Unsupported portable target invocation"):
        async with partial.activate(TargetRegistry(TargetRegistration(_FIRST, _Strategy()))):
            pytest.fail("Activated an incomplete set of targets")
    assert await partial.sandbox.callback(_FIRST, _lookup)(1) == {"error": "invocation_closed"}

    bindings = InvocationBindings(*calls)
    callback = bindings.sandbox.callback(_FIRST, _lookup)

    async def fail_handler() -> None:
        async with bindings.activate(_REGISTRY):
            assert await callback(1) == "left:1"
            raise PortableExecutionError("handler failed")

    with pytest.raises(PortableExecutionError, match="handler failed"):
        await fail_handler()
    assert await callback(1) == {"error": "invocation_closed"}


def test_binding_registrations_reject_duplicates_unknown_kinds_and_impostors() -> None:
    with pytest.raises(ValueError, match="Duplicate Monty target kind"):
        MontyBindings(_BINDING, replace(_BINDING, module="alias"))
    with pytest.raises(ValueError, match="Duplicate Monty binding module"):
        MontyBindings(_BINDING, replace(_OTHER, module=_BINDING.module))
    call = TargetCall(_FIRST, _Lookup("left"))
    with pytest.raises(PortableExecutionError, match="Duplicate sandbox target"):
        InvocationBindings(call, call)
    with pytest.raises(PortableExecutionError, match="Unsupported sandbox target"):
        PORTABLE_BINDINGS.modules(InvocationBindings(call).sandbox)
    forged = TargetCall(replace(_FIRST), _Lookup("impostor"))
    with pytest.raises(PortableExecutionError, match="Unsupported sandbox target"):
        MontyBindings(_BINDING).modules(InvocationBindings(forged).sandbox)
