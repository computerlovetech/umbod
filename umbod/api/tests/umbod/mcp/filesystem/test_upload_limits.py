from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Client, FastMCP

from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.logging import create_application_failure_signal
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.uploads import UploadService
from umbod.mcp.filesystem import DatabaseFilesystemServiceFactory, register_filesystem_tools
from umbod.mcp.filesystem.ports import FilesystemServiceFactory
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar

from .conftest import FilesystemMcp, FilesystemState
from .test_tools import root_id
from .test_upload import CAP, upload


def server_for(filesystem: FilesystemState, services: FilesystemServiceFactory) -> FastMCP:
    application_failures = create_application_failure_signal()
    server = FastMCP()
    register_filesystem_tools(
        McpObservedToolRegistrar(server, McpInvocationPublisher(
            create_mcp_signals(Mock(), filesystem.metrics, Mock(), application_failures=application_failures),
        )),
        filesystem.callers, services, filesystem.visibility, filesystem.approval,
    )
    return server


@pytest.mark.asyncio
async def test_lower_configured_limit_rejects_without_storage(filesystem_state: FilesystemState) -> None:
    services = DatabaseFilesystemServiceFactory(
        filesystem_state.database, filesystem_state.content, 3, "https://issuer", "https://api.example",
        max_read_bytes=1_048_576, site_base_url="https://admin.example",
        resolver=VerifiedIdentityResolver(), download_issuer=filesystem_state.services.download_issuer(),
        registry=DEFAULT_TARGET_REGISTRY,
    )
    async with Client(server_for(filesystem_state, services)) as client:
        result = await upload(client, await root_id(client), {"encoding": "utf-8", "text": "four"})
    assert result.is_error
    assert result.content[0].text == "filesystem_upload_too_large: Filesystem upload too large. Use filesystem_begin_upload for files above the 10 MiB inline limit; the configured server limit still applies."
    assert filesystem_state.content.put_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["capture", "factory", "begin", "put", "complete_verified"])
async def test_upload_sanitizes_failures_at_every_stage(
    browse_validation_mcp: FilesystemMcp, stage: str,
) -> None:
    application_failures = create_application_failure_signal()
    services = Mock(spec=FilesystemServiceFactory, wraps=browse_validation_mcp.services)
    uploads = Mock(spec=UploadService, wraps=browse_validation_mcp.services.uploads())
    services.uploads.return_value = uploads
    failure = RuntimeError("SECRET content /private/storage")
    if stage == "capture":
        callers = Mock(wraps=browse_validation_mcp.callers)
        callers.capture.side_effect = failure
    else:
        callers = browse_validation_mcp.callers
    if stage == "factory":
        services.uploads.side_effect = failure
    elif stage in {"begin", "put", "complete_verified"}:
        setattr(uploads, stage, AsyncMock(side_effect=failure))
    server = FastMCP()
    register_filesystem_tools(
        McpObservedToolRegistrar(server, McpInvocationPublisher(
            create_mcp_signals(Mock(), browse_validation_mcp.metrics, Mock(), application_failures=application_failures),
        )), callers, services, browse_validation_mcp.visibility, browse_validation_mcp.approval,
    )
    async with Client(browse_validation_mcp.server) as client:
        parent = await root_id(client)
    async with Client(server) as client:
        result = await upload(client, parent, {"encoding": "utf-8", "text": "SECRET"})
    assert result.is_error
    assert result.content[0].text == "filesystem_operation_failed: Filesystem operation failed."


@pytest.mark.asyncio
async def test_decoded_cap_is_checked_before_constructing_upload_service(filesystem_state: FilesystemState) -> None:
    services = Mock(spec=FilesystemServiceFactory, wraps=filesystem_state.services)
    services.uploads.side_effect = AssertionError("Upload service must not be used")
    async with Client(server_for(filesystem_state, services)) as client:
        result = await upload(client, await root_id(client), {"encoding": "utf-8", "text": "é" * CAP})
    assert result.is_error
    assert result.content[0].text == "filesystem_upload_too_large: Filesystem upload too large. Use filesystem_begin_upload for files above the 10 MiB inline limit; the configured server limit still applies."
    services.uploads.assert_not_called()
    assert filesystem_state.content.put_count == 0
