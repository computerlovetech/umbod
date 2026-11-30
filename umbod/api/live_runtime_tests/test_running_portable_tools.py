import asyncio
import os
import ssl
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from mcp.types import TextContent

from conftest import RuntimeEndpoints
from test_running_personal_mcp_execution import PERMISSIONS, checked, mcp_client, proxy_token
from test_running_portable_connector_drafts import _CATALOG, _CREATE, _FIXTURE_DIRECTORY, _SAVE, _SETTINGS, _SUBMIT


_OPERATION = "hallo_world"
_BASE_CAPABILITY_DESCRIPTION = "Greets the caller."
_OVERRIDE_CAPABILITY_DESCRIPTION = "Curated paprika capability."


@dataclass(frozen=True, slots=True)
class PortableToolAccess:
    client: Client[Any]
    exposure: str
    connector_id: str

    def code_binding(self, operation: str) -> str:
        return f"umbod_portable_{UUID(self.connector_id).hex}_{operation.encode('ascii').hex()}"

    async def discovered_names(self) -> set[str]:
        listed = {tool.name for tool in await self.client.list_tools()}
        if self.exposure == "flat":
            return listed
        assert not any(name.startswith(("portable.", "umbod_portable_")) for name in listed)
        response = await self.client.call_tool("search_tools", {
            "query": _OPERATION, "connector_ids": [f"portable:{self.connector_id}"],
        })
        assert response.structured_content is not None
        matches = response.structured_content["matches"]
        if self.exposure == "codemode":
            for item in matches:
                assert item["code_function_name"] == self.code_binding(item["operation_name"])
        return {item["tool_name"] for item in matches}

    async def capability_description_visibility(self, description: str, query: str) -> tuple[bool, bool]:
        listed = {tool.name: tool for tool in await self.client.list_tools()}
        matches = await self.client.call_tool("search_tools", {
            "query": query, "connector_ids": [f"portable:{self.connector_id}"],
        })
        assert matches.structured_content is not None
        manifest = listed["search_tools"].description or ""
        expected_name = f"portable.{UUID(self.connector_id).hex}.{_OPERATION}"
        matching_tools = matches.structured_content["matches"]
        assert all(item["tool_name"] == expected_name for item in matching_tools)
        assert all(item["description"] == "Return a greeting." for item in matching_tools)
        assert all(
            item["code_function_name"] == self.code_binding(_OPERATION)
            for item in matching_tools if self.exposure == "codemode"
        )
        return description in manifest, bool(matching_tools)

    async def wait_for_capability_description(self, description: str, query: str) -> None:
        async with asyncio.timeout(15):
            while await self.capability_description_visibility(description, query) != (True, True):
                await asyncio.sleep(0.25)

    async def call(self, name: str) -> CallToolResult:
        if self.exposure == "codemode":
            binding = self.code_binding(name.rsplit(".", 1)[1])
            return await self.client.call_tool("execute_code", {"code": f"{binding}(arguments={{}})"})
        if self.exposure == "gateway":
            return await self.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}}, raise_on_error=False)
        return await self.client.call_tool(name, {}, raise_on_error=False)

    async def wait_for_tool(self, name: str, *, visible: bool) -> None:
        matches: set[str] = set()
        try:
            async with asyncio.timeout(15):
                while True:
                    matches = await self.discovered_names()
                    if (name in matches) == visible:
                        return
                    await asyncio.sleep(0.25)
        except TimeoutError:
            raise AssertionError(f"Portable tool visibility did not reach {visible}; last matches: {sorted(matches)}") from None

    async def assert_denied(self, name: str) -> None:
        result = await self.call(name)
        if self.exposure == "codemode":
            assert result.structured_content is not None
            assert result.structured_content["outcome"] == "failure"
            assert all(call["outcome"] == "failure" for call in result.structured_content["nested_calls"])
        else:
            assert result.is_error
            assert not result.structured_content

    async def assert_pinned_result(self, name: str) -> None:
        result = await self.call(name)
        assert not result.is_error
        if self.exposure == "codemode":
            assert result.structured_content is not None
            assert result.structured_content["outcome"] == "success"
            assert result.structured_content["final_value"] == {"result": "Hallo, world!"}
            assert [call["tool_name"] for call in result.structured_content["nested_calls"]] == [name]
        else:
            assert any(isinstance(content, TextContent) and content.text == "Hallo, world!" for content in result.content)


def set_grant(client: httpx.Client, connector_id: str, status: Literal["enabled", "disabled"]) -> None:
    checked(client.put(PERMISSIONS, json={"capabilities": [{
        "connector_id": f"portable:{connector_id}", "capability_kind": "tool",
        "capability_key": _OPERATION, "permission_status": status,
    }]}))


