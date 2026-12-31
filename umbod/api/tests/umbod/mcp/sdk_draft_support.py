from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AccessToken, AuthProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from mcp_types import TextContent
from starlette.applications import Starlette

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.application_failures import CapturingApplicationFailures
from tests.support.tool_exposure import seed_provider_exposure
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, IdentityRegistrations
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_DEFINITION_TABLE,
    ConnectorDefinitionStoreService,
    SaveConnectorDefinition,
)
from umbod.core.connectors.sdk.drafts.schema import (
    DRAFT_TABLE,
    REVISION_TABLE,
    DraftRow,
    RevisionRow,
)
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_CONNECTOR_TABLE,
    ManagedConnectorRow,
)
from umbod.core.persistence import (
    AllFields,
    Database,
    NoFilter,
    PersistenceRuntime,
    Query,
    Unordered,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings import (
    SystemSettingsService,
    create_system_settings_service_with_defaults,
)
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from umbod.core.tool_exposure import ExposureMode, ProviderExposureMap
from umbod.hosting.local.runtime import configure_local_runtime
from umbod.hosting.servers.administrator import build_administrator_app
from umbod.infrastructure import open_sdk_draft_validator
from umbod.mcp.auth.agent_tokens import create_public_managed_auth
from umbod.mcp.auth.factory import MCPAuthProvider, MCPAuthProviderFactory
from umbod.mcp.auth.group_scope import ALL_MCP_GROUPS, OneMcpGroup
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.logging.invocation.formatting import (
    StructuredMcpToolInvocationLogFormatter,
)
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.public_app import build_starlette_app, create_runtime_context
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry import McpTelemetryDependencies
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry

CREATE = "sdk_connector_create_draft"


SUBMIT = "sdk_connector_submit_revision"


APPLY = "admin_apply"


LOCAL_OAUTH_TOKEN = "test-issued-local-oauth-token"


ISSUER = "https://private-identity.example"


AUTHOR = "private-author-subject"


CLIENT_ID = "private-agent-client"


PROXY_PATH = "/mcp/proxies/sdk-draft-scope-test"


FIXTURE_DIRECTORY = (
    Path(__file__).resolve().parents[1] / "infrastructure/sdk_connectors/fixtures"
)


ISSUE_TRACKER_FIXTURE = FIXTURE_DIRECTORY / "issue_tracker.py"


SUBMISSION_FIXTURE = FIXTURE_DIRECTORY / "configuration_probe.py"


@dataclass(frozen=True)
class DraftHarness:
    app: Starlette
    settings: SystemSettingsService
    logs: InMemoryMcpToolInvocationLogSink
    database: Database
    failures: CapturingApplicationFailures

    async def managed_records(self) -> list[ManagedConnectorRow]:
        async with self.database.read_session() as session:
            return list(
                await session.find_many(
                    MANAGED_CONNECTOR_TABLE, Query(NoFilter(), AllFields(), Unordered())
                )
            )

    async def authoring_state(
        self,
    ) -> tuple[list[DraftRow], list[RevisionRow], list[ManagedConnectorRow]]:
        async with self.database.read_session() as session:
            drafts = list(
                await session.find_many(
                    DRAFT_TABLE, Query(NoFilter(), AllFields(), Unordered())
                )
            )
            revisions = list(
                await session.find_many(
                    REVISION_TABLE, Query(NoFilter(), AllFields(), Unordered())
                )
            )
        return drafts, revisions, await self.managed_records()

    async def set_enabled(self, enabled: bool) -> None:
        await self.settings.set_sdk_connectors_enabled(
            "administrator",
            UpdateSdkConnectorSettings(sdk_connectors_enabled=enabled),
        )

    def connect(self, token: str, path: str = "/mcp") -> Client:
        def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self.app), **kwargs
            )

        transport = StreamableHttpTransport(
            f"http://localhost{path}",
            headers={"Authorization": f"Bearer {token}"},
            httpx_client_factory=create_http_client,
        )
        return Client(transport, timeout=12, mode="legacy")


