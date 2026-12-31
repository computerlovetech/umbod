import os
import secrets
import time

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal
from unittest.mock import Mock

import pytest
import pytest_asyncio
from fastmcp import FastMCP
from fastmcp.server.auth import AuthContext
from fastmcp.tools.base import Tool
from mcp.server.request_state import RequestStateSecurity
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.logging import create_application_failure_signal
from umbod.mcp.connector_scope import current_request_connector_scope

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.fastmcp_applications import BuiltinTool, FastMcpTestApplicationFactory
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.invocation import DatabaseApprovalNonceStore
from umbod.core.signals import SignalPublisher
from umbod.infrastructure import (
    InMemoryContentConfig, create_content_driver, create_filesystem_transactions,
)
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.persistence import Database
from umbod.core.system_settings import create_system_settings_service
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.filesystem.content import ContentService, FilesystemContent
from umbod.core.filesystem.ports import ContentDriver, ByteStream
from umbod.core.filesystem.browsing import NodeSummary
from umbod.core.filesystem.models import ContentRef, NodeMetadata, StorageKey, UnspecifiedContentType
from umbod.mcp.filesystem import DatabaseFilesystemServiceFactory, register_filesystem_resources, register_filesystem_tools
from umbod.mcp.filesystem.argument_errors import FilesystemArgumentErrorsTool
from umbod.mcp.filesystem.browsing.tool import FilesystemBrowseTool
from umbod.mcp.filesystem.deletion import McpFilesystemDeletionApproval
from umbod.mcp.filesystem.deletion.tool import FilesystemDeleteFileTool
from umbod.mcp.filesystem.update import FilesystemUpdateNodeTool
from umbod.mcp.filesystem.uploads.one_shot import FilesystemUploadTool
from umbod.mcp.filesystem.uploads.sessions import FilesystemBeginUploadTool, FilesystemCompleteUploadTool
from umbod.mcp.filesystem.sharing import FilesystemSearchSharingRecipientsTool, FilesystemShareTool
from umbod.mcp.filesystem.discovery import FilesystemToolVisibility, FilesystemVisibilityMiddleware
from tests.support import InMemoryMcpMetricsRecorder
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.logging.invocation.sink import McpToolInvocationLogSink
from umbod.mcp.signals import McpInvocationPublisher


def caller_snapshot(
    subject: str, issuer: str, groups: tuple[str, ...], provenance: AuthenticationProvenance
) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=provenance,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=issuer), subject=subject),
        ),
        groups=GroupMembership(group_ids=groups),
    )


class ScopedCallerCapture:
    def __init__(self) -> None:
        self.current: ContextVar[CallerSnapshot] = ContextVar("filesystem_caller")
        self.count = 0

    def capture(self) -> CallerSnapshot:
        self.count += 1
        return self.current.get()


class RecordingContent:
    def __init__(self, delegate: ContentDriver) -> None:
        self.delegate = delegate
        self.put_count = 0

    async def put(self, data: ByteStream) -> ContentRef:
        self.put_count += 1
        return await self.delegate.put(data)

    def get(self, key: StorageKey) -> ByteStream:
        return self.delegate.get(key)


@dataclass
class FilesystemState:
    callers: ScopedCallerCapture
    metrics: InMemoryMcpMetricsRecorder
    services: DatabaseFilesystemServiceFactory
    content: RecordingContent
    files: FilesystemContent
    database: Database
    visibility: FilesystemToolVisibility
    approval: McpFilesystemDeletionApproval


@dataclass
class FilesystemMcp(FilesystemState):
    server: FastMCP
    application_failures: SignalPublisher[ApplicationFailure]


async def create_home_node(
    filesystem: FilesystemState, name: str, kind: Literal["file", "directory"],
) -> NodeSummary:
    caller = filesystem.callers.current.get()
    home = await filesystem.services.homes().get_or_provision(caller)
    creation = filesystem.services.creation()
    create = creation.create_file if kind == "file" else creation.create_directory
    return await create(caller, home.id, name, NodeMetadata(content_type=UnspecifiedContentType(), attributes={}))


class InvocationFilesystemToolVisibility(FilesystemToolVisibility):
    async def authorize(self, context: AuthContext) -> bool:
        return not current_request_connector_scope()


@pytest_asyncio.fixture
async def filesystem_state() -> AsyncIterator[FilesystemState]:
    async with open_filesystem_state() as state:
        yield state


@asynccontextmanager
async def open_filesystem_state() -> AsyncIterator[FilesystemState]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield await _prepare_state(runtime.database)
    finally:
        await runtime.shutdown()


async def _prepare_state(database: Database) -> FilesystemState:
    await create_group_management(database).register_group(RegisterGroup(group_id="writers"))
    callers = ScopedCallerCapture()
    callers.current.set(caller_snapshot(
        "alice", "https://issuer", ("writers",), AuthenticationProvenance.UPSTREAM_VERIFIED
    ))
    metrics = InMemoryMcpMetricsRecorder()
    content = RecordingContent(create_content_driver(InMemoryContentConfig(type="inmemory")))
    services = DatabaseFilesystemServiceFactory(
        database, content, 20_971_520, "https://issuer", "https://api.example",
        max_read_bytes=1_048_576, site_base_url="https://admin.example",
        resolver=VerifiedIdentityResolver(), download_issuer=DownloadGrants.production("test-download-secret-for-mcp-only"),
        registry=DEFAULT_TARGET_REGISTRY,
    )
    files = ContentService(
        VerifiedIdentityResolver(), create_filesystem_transactions(database=database),
        content, 20_971_520,
    )
    await services.homes().get_or_provision(callers.current.get())
    policy = create_system_settings_service(database)
    visibility = InvocationFilesystemToolVisibility(callers, policy, VerifiedIdentityResolver())
    approval = McpFilesystemDeletionApproval(
        nonce_store=DatabaseApprovalNonceStore(database),
        clock=time.time, random_token=lambda: secrets.token_urlsafe(24),
        policy=create_system_settings_service(database),
    )
    return FilesystemState(callers, metrics, services, content, files, database, visibility, approval)


