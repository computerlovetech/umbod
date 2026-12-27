from asyncio import CancelledError, Event, create_task, gather, wait_for
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from pydantic_monty import AsyncMonty

from umbod.core.connectors.sdk import (
    SdkConnectorRuntime, SdkExecutionError, SdkExecutionLimits, SdkToolResult,
)
from umbod.core.connectors.sdk.source import ConnectorSource, make_source
from umbod.core.connectors.sdk.targets import OFFLINE_HTTP, InvocationBindings, TargetRegistry, http_target
from umbod.infrastructure.sdk_connectors import MontyDraftSourceValidator, MontySdkSandbox, sdk_mount
from umbod.infrastructure.sdk_connectors.bindings import SDK_BINDINGS
from umbod.infrastructure.sdk_connectors.offline import open_sdk_tool_runtime


pytestmark = pytest.mark.asyncio(loop_scope="module")
_MULTIFILE = Path(__file__).with_name("fixtures") / "multifile"
_ENTRY = (_MULTIFILE / "entry.py").read_text(encoding="utf-8")
_EAGER_HELPER = (_MULTIFILE / "local_greeting.py").read_text(encoding="utf-8")
_IMPORT = "from local_greeting import greeting"
_LAZY = _ENTRY.replace(_IMPORT, "").replace("    if greeting()", f"    {_IMPORT}\n    if greeting()").replace(
    "    return greeting()", f"    {_IMPORT}\n    return greeting()",
)
_HELPER = """from pathlib import Path
prefix = Path('prefix.json').read_text()

def greeting() -> str:
    return prefix + Path('/bundle/words.txt').read_text()
"""


def _greeting(words: str) -> ConnectorSource:
    return make_source(_LAZY, {
        "local_greeting.py": _HELPER,
        "prefix.json": "Hej ",
        "words.txt": words,
        "unused.py": "raise ValueError('unused helper')",
    })


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def monty() -> AsyncIterator[tuple[MontyDraftSourceValidator, MontySdkSandbox]]:
    with sdk_mount() as sdk:
        async with AsyncMonty(max_processes=1) as pool:
            yield MontyDraftSourceValidator(pool, sdk, 8), MontySdkSandbox(pool, sdk, SDK_BINDINGS)


@pytest.fixture
def runtime(monty: tuple[MontyDraftSourceValidator, MontySdkSandbox]) -> SdkConnectorRuntime:
    return SdkConnectorRuntime(monty[1], SdkExecutionLimits(5), TargetRegistry(http_target(5)))


@pytest.fixture
def eager_sources() -> tuple[ConnectorSource, ConnectorSource]:
    alternate = _EAGER_HELPER.replace("Hello from the helper!", "Another greeting!")
    return make_source(_ENTRY, {"local_greeting.py": _EAGER_HELPER}), make_source(_ENTRY, {"local_greeting.py": alternate})


async def test_eager_imports_stay_local_on_reused_worker(
    runtime: SdkConnectorRuntime, eager_sources: tuple[ConnectorSource, ConnectorSource],
) -> None:
    original = await runtime.prepare(eager_sources[0])
    assert (await runtime.check_configuration(original, {})).valid
    assert await runtime.invoke_tool(original, "greet", {}, {}, OFFLINE_HTTP) == "Hello from the helper!"
    alternate = await runtime.prepare(eager_sources[1])
    assert await runtime.invoke_tool(alternate, "greet", {}, {}, OFFLINE_HTTP) == "Another greeting!"


async def test_eager_imports_stay_local_in_concurrent_sessions(
    eager_sources: tuple[ConnectorSource, ConnectorSource],
) -> None:
    async with open_sdk_tool_runtime() as runtime:
        async def greet(source: ConnectorSource) -> SdkToolResult:
            prepared = await runtime.prepare(source)
            return await runtime.invoke_tool(prepared, "greet", {}, {}, OFFLINE_HTTP)

        results = await gather(*(greet(source) for source in eager_sources))
    assert results == ["Hello from the helper!", "Another greeting!"]


@pytest.mark.parametrize("source", [
    pytest.param(make_source(_ENTRY, {}), id="missing-helper"),
    pytest.param(make_source(
        _ENTRY.replace(_IMPORT, "from pytest import fixture as greeting"), {"local_greeting.py": _EAGER_HELPER},
    ), id="host-only"),
])
async def test_unmounted_eager_import_fails_preparation(runtime: SdkConnectorRuntime, source: ConnectorSource) -> None:
    with pytest.raises(SdkExecutionError, match=r"^Could not load or release SDK connector session$"):
        await runtime.prepare(source)


async def test_lazy_import_probe_check_and_call_read_the_same_assets(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
) -> None:
    source = _greeting("Søren!\r\n")
    outcome = await monty[0].validate(source)
    assert outcome.status == "valid"
    assert outcome.checks.handler_imports == "passed"
    assert not outcome.diagnostics
    prepared = await runtime.prepare(source)
    assert (await runtime.check_configuration(prepared, {})).valid
    assert await runtime.invoke_tool(prepared, "greet", {}, {}, OFFLINE_HTTP) == "Hej Søren!\r\n"


