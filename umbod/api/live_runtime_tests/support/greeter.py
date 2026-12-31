import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx2
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from mcp import types as mt

from live_runtime_tests.support.exposure import Exposure, visible_search_matches
from live_runtime_tests.support.mcp import checked
from live_runtime_tests.support.sdk import CATALOG, business_schema, failure_code
from live_runtime_tests.support.group_target import GroupTarget
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.mcp.connectors.sdk.code_names import sdk_code_function


GREETER = "hallo_world"
_PERSONAL = "personal_greeting"
_TOOLS = (GREETER, _PERSONAL)


async def _apply(author: Client[Any], identifier: str, *operations: dict[str, object]) -> dict[str, Any]:
    result = await author.call_tool("admin_apply", {"request": {
        "operation": "update_connector_configuration",
        "connector": {"connector_kind": "sdk", "connector_id": f"sdk:{identifier}"},
        "desired_state": {"operations": list(operations)},
    }})
    assert result.structured_content is not None
    return result.structured_content["result"]["result"]


async def _activate(author: Client[Any], identifier: str, target: GroupTarget) -> None:
    group = target.membership
    keys = [{"capability_kind": "tool", "capability_key": key} for key in _TOOLS]
    grants = {**group, "capabilities": [{**key, "status": "enabled"} for key in keys]}
    state = await _apply(
        author, identifier,
        *({"operation": "set_capability_activation", **key, "activation_status": "enabled"} for key in keys),
        {"operation": "set_capability_invocation_policy", **keys[1], "mode": "ask", "expected_revision": 0},
        {
            "operation": "patch_group_grant", **group,
            "patch": {"operation": "patch_connectors", "capabilities": [
                {"connector_id": f"sdk:{identifier}", **key, "permission_status": "enabled"} for key in keys
            ]},
        },
    )
    assert grants in state["group_permissions"]
    assert {item["capability_key"] for item in state["capabilities"] if item["activation_status"] == "enabled"} == set(_TOOLS)
    assert (await _apply(author, identifier))["group_permissions"] == state["group_permissions"]


