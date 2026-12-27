import asyncio
from functools import partial

import pytest

from tests.support import sdk_provider as harness
from umbod.mcp.settings import MCPSettings


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("code", "final_value", "printed_output", "call_count"),
    [
        ("call()", {"result": "Hallo, world!"}, "", 1),
        ("first = call()\ncall()", {"result": "Hallo, world!"}, "", 2),
        ("values = [call() for i in range(2)]\nvalues", [{"result": "Hallo, world!"}] * 2, "", 2),
        ("print('ready')\n6 * 7", 42, "ready\n", 0),
        ("print()\n6 * 7", 42, "\n", 0),
        ("print('done')", None, "done\n", 0),
    ],
)
async def test_code_composes_managed_operations_with_python_semantics(
    monkeypatch: pytest.MonkeyPatch, code: str, final_value: object, printed_output: str, call_count: int,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        result = await session.execute_code(code.replace("call()", f"{session.code_name('hallo_world')}()"))
        assert result["outcome"] == "success"
        assert result["final_value"] == final_value
        assert result["printed_output"] == printed_output
        assert len(result["nested_calls"]) == call_count
        assert session.guest.invocations == ["hallo_world"] * call_count


@pytest.mark.parametrize(
    "code",
    [
        "if :",
        "missing_connector_operation()",
        "open('/etc/passwd').read()",
        "import os\nos.environ",
        "import socket",
        "import subprocess",
        "import ctypes",
        "from pathlib import Path\nPath('/etc/passwd').read_text()",
    ],
)
async def test_code_failures_do_not_escape_the_sandbox(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        result = await session.execute_code(code)
        assert result["outcome"] == "failure"
        assert result["error"]
        assert not session.guest.invocations


async def test_bad_arguments_stop_later_calls_without_disclosing_input(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure="codemode") as session:
        call = session.code_name("read-item")
        result = await session.execute_code(
            f"{call}(**{{'item-value': 'first'}})\n"
            f"{call}(**{{'item-value': ['private-argument']}})\n"
            f"{call}(**{{'item-value': 'last'}})"
        )
        assert result["outcome"] == "failure"
        assert [item["outcome"] for item in result["nested_calls"]] == ["success", "failure"]
        assert session.guest.invocations == ["read-item"]
        assert "private-argument" not in repr(result) + caplog.text


async def test_each_execution_has_fresh_state(monkeypatch: pytest.MonkeyPatch) -> None:
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        assert (await session.execute_code("remembered = 42\nremembered"))["final_value"] == 42
        assert (await session.execute_code("remembered"))["outcome"] == "failure"


@pytest.mark.parametrize("code", ["while True:\n    pass", "import time\ntime.sleep(10)\ncall()"])
async def test_server_timeout_prevents_dispatch(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(harness, "MCPSettings", partial(MCPSettings, connector_code_execution_timeout_seconds=0.1))
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        program = code.replace("call()", f"{session.code_name('hallo_world')}()")
        result = await asyncio.wait_for(session.execute_code(program), timeout=2)
        assert result["outcome"] == "timeout"
        assert result["error"]
        assert result["nested_calls"] == []
        assert not session.guest.invocations


@pytest.mark.parametrize("phase", ["preparation", "invocation"])
async def test_timeout_cancels_pending_guest_and_prevents_later_calls(
    monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    monkeypatch.setattr(harness, "MCPSettings", partial(MCPSettings, connector_code_execution_timeout_seconds=1))
    cancelled = asyncio.Event()

    async def pending() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cancelled.set()

    async with harness.session(monkeypatch, "all_tools", exposure="codemode") as session:
        if phase == "preparation":
            session.guest.before_prepare = pending
        else:
            session.guest.after_invoke = pending
        program = f"print('started')\n{session.code_name('hallo_world')}()\n{session.code_name('sibling')}()"
        result = await asyncio.wait_for(session.execute_code(program), timeout=5)
        assert result["outcome"] == "timeout"
        assert result["printed_output"] == "started\n"
        assert session.guest.invocations == ([] if phase == "preparation" else ["hallo_world"])
        assert cancelled.is_set()
        subsequent = await session.execute_code("6 * 7")
        assert subsequent["outcome"] == "success"
        assert subsequent["final_value"] == 42
