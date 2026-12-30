import json
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastmcp import Client
from jsonschema import ValidationError

from tests.support.fastmcp_applications import CheckedToolSchemas
from umbod.core.filesystem.content.grants import IssuedDownload
from umbod.core.filesystem.models import Permission
from umbod.core.filesystem.sharing import GroupSharingTarget, ShareNodePolicy
from umbod.mcp.filesystem.ports import DownloadIssuer

from .conftest import FilesystemMcp, create_home_node
from .test_visibility import select_caller


@pytest.fixture
def issuer(filesystem_mcp: FilesystemMcp, monkeypatch: pytest.MonkeyPatch) -> Mock:
    issuer = Mock(spec=DownloadIssuer)
    monkeypatch.setattr(filesystem_mcp.services, "download_issuer", lambda: issuer)
    return issuer


@pytest.mark.asyncio
async def test_readable_file_get_returns_only_the_issued_download_in_both_payloads(
    filesystem_mcp: FilesystemMcp, issuer: Mock, tool_schemas: CheckedToolSchemas, monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = await create_home_node(filesystem_mcp, "report", "file")
    issuer.issue.return_value = IssuedDownload(token="opaque", expires_at=datetime(2030, 1, 1, 0, 5, tzinfo=UTC))
    storage = Mock()
    monkeypatch.setattr(filesystem_mcp.content, "get", storage)
    async with Client(filesystem_mcp.server) as client:
        descriptor = next(tool for tool in await client.list_tools() if tool.name == "get_filesystem_node")
        result = await client.call_tool(descriptor.name, {"node_id": str(node.id)})
    issuer.issue.assert_called_once_with(filesystem_mcp.callers.current.get(), node.id, node.revision)
    storage.assert_not_called()
    payload = result.structured_content
    assert payload["download"] == {
        "url": f"https://api.example/api/filesystem/downloads/{node.id}/transfer?token=opaque",
        "expires_at": "2030-01-01T00:05:00Z",
    }
    assert json.loads(result.content[0].text) == payload
    assert "opaque" not in repr((result.meta, result.content[1:]))
    tool_schemas.validate(payload, descriptor.output_schema)
    for invalid in (None, {"url": "url"}, {"expires_at": payload["download"]["expires_at"]}):
        with pytest.raises(ValidationError):
            tool_schemas.validate({**payload, "download": invalid}, descriptor.output_schema)


@pytest.mark.asyncio
async def test_directory_and_discover_only_file_omit_download(
    filesystem_mcp: FilesystemMcp, issuer: Mock, tool_schemas: CheckedToolSchemas,
) -> None:
    directory = await create_home_node(filesystem_mcp, "folder", "directory")
    file = await create_home_node(filesystem_mcp, "report", "file")
    await filesystem_mcp.services.sharing().share(
        filesystem_mcp.callers.current.get(), file.id, ShareNodePolicy(
            recipient=GroupSharingTarget(type="group", group_id="writers"),
            permissions=frozenset({Permission.DISCOVER}),
        ),
    )
    async with Client(filesystem_mcp.server) as client:
        descriptor = next(tool for tool in await client.list_tools() if tool.name == "get_filesystem_node")
        folder = await client.call_tool(descriptor.name, {"node_id": str(directory.id)})
    select_caller(filesystem_mcp, "bob", ("writers",))
    async with Client(filesystem_mcp.server) as client:
        restricted = await client.call_tool(descriptor.name, {"node_id": str(file.id)})
    assert not restricted.structured_content["permissions"]["can_read"]
    for result in (folder, restricted):
        tool_schemas.validate(result.structured_content, descriptor.output_schema)
        assert "download" not in result.structured_content
        assert json.loads(result.content[0].text) == result.structured_content
    issuer.issue.assert_not_called()


@pytest.mark.asyncio
async def test_hidden_and_missing_files_are_denied_without_issuance(filesystem_mcp: FilesystemMcp, issuer: Mock) -> None:
    file = await create_home_node(filesystem_mcp, "private", "file")
    select_caller(filesystem_mcp, "bob")
    async with Client(filesystem_mcp.server) as client:
        for node_id in (file.id, uuid4()):
            result = await client.call_tool("get_filesystem_node", {"node_id": str(node_id)}, raise_on_error=False)
            assert result.is_error
            assert result.content[0].text.startswith("filesystem_permission_denied:")
    issuer.issue.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_origin", [True, False])
async def test_download_issuance_failure_is_sanitized(
    filesystem_mcp: FilesystemMcp, issuer: Mock, monkeypatch: pytest.MonkeyPatch, invalid_origin: bool,
) -> None:
    file = await create_home_node(filesystem_mcp, "report", "file")
    if invalid_origin:
        monkeypatch.setattr(filesystem_mcp.services, "transfer_api_origin", lambda: "http://secret.example")
    issuer.issue.side_effect = ValueError("secret")
    async with Client(filesystem_mcp.server) as client:
        result = await client.call_tool("get_filesystem_node", {"node_id": str(file.id)}, raise_on_error=False)
    assert result.is_error
    assert result.content[0].text.startswith("filesystem_operation_failed:")
    assert "secret" not in repr(result)
    assert issuer.issue.call_count == int(not invalid_origin)
