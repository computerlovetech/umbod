"""Start a throwaway in-memory Umbod MCP server built from this checkout.

Run from the repository root, in the background:

    uv run --project umbod/api python skills/development/verify-mcp/scripts/serve.py [ordinary|administrator] [--setup FILE]

It prints "URL ..." and "PID ...", then serves until `kill PID`, or for 15 minutes
at most. Everything it stores is in memory and gone when it stops.

Which filesystem tools are offered follows the caller's permissions: a tool that
needs a writable file is only listed once the caller has one.

- ordinary (default): the filesystem and sharing tools, file resources and agent
  diagnostics, with every request acting as the test user "alice".
- administrator: the administrator tools and portable connector authoring, as a
  verified administrator. prompt.py and call_mcp.py send the sign-in it needs.

--setup FILE names a Python file defining `async def setup(lab)`. It runs before
the server listens, for a starting state the server's own tools cannot create.
`lab.server` is the FastMCP server and `lab.database` its database; the ordinary
server also has `lab.filesystem` (the test suite's FilesystemMcp) and the
administrator server `lab.settings`. Example, a file alice can read but not write:

    from fastmcp import Client
    from tests.umbod.mcp.filesystem.test_visibility import select_caller
    from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceGroupAccess
    from umbod.core.groups import RegisterGroup
    from umbod.core.groups.stores.composition import create_group_management
    from umbod.infrastructure import create_filesystem_namespace_management

    async def setup(lab):
        groups = create_group_management(lab.database)
        for group in ("readers", "editors"):
            await groups.register_group(RegisterGroup(group_id=group))
        shared = await create_filesystem_namespace_management(database=lab.database, issuer="https://issuer").create(
            CreateSharedNamespace(name="Shared reference", groups=[
                NamespaceGroupAccess(group_id="readers", access="read"),
                NamespaceGroupAccess(group_id="editors", access="read_write"),
            ]),
        )
        await lab.filesystem.runtime.reconcile()
        select_caller(lab.filesystem, "bob", ("editors",))
        async with Client(lab.server) as client:
            await client.call_tool("filesystem_upload", {
                "parent_id": str(shared.root_node_id), "name": "notes.txt",
                "metadata": {"content_type": "text/plain", "attributes": {}},
                "content": {"encoding": "utf-8", "text": "The meeting is on Monday."},
            })
        select_caller(lab.filesystem, "alice", ("writers", "readers"))  # Requests act as the caller selected last.
"""

import argparse
import asyncio
import importlib.util
import os
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import Mock

REPOSITORY = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPOSITORY / "umbod/api"), str(REPOSITORY / "umbod/api/src")]

import uvicorn  # noqa: E402
from fastmcp import FastMCP  # noqa: E402
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier  # noqa: E402

from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder, RecordingAuditSink, RecordingMetricsServerFactory  # noqa: E402
from tests.persistence_runtime import prepared_inmemory_runtime  # noqa: E402
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore  # noqa: E402
from tests.umbod.mcp.filesystem.conftest import FilesystemMcp, create_filesystem_server, filesystem_state  # noqa: E402
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults  # noqa: E402
from umbod.core.agent_behaviour import create_agent_behaviour_service  # noqa: E402
from umbod.core.connectors.native.runtime import ConnectorRuntime  # noqa: E402
from umbod.core.persistence import Database  # noqa: E402
from umbod.core.publishing.factories import create_connector_publishing_store  # noqa: E402
from umbod.core.system_settings import create_system_settings_service_with_defaults  # noqa: E402
from umbod.core.system_settings.models import UpdatePortableConnectorSettings  # noqa: E402
from umbod.logging import create_application_failure_signal  # noqa: E402
from umbod.mcp.administrator.application import build_administrator_mcp  # noqa: E402
from umbod.mcp.agent_behaviour.composition import register_agent_behaviour  # noqa: E402
from umbod.mcp.listeners import create_mcp_signals  # noqa: E402
from umbod.mcp.logging import McpAuditRecorder  # noqa: E402
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter  # noqa: E402
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink  # noqa: E402
from umbod.mcp.settings import MCPAppSettings, MCPSettings  # noqa: E402
from umbod.mcp.signals import McpInvocationPublisher  # noqa: E402
from umbod.mcp.telemetry import McpTelemetryDependencies  # noqa: E402
from umbod.mcp.tools import McpObservedToolRegistrar  # noqa: E402

LIFETIME_SECONDS = 900
TOKEN = "verify-mcp-lab"  # The same throwaway sign-in is in prompt.py and call_mcp.py.