async def assert_submission_hidden(harness: DraftHarness, token: str) -> None:
    await harness.set_enabled(True)
    async with harness.connect("admin") as admin, harness.connect(token) as managed:
        source = SUBMISSION_FIXTURE.read_text(encoding="utf-8")
        draft = tool_payload(await admin.call_tool(CREATE, {"source": source}))
        revision = {key: draft[key] for key in ("draft_id", "revision_id")}
        before = await harness.authoring_state()
        assert SUBMIT not in {tool.name for tool in await managed.list_tools()}
        denied = await managed.call_tool(SUBMIT, revision, raise_on_error=False)
        assert denied.is_error and denied.structured_content is None
        assert isinstance(denied.content[0], TextContent)
        assert denied.content[0].text == f"Authorization failed for tool '{SUBMIT}': not found or not authorized"
        assert await harness.authoring_state() == before
        submitted = tool_payload(await admin.call_tool(SUBMIT, revision))
        assert submitted["revision_id"] == revision["revision_id"]
        assert submitted["status"] == "inactive"


def token_claims(issuer: str, subject: str, *, administrator: bool) -> dict[str, Any]:
    return {
        "client_id": CLIENT_ID,
        "scopes": [],
        "iss": issuer,
        "sub": subject,
        "groups": ["umbod-admins"] if administrator else ["members"],
    }


class GroupScopedTokenVerifier(StaticTokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await super().verify_token(token)
        if verified is None:
            return None
        scope = (
            OneMcpGroup(kind="one", group_id="engineering")
            if token == "scoped_admin"
            else ALL_MCP_GROUPS
        )
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=scope)


@asynccontextmanager
async def draft_harness(
    monkeypatch: pytest.MonkeyPatch,
    *,
    surface: Literal[
        "administrator", "public", "proxy", "separate_public"
    ] = "administrator",
    mode: ExposureMode | ProviderExposureMap = "direct",
    authentication: MCPAuthProvider | None = None,
    configured_settings: MCPAppSettings | None = None,
    identities: IdentityRegistrations = DEFAULT_IDENTITIES,
) -> AsyncIterator[DraftHarness]:
    persistence = await prepared_inmemory_runtime()
    if isinstance(mode, dict):
        await seed_provider_exposure(persistence.database, mode)
    settings = configured_settings or MCPAppSettings(
        mcp=MCPSettings(
            metrics_enabled=False,
            downstream_discovery_enabled=False,
            _env_file=None,
            tool_exposure_default_mode=mode if isinstance(mode, str) else "direct",
        ),
        mcp_administrator={
            "hosting": "separate"
            if surface in {"administrator", "separate_public"}
            else "shared"
        },
        _env_file=None,
    )
    logs = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
    provider = (
        authentication
        if authentication is not None
        else GroupScopedTokenVerifier(
            tokens={
                "admin": token_claims(ISSUER, AUTHOR, administrator=True),
                "scoped_admin": token_claims(ISSUER, AUTHOR, administrator=True),
                "member": token_claims(ISSUER, "member", administrator=False),
                "former_admin": token_claims(ISSUER, AUTHOR, administrator=False),
                "other_subject": token_claims(
                    ISSUER, "other-subject", administrator=True
                ),
                "missing_issuer": {
                    "client_id": CLIENT_ID,
                    "scopes": [],
                    "sub": AUTHOR,
                    "groups": ["umbod-admins"],
                },
            }
        )
    )
    failures = CapturingApplicationFailures()
    telemetry = replace(
        create_configured_mcp_telemetry(settings),
        invocation_log_sink=logs,
        application_failures=failures,
    )
    try:
        if surface == "administrator":
            if configured_settings is None:

                def create_provider(
                    _factory: MCPAuthProviderFactory,
                    _settings: MCPAppSettings,
                    _base_url: str,
                ) -> MCPAuthProvider:
                    return provider

                monkeypatch.setattr(
                    MCPAuthProviderFactory, "create_for_base_url", create_provider
                )
            app = await build_administrator_app(
                settings, persistence, telemetry=telemetry, api_base_url="", registry=identities.registry
            )
        else:
            public_provider = (
                create_public_managed_auth(
                    provider, persistence.database, identities
                )
                if configured_settings is None
                else authentication or MCPAuthProviderFactory().create(settings)
            )
            assert public_provider is not None
            app = await public_app(
                settings,
                persistence,
                public_provider,
                telemetry,
                with_proxy=surface == "proxy",
            )
        service = create_system_settings_service_with_defaults(
            persistence.database, defaults=ConfiguredSystemSettingsDefaults(settings)
        )
        async with app.router.lifespan_context(app):
            yield DraftHarness(app, service, logs, persistence.database, failures)
    finally:
        await persistence.shutdown()