@dataclass(frozen=True)
class Greeter:
    identifier: str
    consumer: Client[Any]
    target: GroupTarget

    @property
    def tool(self) -> str:
        return sdk_public_tool_name(UUID(self.identifier), GREETER, GREETER)

    @property
    def personal(self) -> str:
        return sdk_public_tool_name(UUID(self.identifier), GREETER, _PERSONAL)

    @property
    def identity(self) -> dict[str, str]:
        return {"connector_id": f"sdk:{self.identifier}", "operation_name": _PERSONAL}

    async def wait_direct(self) -> mt.Tool:
        async with asyncio.timeout(15):
            while True:
                listing = {item.name: item for item in await self.consumer.list_tools()}
                if self.tool in listing and self.personal in listing:
                    return listing[self.personal]
                await asyncio.sleep(0.25)

    async def enable(self, api: httpx2.Client, author: Client[Any]) -> None:
        target = self.target
        await _activate(author, self.identifier, target)
        registered = target.connectors(api)
        for operation in _TOOLS:
            assert {
                "connector_id": self.identity["connector_id"], "capability_kind": "tool", "capability_key": operation,
            } in registered["direct"]
        await self.wait_direct()
        arguments = {"recipient": "Ada"}
        pending = await self.consumer.session.call_tool(
            self.personal, arguments, allow_input_required=True, read_timeout_seconds=30,
        )
        assert isinstance(pending, mt.InputRequiredResult)
        for status in ("disabled", "enabled"):
            target.patch_connectors(api, {"capabilities": [{
                "connector_id": self.identity["connector_id"], "capability_kind": "tool",
                "capability_key": _PERSONAL, "permission_status": status,
            }]})
            if status == "disabled":
                denied = await self.consumer.call_tool(self.personal, arguments, raise_on_error=False)
                assert denied.is_error and not denied.structured_content
        await self.wait_direct()
        stale = await self.consumer.session.call_tool(
            self.personal, arguments, request_state=pending.request_state, read_timeout_seconds=30,
            input_responses={"connector_approval": mt.ElicitResult(action="accept", content={"value": True})},
        )
        assert isinstance(stale, mt.CallToolResult) and stale.is_error and not stale.structured_content
        await _apply(author, self.identifier, {
            "operation": "set_capability_invocation_policy", "capability_kind": "tool",
            "capability_key": _PERSONAL, "mode": "direct", "expected_revision": 1,
        })

    async def _discover(self, mode: Exposure) -> dict[str, Any]:
        async with asyncio.timeout(15):
            while True:
                listed = {item.name for item in await self.consumer.list_tools()}
                executor = "execute_code" if mode == "code_mode" else "execute_tool"
                if self.personal not in listed and {"search_tools", executor} <= listed:
                    matches = await visible_search_matches(
                        self.consumer, query=_PERSONAL, connector_ids=[self.identity["connector_id"]],
                    )
                    for match in matches:
                        if match["tool_name"] == self.personal and executor in match["executors"]:
                            return match
                await asyncio.sleep(0.25)

    async def _invoke(self, mode: Exposure, arguments: dict[str, str]) -> CallToolResult:
        if mode == "code_mode":
            binding = sdk_code_function(UUID(self.identifier), GREETER, _PERSONAL)
            kwargs = f"recipient={arguments['recipient']!r}" if arguments else ""
            return await self.consumer.call_tool("execute_code", {"code": f"{binding}({kwargs})"}, raise_on_error=False)
        if mode == "deferred":
            return await self.consumer.call_tool("execute_tool", {
                "tool_name": self.personal, "arguments": arguments,
            }, raise_on_error=False)
        return await self.consumer.call_tool(self.personal, arguments, raise_on_error=False)

    async def _exercise(self, mode: Exposure, version: str) -> None:
        success = await self._invoke(mode, {"recipient": "Ada"})
        assert not success.is_error and success.structured_content
        expected = {"result": f"Stored {version} Ada"}
        if mode == "code_mode":
            assert success.structured_content["final_value"] == expected
            assert success.structured_content["nested_calls"] == [{
                "tool_name": self.personal, "outcome": "success", "arguments": {}, "result": expected,
            }]
        else:
            assert success.structured_content == expected
            assert success.meta
            extensions = success.meta["computerlove.tech/umbod"]["extensions"]
            assert extensions["computerlove.tech/umbod/connector"] == {"schema_version": 1, **self.identity}
        for arguments, code in (({}, "invalid_arguments"), ({"recipient": "conflict"}, "sdk_conflict")):
            failure = await self._invoke(mode, arguments)
            if mode == "code_mode":
                assert failure.structured_content and failure.structured_content["outcome"] == "failure"
                call, = failure.structured_content["nested_calls"]
                assert call["tool_name"] == self.personal and call["outcome"] == "failure"
                assert code in call["error"]
            else:
                assert failure_code(failure) == code
                assert failure.meta
                guidance = failure.meta["computerlove.tech/umbod"]["guidance"]
                expected_state = ("unknown", "inspect_before_retry") if arguments else ("not_started", "after_correction")
                assert (guidance["operation_state"], guidance["recovery"]["retry"]) == expected_state

    async def exercise_routes(self, api: httpx2.Client, author: Client[Any], version: str) -> None:
        tool = await self.wait_direct()
        assert tool.name.startswith("sdk.hallo_world.personal_greeting.")
        assert tool.title == "Personal greeting"
        assert tool.meta and self.identity.items() <= tool.meta.items()
        assert tool.input_schema["required"] == ["recipient"]
        assert tool.input_schema["properties"] == {"recipient": {"type": "string", "description": "Visitor name."}}
        assert tool.output_schema == business_schema({"type": "string"})
        await self._exercise("direct", version)
        url = f"{CATALOG}/{self.identifier}/capabilities?include=exposure"
        modes: tuple[Exposure, ...] = ("deferred", "code_mode", "direct")
        for mode in modes:
            current = checked(api.get(url))["exposure"]
            policy = {"mode": "direct", "groups": {} if mode == "direct" else {"admin": {"mode": mode}}}
            changed = await _apply(author, self.identifier, {
                "operation": "patch_group_grant", **self.target.membership,
                "patch": {"operation": "patch_connectors", "exposures": [{
                    "connector_id": self.identity["connector_id"], "expected_revision": current["revision"],
                    "mode": "inherit" if mode == "direct" else mode,
                }]},
            })
            assert changed["exposure"] == checked(api.get(url))["exposure"]
            assert changed["exposure"]["policy"] == policy
            if mode == "direct":
                await self.wait_direct()
                return
            match = await self._discover(mode)
            assert self.identity.items() <= match.items()
            assert match["input_schema"] == tool.input_schema
            assert match["output_schema"] == tool.output_schema
            if mode == "code_mode":
                assert match["code_function_name"] == sdk_code_function(UUID(self.identifier), GREETER, _PERSONAL)
                assert match["code_function_name"].startswith("umbod_sdk_hallo_world_personal_greeting_")
            await self._exercise(mode, version)