def _bind(state: FilesystemState, tool: Tool) -> Tool:
    tool.auth = state.visibility.authorize
    return FilesystemArgumentErrorsTool(tool)


def _browse(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemBrowseTool(state.callers, state.services))


def _upload(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemUploadTool(state.callers, state.services))


def _begin_upload(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemBeginUploadTool(state.callers, state.services))


def _complete_upload(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemCompleteUploadTool(state.callers, state.services))


def _update(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemUpdateNodeTool(state.callers, state.services))


def _delete(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemDeleteFileTool(state.callers, state.services, state.approval))


def _search(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemSearchSharingRecipientsTool(state.callers, state.services))


def _share(state: FilesystemState) -> Tool:
    return _bind(state, FilesystemShareTool(state.callers, state.services))


BROWSING = FastMcpTestApplicationFactory((BuiltinTool(_browse, frozenset({"ls", "tree", "stat", "home", "namespaces", "shared_with_me"})),))
UPLOAD = FastMcpTestApplicationFactory((*BROWSING.tools, BuiltinTool(_upload, frozenset())))
UPLOAD_SESSIONS = FastMcpTestApplicationFactory((
    BuiltinTool(_begin_upload, frozenset()), BuiltinTool(_complete_upload, frozenset()),
))
UPDATE = FastMcpTestApplicationFactory((BuiltinTool(_update, frozenset()),))
DELETION = FastMcpTestApplicationFactory((BuiltinTool(_delete, frozenset()),))
SHARING = FastMcpTestApplicationFactory((BuiltinTool(_search, frozenset()), BuiltinTool(_share, frozenset())))


def create_filesystem_server(
    state: FilesystemState, filtered: bool, *, invocation_logs: McpToolInvocationLogSink | None = None,
    focused: FastMcpTestApplicationFactory[FilesystemState] | None = None,
) -> FilesystemMcp:
    application_failures = create_application_failure_signal()
    security = RequestStateSecurity(
        keys=[secrets.token_urlsafe(48)], ttl=300.0, audience="filesystem-delete-test",
    )
    signals = create_mcp_signals(
        Mock() if invocation_logs is None else invocation_logs, state.metrics, Mock(),
        application_failures=application_failures,
    )
    publisher = McpInvocationPublisher(signals)
    visibility = FilesystemToolVisibility(state.callers, create_system_settings_service(state.database), VerifiedIdentityResolver()) if filtered else state.visibility
    if focused is not None:
        if filtered:
            raise ValueError("Focused registration is only for invocation tests")
        server = focused.create(state, publisher, security)
    else:
        server = FastMCP(request_state_security=security)
        if filtered:
            server.add_middleware(FilesystemVisibilityMiddleware(visibility))
        register_filesystem_tools(
            McpObservedToolRegistrar(server, publisher),
            state.callers, state.services, visibility, state.approval,
        )
        template = register_filesystem_resources(server, state.callers, state.services, application_failures)
        if filtered:
            visibility.register_template(template)
    return FilesystemMcp(
        callers=state.callers, metrics=state.metrics, services=state.services, content=state.content,
        files=state.files, database=state.database, visibility=visibility,
        approval=state.approval, server=server, application_failures=application_failures,
    )


def _validation_server(
    state: FilesystemState, factory: FastMcpTestApplicationFactory[FilesystemState],
) -> FilesystemMcp:
    if os.environ.get("UMBOD_TEST_FULL_MCP_REGISTRATION") == "1":
        return create_filesystem_server(state, filtered=False)
    return create_filesystem_server(state, filtered=False, focused=factory)


@pytest.fixture
def input_validation_mcp(filesystem_state: FilesystemState, tool: str) -> FilesystemMcp:
    factory = {
        "filesystem_browse": BROWSING,
        "update_filesystem_node": UPDATE,
        "filesystem_upload": UPLOAD,
        "filesystem_begin_upload": UPLOAD_SESSIONS,
        "filesystem_complete_upload": UPLOAD_SESSIONS,
        "filesystem_delete_file": DELETION,
        "filesystem_search_sharing_recipients": SHARING,
        "filesystem_share": SHARING,
    }.get(tool)
    if factory is None:
        return create_filesystem_server(filesystem_state, filtered=False)
    return _validation_server(filesystem_state, factory)


@pytest.fixture
def update_validation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return _validation_server(filesystem_state, UPDATE)


@pytest.fixture
def sharing_validation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return _validation_server(filesystem_state, SHARING)


@pytest.fixture
def browse_validation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return _validation_server(filesystem_state, BROWSING)


@pytest.fixture
def upload_validation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return _validation_server(filesystem_state, UPLOAD)


@pytest.fixture
def delete_validation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return _validation_server(filesystem_state, DELETION)


@pytest_asyncio.fixture
async def filesystem_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return create_filesystem_server(filesystem_state, filtered=True)


@pytest_asyncio.fixture
async def filesystem_invocation_mcp(filesystem_state: FilesystemState) -> FilesystemMcp:
    return create_filesystem_server(filesystem_state, filtered=False)