def set_connector_grant(client: httpx.Client, connector_id: str, status: Literal["enabled", "disabled"]) -> None:
    checked(client.put(PERMISSIONS, json={"connectors": [{
        "connector_id": f"portable:{connector_id}", "permission_status": status,
    }]}))


@pytest.mark.asyncio
async def test_portable_public_tool_uses_pinned_revision_and_fresh_admission(runtime_endpoints: RuntimeEndpoints) -> None:
    member_token = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_token:
        pytest.skip("Requires the runner's signed identity phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    exposure = os.environ.get("UMBOD_TEST_PORTABLE_EXPOSURE", "flat")
    admin_token = runtime_endpoints.bearer_token
    mcp_url = runtime_endpoints.mcp_url
    source = (_FIXTURE_DIRECTORY / "hallo_world.py").read_text(encoding="utf-8")
    with (
        httpx.Client(base_url=runtime_endpoints.api_base_url, headers={"Authorization": f"Bearer {admin_token}"}, timeout=30) as api,
        httpx.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers={"Authorization": f"Bearer {admin_token}"}, timeout=30) as second_api,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        async with (
            mcp_client(mcp_url, proxy_token(mcp_url, admin_token, identity)) as admin,
            mcp_client(mcp_url, proxy_token(mcp_url, member_token, identity)) as member,
            mcp_client(
                os.environ["UMBOD_TEST_MCP_B_URL"],
                proxy_token(os.environ["UMBOD_TEST_MCP_B_URL"], admin_token, identity),
            ) as second_worker,
        ):
            checked(api.patch(_SETTINGS, json={"enabled": True}))
            try:
                created = await admin.call_tool(_CREATE, {"source": source})
                assert created.structured_content is not None
                revision = {key: created.structured_content[key] for key in ("draft_id", "revision_id")}
                later_source = source.replace("Hallo, world!", "Draft head must never run").replace('== "ready"', '== "offline"')
                advanced = await admin.call_tool(_SAVE, {
                    "draft_id": revision["draft_id"], "expected_revision_id": revision["revision_id"],
                    "source": later_source,
                })
                assert not advanced.is_error
                submitted = await admin.call_tool(_SUBMIT, revision)
                assert submitted.structured_content is not None
                connector_id = submitted.structured_content["connector_id"]
            finally:
                checked(api.patch(_SETTINGS, json={"enabled": False}))

            admin_tools = PortableToolAccess(admin, exposure, connector_id)
            member_tools = PortableToolAccess(member, exposure, connector_id)
            second_worker_tools = PortableToolAccess(second_worker, exposure, connector_id)
            endpoint = f"{_CATALOG}/{connector_id}"
            tool_name = f"portable.{UUID(connector_id).hex}.{_OPERATION}"
            description_url = f"/api/admin/connector-capability-descriptions/portable/{connector_id}"
            description = checked(second_api.get(description_url))
            assert description["base_description"] == _BASE_CAPABILITY_DESCRIPTION
            assert description["override"] == {"state": "system", "revision": 0}
            initial = checked(api.get(f"{endpoint}/runtime"))
            assert initial["supported"] is True
            assert initial["published"] is False
            assert initial["tools"][0]["enabled"] is False
            assert initial["diagnostic"] == "not_configured"
            assert checked(api.post(f"{endpoint}/configuration/validations", json={"configuration": {}}))["valid"] is True
            assert checked(second_api.get(f"{endpoint}/configuration"))["configuration"] is None
            assert checked(second_api.get(f"{endpoint}/runtime")) == initial
            try:
                checked(api.put(f"{endpoint}/configuration", json={"configuration": {}}))
                set_grant(api, connector_id, "enabled")
                await admin_tools.wait_for_tool(tool_name, visible=False)
                await admin_tools.assert_denied(tool_name)

                publication = checked(api.put(f"{endpoint}/publication"))
                assert publication == {"connector_id": connector_id, "publication_status": "published"}
                published = checked(api.get(f"{endpoint}/runtime"))
                assert published["published"] is True
                assert published["ready"] is True
                assert published["tools"][0]["enabled"] is False
                await admin_tools.assert_denied(tool_name)
                activation = f"{endpoint}/tools/activation"
                checked(api.put(activation, json={"tools": [{"tool_id": _OPERATION, "activation_status": "enabled"}]}))
                armed = checked(api.get(f"{endpoint}/runtime"))
                assert armed["published"] and armed["ready"] and armed["tools"][0]["enabled"]
                assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                await admin_tools.wait_for_tool(tool_name, visible=True)
                await second_worker_tools.wait_for_tool(tool_name, visible=True)
                await second_worker_tools.assert_pinned_result(tool_name)

                def set_mode(mode: Literal["ask", "direct"], revision: int) -> None:
                    response = checked(api.put(activation, json={"tools": [{
                        "tool_id": _OPERATION, "invocation_mode": mode, "expected_policy_revision": revision,
                    }]}))
                    assert response["tools"] == [{
                        "tool_id": _OPERATION, "activation_status": "enabled", "invocation_mode": mode,
                        "policy_revision": revision + 1,
                    }]
                    assert checked(second_api.get(activation))["tools"] == response["tools"]

                set_mode("ask", 0)
                if exposure == "codemode":
                    await second_worker_tools.assert_denied(tool_name)
                set_mode("direct", 1)
                await second_worker_tools.assert_pinned_result(tool_name)
                armed = checked(second_api.get(f"{endpoint}/runtime"))
                await member_tools.wait_for_tool(tool_name, visible=False)
                await member_tools.assert_denied(tool_name)

                override = checked(api.put(description_url, json={
                    "action": "set", "description": _OVERRIDE_CAPABILITY_DESCRIPTION, "expected_revision": 0,
                }))
                assert override["effective_description"] == _OVERRIDE_CAPABILITY_DESCRIPTION
                if exposure == "flat":
                    listed = {tool.name: tool for tool in await second_worker.list_tools()}
                    assert listed[tool_name].description == "Return a greeting."
                else:
                    await admin_tools.wait_for_capability_description(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika")
                    await second_worker_tools.wait_for_capability_description(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika")
                    assert await member_tools.capability_description_visibility(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika") == (False, False)
                restored = checked(second_api.put(description_url, json={"action": "clear", "expected_revision": 1}))
                assert restored["effective_description"] == _BASE_CAPABILITY_DESCRIPTION
                if exposure != "flat":
                    await admin_tools.wait_for_capability_description(_BASE_CAPABILITY_DESCRIPTION, "caller")
                    await second_worker_tools.wait_for_capability_description(_BASE_CAPABILITY_DESCRIPTION, "caller")
                    assert await second_worker_tools.capability_description_visibility(_OVERRIDE_CAPABILITY_DESCRIPTION, "paprika") == (False, False)

                proposal = {"configuration": {"mode": "offline"}}
                rejected = checked(api.post(f"{endpoint}/configuration/validations", json=proposal))
                assert rejected["valid"] is False
                assert checked(second_api.get(f"{endpoint}/runtime")) == armed
                await second_worker_tools.assert_pinned_result(tool_name)

                checked(api.put(f"{endpoint}/configuration", json=proposal))
                not_ready = checked(second_api.get(f"{endpoint}/runtime"))
                assert not_ready["published"] and not not_ready["ready"]
                assert not_ready["diagnostic"] == "rejected"
                await second_worker_tools.assert_denied(tool_name)
                await admin_tools.wait_for_tool(tool_name, visible=False)
                await second_worker_tools.wait_for_tool(tool_name, visible=False)
                checked(api.put(f"{endpoint}/configuration", json={"configuration": {}}))
                await second_worker_tools.wait_for_tool(tool_name, visible=True)

                checked(api.put(activation, json={"tools": [{"tool_id": _OPERATION, "activation_status": "disabled"}]}))
                await second_worker_tools.assert_denied(tool_name)
                await admin_tools.wait_for_tool(tool_name, visible=False)
                await second_worker_tools.wait_for_tool(tool_name, visible=False)
                checked(api.put(activation, json={"tools": [{"tool_id": _OPERATION, "activation_status": "enabled"}]}))
                await admin_tools.wait_for_tool(tool_name, visible=True)

                checked(api.delete(f"{endpoint}/publication"))
                await second_worker_tools.assert_denied(tool_name)
                await admin_tools.wait_for_tool(tool_name, visible=False)
                await second_worker_tools.wait_for_tool(tool_name, visible=False)
                checked(api.put(f"{endpoint}/publication"))
                republished = checked(api.get(f"{endpoint}/runtime"))
                assert republished["tools"][0]["enabled"] is True
                await admin_tools.wait_for_tool(tool_name, visible=True)

                set_connector_grant(api, connector_id, "enabled")
                set_grant(api, connector_id, "disabled")
                await admin_tools.assert_pinned_result(tool_name)
                set_connector_grant(api, connector_id, "disabled")
                await second_worker_tools.assert_denied(tool_name)
                await admin_tools.wait_for_tool(tool_name, visible=False)
                await second_worker_tools.wait_for_tool(tool_name, visible=False)
            finally:
                checked(api.delete(f"{endpoint}/publication"))
                set_grant(api, connector_id, "disabled")
                set_connector_grant(api, connector_id, "disabled")