async def public_app(
    settings: MCPAppSettings,
    persistence: PersistenceRuntime,
    provider: AuthProvider,
    telemetry: McpTelemetryDependencies,
    *,
    with_proxy: bool,
) -> Starlette:
    if with_proxy:
        await ConnectorDefinitionStoreService(
            persistence.database, CONNECTOR_DEFINITION_TABLE
        ).save(
            SaveConnectorDefinition(
                definition=NoAuthConnectorDefinition(
                    connector_id="scope-test",
                    display_name="Scope test",
                    tool_name_prefix="scope_test",
                    endpoint_url="https://scope.example.test/mcp",
                    public_path=PROXY_PATH,
                )
            ),
        )
        await (
            await create_connector_publishing_store(persistence.database)
        ).publish_connector("scope-test")
    config = PublicAppConfig(
        settings=settings,
        group_permission_runtime_state=None,
        api_base_url=None,
        persistence_runtime=persistence,
        auth_provider=provider,
        telemetry=telemetry,
    )
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    context = await create_runtime_context(
        config,
        downstream_client_factory=await create_configured_downstream_client_factory(
            settings, persistence.database, ciphers=ciphers
        ),
        ciphers=ciphers,
    )
    return await build_starlette_app(context)


def tool_payload(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error
    assert result.structured_content is not None
    return result.structured_content


@asynccontextmanager
async def packaged_setup_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    enabled: bool = True,
) -> AsyncIterator[tuple[DraftHarness, Client, MCPAppSettings]]:
    settings = configure_local_runtime(tmp_path, 3197, 4371, False, log_level="INFO")
    provider = MCPAuthProviderFactory().create(settings)
    assert isinstance(provider, SingleTestUserOAuthProvider)
    provider.access_tokens[LOCAL_OAUTH_TOKEN] = AccessToken(
        token=LOCAL_OAUTH_TOKEN, client_id=CLIENT_ID, scopes=[]
    )
    async with (
        draft_harness(
            monkeypatch,
            surface="public",
            configured_settings=settings,
            authentication=provider,
        ) as harness,
        harness.connect(LOCAL_OAUTH_TOKEN) as client,
    ):
        await harness.set_enabled(enabled)
        yield harness, client, settings


class _IssueTrackerPackage:
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8").replace(
            'configuration={"type": "object",',
            'configuration={"type": "object", "additionalProperties": False,',
        )}


async def install_issue_tracker(database: Database) -> None:
    package = InstalledPackage("issue-tracker", "/private/issue_tracker.dist-info", ("issue_tracker",))
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        result = await reconcile_installed(database, InstalledSelection(1, (package,)), validator, _IssueTrackerPackage())
    assert result is ReconcileResult.APPLIED


def prepare_arguments(connector_id: str, revision_id: str) -> dict[str, Any]:
    return {
        "operation": "configure",
        "connector": {"connector_kind": "sdk", "connector_id": connector_id},
        "expected_revision": revision_id,
        "idempotency_key": str(uuid4()),
        "configuration": {
            "http_targets": [
                {
                    "target_id": "tracker",
                    "origin": "HTTPS://API.example.test/",
                    "authentication_type": "bearer",
                }
            ]
        },
    }


def setup_request(proposal: dict[str, Any]) -> dict[str, Any]:
    operation = (
        "prepare_connector_setup"
        if proposal.get("operation") == "create"
        else "update_connector_configuration"
    )
    return {"request": {"operation": operation, "proposal": proposal}}