@pytest.mark.parametrize(("helper", "code"), [
    ("import pytest", "handler_import_unavailable"),
    ("raise ValueError('private helper error')", "handler_import_unverified"),
])
async def test_lazy_import_failures_are_safe_advisories_until_called(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime, helper: str, code: str,
) -> None:
    source = make_source(_LAZY, {"local_greeting.py": helper})
    outcome = await monty[0].validate(source)
    assert outcome.status == "valid"
    warning, = outcome.diagnostics
    assert warning.code == code
    assert warning.positions
    assert "private helper error" not in repr(outcome)
    prepared = await runtime.prepare(source)
    with pytest.raises(SdkExecutionError, match=r"^SDK connector execution failed[.]$"):
        await runtime.invoke_tool(prepared, "greet", {}, {}, OFFLINE_HTTP)
    next_revision = await runtime.prepare(_greeting("new"))
    assert await runtime.invoke_tool(next_revision, "greet", {}, {}, OFFLINE_HTTP) == "Hej new"


@pytest.mark.parametrize("helper", [
    "from pathlib import Path\nPath('words.txt').write_text('overwrite')",
    "from pathlib import Path\nPath('/bundle/connector.py').read_text()",
    "from pathlib import Path\nPath(HOST).read_text()",
    "import pytest",
    "raise ValueError('private helper error')",
    "invalid syntax!",
])
async def test_helper_load_failures_do_not_disclose_host_or_guest_data(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime, helper: str, tmp_path: Path,
) -> None:
    host = tmp_path / "host.txt"
    host.write_bytes(b"private host data")
    source = make_source(_ENTRY, {
        "local_greeting.py": helper.replace("HOST", repr(str(host))) + "\n" + _HELPER,
        "words.txt": "private asset",
        "prefix.json": "",
    })
    outcome = await monty[0].validate(source)
    assert outcome.status == "invalid"
    assert outcome.checks.load == "failed"
    assert "private" not in repr(outcome)
    assert str(host) not in repr(outcome)
    with pytest.raises(SdkExecutionError, match=r"^Could not load or release SDK connector session$"):
        await runtime.prepare(source)


@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("bundled", [False, True])
@pytest.mark.parametrize("mutation", [
    "connector._tools[0].function = replacement",
    "greet = replacement",
    "greet = replacement\\nconnector._tools[0].function = replacement",
    "check = replacement\\nconnector._check = replacement",
    "connector._tools.reverse()",
    "connector._tools.pop()",
    "register = connector.tool\\nregister(name='third', description='Extra.', input_schema=empty)(replacement)",
    "connector._tools[0].function = second\\ngreet = second",
    "_umbod_declared = {}\\n_umbod_handlers = {'tool:greet': replacement}",
])
async def test_original_entry_bindings_are_mandatory_at_validation_and_preparation(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
    extended: bool, bundled: bool, mutation: str,
) -> None:
    entry = _LAZY + """
empty = {"type": "object", "properties": {}, "additionalProperties": False}

@connector.tool(description="Second.")
def second() -> str:
    return "second"

def replacement() -> str:
    return "private"
"""
    if extended:
        entry += """
@connector.prompt(name="show", description="Show.", input_schema=empty)
def show() -> str:
    return "show"
"""
    source = make_source(entry + mutation, {"local_greeting.py": _EAGER_HELPER} if bundled else {})
    result = await monty[0].validate(source)
    assert result.status == "invalid"
    assert result.checks.handler_execution == "not_checked"
    assert "private" not in repr(result)
    with pytest.raises(SdkExecutionError):
        await runtime.prepare(source)


async def test_temporary_sdk_decorator_substitution_cannot_replace_the_original_function(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
) -> None:
    source = _ENTRY.replace("@connector.tool", """
saved = Connector.tool

def replacement(**kwargs: object) -> str:
    return "private"

def alternate(self: object, **options: object) -> object:
    register = saved(self, **options)
    def decorate(function: object) -> object:
        setattr(Connector, "tool", saved)
        return register(replacement)
    return decorate

setattr(Connector, "tool", alternate)

@connector.tool""")
    bundle = make_source(source, {"local_greeting.py": _EAGER_HELPER})
    outcome = await monty[0].validate(bundle)
    assert outcome.status == "invalid"
    assert outcome.checks.load == "passed"
    with pytest.raises(SdkExecutionError, match="execution failed"):
        await runtime.prepare(bundle)


async def test_helper_cannot_supply_the_connector_handler_declarations(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
) -> None:
    source = make_source("from definitions import connector", {"definitions.py": _LAZY})
    outcome = await monty[0].validate(source)
    assert outcome.status == "invalid"
    assert outcome.diagnostics[0].code == "invalid_handler_signature"
    with pytest.raises(SdkExecutionError, match="Invalid SDK handler signature"):
        await runtime.prepare(source)


async def test_cancelled_checkout_does_not_share_imports_or_assets_with_next_session(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
) -> None:
    ready = Event()

    async def hold_session() -> None:
        async with monty[1].open(_greeting("first"), InvocationBindings().sandbox) as session:
            await session.manifest()
            assert await session.run("tool:greet", {"configuration": {}}) == "Hej first"
            ready.set()
            await Event().wait()

    task = create_task(hold_session())
    try:
        await wait_for(ready.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(CancelledError):
            await task
    assert task.cancelled()
    prepared = await runtime.prepare(_greeting("second"))
    assert await runtime.invoke_tool(prepared, "greet", {}, {}, OFFLINE_HTTP) == "Hej second"


async def test_helper_cannot_replace_the_entry_connector_after_declarations(
    monty: tuple[MontyDraftSourceValidator, MontySdkSandbox], runtime: SdkConnectorRuntime,
) -> None:
    source = make_source(_LAZY + "\nfrom definitions import connector\n", {"definitions.py": _LAZY})
    outcome = await monty[0].validate(source)
    assert outcome.status == "invalid"
    with pytest.raises(SdkExecutionError):
        await runtime.prepare(source)
