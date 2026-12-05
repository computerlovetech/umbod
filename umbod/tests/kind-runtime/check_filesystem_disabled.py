"""Checks a running Kind runtime that was installed with the filesystem off."""

import asyncio
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

CONNECTOR_TOOL_NAME = "test_echo"
ABSENT_FILE_API_REQUESTS = (
    ("POST", "/api/me/filesystem/home"),
    ("GET", "/api/me/filesystem/namespaces"),
    ("GET", "/api/me/filesystem/shared-with-me"),
    ("GET", "/api/admin/filesystem/namespaces"),
    ("PUT", f"/api/filesystem/uploads/{uuid4()}/transfer"),
)
PRESENT_API_PATH = "/api/admin/connectors/catalog"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def http_status(method: str, url: str, bearer_token: str) -> int:
    request = Request(
        url,
        data=None if method == "GET" else b"{}",
        method=method,
        headers={"Authorization": f"Bearer {bearer_token}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            return response.status
    except HTTPError as error:
        return error.code


def check_services_healthy(api_base_url: str, mcp_url: str, admin_mcp_url: str, bearer_token: str) -> None:
    for base_url in (api_base_url, mcp_url.removesuffix("/mcp"), admin_mcp_url.removesuffix("/mcp")):
        observed = http_status("GET", f"{base_url}/system/health", bearer_token)
        require(observed == 200, f"Service is not healthy with the filesystem off: {base_url} ({observed})")


def check_file_api_absent(api_base_url: str, bearer_token: str) -> None:
    observed = http_status("GET", f"{api_base_url}{PRESENT_API_PATH}", bearer_token)
    require(observed == 200, f"Control request must succeed so that a 404 means the route is absent: {observed}")
    for method, path in ABSENT_FILE_API_REQUESTS:
        observed = http_status(method, f"{api_base_url}{path}", bearer_token)
        require(observed == 404, f"{method} {path} must return 404 with the filesystem off, got {observed}")


async def wait_for_tool_names(client: Client, timeout_seconds: float = 30.0) -> set[str]:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        names = {tool.name for tool in await client.list_tools()}
        if CONNECTOR_TOOL_NAME in names or asyncio.get_running_loop().time() >= deadline:
            return names
        await asyncio.sleep(0.5)


async def check_public_mcp(mcp_url: str, bearer_token: str) -> None:
    transport = StreamableHttpTransport(mcp_url, headers={"Authorization": f"Bearer {bearer_token}"})
    async with Client(transport) as client:
        names = await wait_for_tool_names(client)
        require(CONNECTOR_TOOL_NAME in names, f"Connector tool {CONNECTOR_TOOL_NAME} must be listed: {sorted(names)}")
        filesystem_names = sorted(name for name in names if "filesystem" in name)
        require(not filesystem_names, f"No filesystem tool may be listed with the filesystem off: {filesystem_names}")
        resources = [str(resource.uri) for resource in await client.list_resources() if "filesystem" in f"{resource.name} {resource.uri}"]
        require(not resources, f"No filesystem resource may be listed with the filesystem off: {resources}")
        templates = [template.uriTemplate for template in await client.list_resource_templates() if "filesystem" in f"{template.name} {template.uriTemplate}"]
        require(not templates, f"No filesystem resource template may be listed with the filesystem off: {templates}")
        message = f"filesystem-off-{uuid4().hex}"
        result = await client.call_tool(CONNECTOR_TOOL_NAME, {"message": message})
        returned = f"{result.structured_content} {[getattr(block, 'text', '') for block in result.content]}"
        require(not result.is_error and message in returned, f"Connector tool call must succeed with the filesystem off: {returned}")
        errors = []
        for name in ("filesystem_browse", "unknown_control_tool"):
            missing = await client.call_tool(name, {}, raise_on_error=False)
            require(missing.is_error, f"{name} unexpectedly succeeded")
            errors.append(missing.content[0].text.replace(name, "<tool>"))
        require(errors[0] == errors[1], f"Filesystem call must behave like an unknown tool: {errors}")


def main() -> None:
    api_base_url = os.environ["UMBOD_TEST_API_BASE_URL"]
    mcp_url = os.environ["UMBOD_TEST_MCP_URL"]
    admin_mcp_url = os.environ["UMBOD_TEST_ADMIN_MCP_URL"]
    bearer_token = os.environ["UMBOD_TEST_BEARER_TOKEN"]
    check_services_healthy(api_base_url, mcp_url, admin_mcp_url, bearer_token)
    check_file_api_absent(api_base_url, bearer_token)
    asyncio.run(check_public_mcp(mcp_url, bearer_token))
    print("Filesystem-off runtime checks passed")


if __name__ == "__main__":
    main()