@dataclass
class Lab:
    server: FastMCP
    database: Database
    filesystem: FilesystemMcp | None = None
    settings: MCPAppSettings | None = None


class _DiagnosticCaller:
    """The filesystem caller, as the diagnostics tools see their caller."""

    def __init__(self, filesystem: FilesystemMcp) -> None:
        self._filesystem = filesystem

    def capture(self) -> Any:
        return self._filesystem.callers.current.get().caller


@asynccontextmanager
async def ordinary() -> AsyncIterator[Lab]:
    """The test suite's in-memory filesystem server, plus agent diagnostics."""
    async with asynccontextmanager(filesystem_state.__wrapped__)() as files:
        filesystem = create_filesystem_server(files, filtered=True)
        signals = create_mcp_signals(Mock(), filesystem.metrics, Mock(), application_failures=create_application_failure_signal())
        register_agent_behaviour(
            filesystem.server, McpObservedToolRegistrar(filesystem.server, McpInvocationPublisher(signals)),
            create_agent_behaviour_service(filesystem.database), _DiagnosticCaller(filesystem), allow_local=False,
        )
        yield Lab(filesystem.server, filesystem.database, filesystem=filesystem)


@asynccontextmanager
async def administrator() -> AsyncIterator[Lab]:
    """The dedicated administrator server as the application builds it, with in-memory storage."""
    settings = MCPAppSettings(
        mcp=MCPSettings(auth_mode="single_test_user", metrics_enabled=False, downstream_discovery_enabled=False, _env_file=None),
        mcp_administrator={"hosting": "separate"}, _env_file=None,
    )
    persistence = await prepared_inmemory_runtime()
    try:
        runtime = ConnectorRuntime(
            connector_registrations=[], connector_tool_mappings=[],
            connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
            connector_publishing_store=await create_connector_publishing_store(persistence.database),
        )
        failures = create_application_failure_signal()
        telemetry = McpTelemetryDependencies(
            audit_recorder=McpAuditRecorder(RecordingAuditSink(), "verify-mcp", failures),
            metrics_recorder=RecordingApplicationMetricsRecorder(),
            invocation_log_sink=InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter()),
            metrics_server_factory=RecordingMetricsServerFactory(), application_failures=failures,
        )
        server = await build_administrator_mcp(settings, runtime, persistence, telemetry=telemetry)
        # There is no identity provider here, and draft authoring needs a verified identity,
        # so sign-in is replaced by a fixed token of a verified administrator.
        server.auth = StaticTokenVerifier(tokens={TOKEN: {
            "client_id": "verify-mcp", "scopes": [], "iss": "https://issuer", "sub": "alice",
            settings.admin_authentication.membership_claim: [settings.admin_authentication.required_membership],
        }})
        await create_system_settings_service_with_defaults(
            persistence.database, defaults=ConfiguredSystemSettingsDefaults(settings),
        ).set_portable_connectors_enabled("administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=True))
        yield Lab(server, persistence.database, settings=settings)
    finally:
        await persistence.shutdown()


async def run_setup(path: Path, lab: Lab) -> None:
    spec = importlib.util.spec_from_file_location("verify_mcp_setup", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Cannot load the setup file {path}.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    await module.setup(lab)


async def refresh_visibility(lab: Lab) -> None:
    """Which filesystem tools a caller is offered follows their permissions.

    The application refreshes that every second. Here it is ten times a second, so an agent
    prompted right after a file was created is offered the tools that file allows.
    """
    while lab.filesystem:
        await lab.filesystem.runtime.reconcile()
        await asyncio.sleep(0.1)


async def serve(kind: str, setup: Path | None) -> None:
    async with (ordinary() if kind == "ordinary" else administrator()) as lab:
        if setup:
            await run_setup(setup, lab)
        refreshing = asyncio.create_task(refresh_visibility(lab))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            app = uvicorn.Server(uvicorn.Config(lab.server.http_app(path="/mcp"), log_level="error", timeout_graceful_shutdown=3))
            print(f"URL http://127.0.0.1:{listener.getsockname()[1]}/mcp\nPID {os.getpid()}", flush=True)
            try:
                await asyncio.wait_for(app.serve(sockets=[listener]), LIFETIME_SECONDS)
            except TimeoutError:
                print("Stopped after the 15-minute limit.", flush=True)
            finally:
                refreshing.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", nargs="?", default="ordinary", choices=("ordinary", "administrator"))
    parser.add_argument("--setup", type=Path, help="Python file defining `async def setup(lab)`")
    arguments = parser.parse_args()
    asyncio.run(serve(arguments.kind, arguments.setup))


if __name__ == "__main__":
    main()
