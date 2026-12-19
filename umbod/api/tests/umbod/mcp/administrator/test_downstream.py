from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.personal_oauth_setup import SETUP_CALLBACK, install_setup_validation
from umbod.core.administrator import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.capabilities.tools.names import PublicToolIdentitySource
from umbod.core.connectors.downstream_mcp.catalog import DownstreamConnectorCatalogLifecycle
from umbod.core.connectors.downstream_mcp.endpoint_access import (
    AnonymousAccessRejected, AnonymousInitializationSucceeded, AnonymousMcpInitialization,
    CheckMcpEndpointAccess, EndpointAccessInconclusive, McpEndpointAccessCheck,
)
from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.management.unit_of_work import DiscoveryActivationConflict
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition, ConnectorUnhealthy, DiscoveredPrompt, DiscoveryFailed, DiscoverySucceeded,
    NoAuthConnectorDefinition, NoAuthCredentialState, OAuthConnectorDefinition, OAuthCredentialState,
    StaticBearerConnectorDefinition, StaticBearerCredentialState, ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization import PersonalOAuthProviderUnsupported
from umbod.core.connectors.downstream_mcp.personal.oauth.metadata import (
    PersonalOAuthIssuerSelectionRequired, PersonalOAuthMetadataProvider,
)
from umbod.core.connectors.downstream_mcp.probe import DownstreamDiscovery
from umbod.core.connectors.downstream_mcp.stores import (
    DownstreamMcpStores, SaveConnectorDefinition, SaveConnectorHealth, SaveCredential,
)
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.responses import OperationState, RetryAdvice
from umbod.mcp.administrator.downstream import DownstreamOperations
from umbod.mcp.connector_setup_contracts import DownstreamReference
from umbod.mcp.responses.progress import operation_progress_context, operation_started
from umbod.mcp.tools.errors import BuiltinToolRejected

pytestmark = pytest.mark.asyncio
ADMIN = AdministratorPrincipal(memberships=("administrator",))
CONNECTOR = DownstreamReference(connector_kind="downstream_mcp", connector_id="reports")
ENDPOINT = "https://reports.example/mcp"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
SECRET = "secret-sentinel"
NONE = NoAuthConnectorDefinition(connector_id="reports", display_name="Reports", endpoint_url=ENDPOINT)
STATIC = StaticBearerConnectorDefinition(connector_id="reports", display_name="Reports", endpoint_url=ENDPOINT)
SHARED = OAuthConnectorDefinition(connector_id="reports", display_name="Reports", endpoint_url=ENDPOINT)
PERSONAL = OAuthConnectorDefinition(
    connector_id="reports", display_name="Reports", endpoint_url=ENDPOINT, authorization_mode="personal",
)
BEARER = StaticBearerCredentialState(connector_id="reports", bearer_token=SecretStr(SECRET))


@dataclass(frozen=True)
class Harness:
    operations: DownstreamOperations
    stores: DownstreamMcpStores
    initialization: AsyncMock
    metadata: AsyncMock
    discovery: AsyncMock

    async def save(self, definition: ConnectorDefinition) -> None:
        await self.stores.definitions.save(SaveConnectorDefinition(definition=definition))


@pytest_asyncio.fixture
async def harness() -> Harness:
    database = create_inmemory_runtime().database
    stores = await create_downstream_mcp_stores_for_test("test-encryption", database)
    queries = DownstreamConnectorQueries(
        stores.definitions, stores.credentials, stores.catalogs, stores.health, await create_connector_publishing_store(database),
    )
    initialization = AsyncMock(spec=AnonymousMcpInitialization)
    metadata = AsyncMock(spec=PersonalOAuthMetadataProvider)
    discovery = AsyncMock(spec=DownstreamDiscovery)
    identities = AsyncMock(spec=PublicToolIdentitySource)
    identities.identities.return_value = ()

    @asynccontextmanager
    async def open_check() -> AsyncIterator[McpEndpointAccessCheck]:
        yield McpEndpointAccessCheck(initialization, metadata)

    operations = DownstreamOperations(
        AdministratorAccess("administrator"), queries, stores.personal_oauth_setup, SETUP_CALLBACK,
        open_check, DownstreamConnectorCatalogLifecycle(discovery, stores.unit_of_work, queries, identities),
    )
    return Harness(operations, stores, initialization, metadata, discovery)


@pytest.mark.parametrize("operation", ["authentication", "connectivity", "refresh"])
async def test_non_admin_cannot_check_even_a_missing_connector(harness: Harness, operation: str) -> None:
    with pytest.raises(AdministratorAccessDenied):
        await getattr(harness.operations, operation)(AdministratorPrincipal(memberships=()), CONNECTOR)
    harness.initialization.initialize.assert_not_awaited()
    harness.discovery.discover.assert_not_awaited()


@pytest.mark.parametrize("operation", ["authentication", "connectivity", "refresh"])
async def test_missing_connector_is_rejected_before_work(harness: Harness, operation: str) -> None:
    with operation_progress_context() as progress:
        operation_started()
        with pytest.raises(BuiltinToolRejected) as error:
            await getattr(harness.operations, operation)(ADMIN, CONNECTOR)
    assert error.value.details.code == "downstream_connector_unavailable"
    assert progress.state == OperationState.NOT_STARTED
    harness.initialization.initialize.assert_not_awaited()
    harness.discovery.discover.assert_not_awaited()


@pytest.mark.parametrize("definition,expected", [(NONE, "not_required"), (STATIC, "credential_required"), (SHARED, "authorization_required")])
async def test_authentication_without_saved_credential(harness: Harness, definition: ConnectorDefinition, expected: str) -> None:
    await harness.save(definition)
    result = await harness.operations.authentication(ADMIN, CONNECTOR)
    assert result.status == expected
    assert result.auth_type == definition.auth_type
    assert result.authorization_mode == "shared"
    assert result.health.status == "unknown"
    harness.initialization.initialize.assert_not_awaited()
    harness.discovery.discover.assert_not_awaited()


@pytest.mark.parametrize("document,expected", [
    ('{"endpoint_url":"https://reports.example/mcp"}', "authorization_required"),
    ('{"endpoint_url":"https://reports.example/mcp","tokens":{"access_token":"secret-sentinel","token_type":"Bearer"}}', "authorized"),
    ('{"endpoint_url":"https://other.example/mcp","tokens":{"access_token":"secret-sentinel","token_type":"Bearer"}}', "unknown"),
    (SECRET, "unknown"),
])
async def test_shared_authentication_requires_local_tokens_for_current_endpoint(harness: Harness, document: str, expected: str) -> None:
    await harness.save(SHARED)
    await harness.stores.credentials.save(SaveCredential(credential=OAuthCredentialState(
        connector_id="reports", authorization=SecretStr(document),
    )))
    assert await harness.operations.queries.credential_configured(SHARED)
    result = await harness.operations.authentication(ADMIN, CONNECTOR)
    assert result.status == expected
    assert SECRET not in result.model_dump_json()


@pytest.mark.parametrize("validated,expected", [(True, "per_user"), (False, "setup_required")])
async def test_personal_status_uses_current_setup(harness: Harness, validated: bool, expected: str) -> None:
    await harness.save(PERSONAL)
    if validated:
        await install_setup_validation(harness.stores, "reports")
    credentials = AsyncMock(spec=harness.stores.credentials)
    stores = harness.stores
    queries = DownstreamConnectorQueries(stores.definitions, credentials, stores.catalogs, stores.health, AsyncMock())
    operations = replace(harness.operations, queries=queries)
    assert not await queries.credential_configured(PERSONAL)
    result = await operations.authentication(ADMIN, CONNECTOR)
    credentials.get.assert_not_awaited()
    assert result.model_dump() == {
        "connector": CONNECTOR.model_dump(), "auth_type": "oauth", "authorization_mode": "personal",
        "status": expected, "health": {"status": "unknown"},
    }


async def test_static_readiness_does_not_return_credentials_or_health_diagnostics(harness: Harness) -> None:
    await harness.save(STATIC)
    await harness.stores.credentials.save(SaveCredential(credential=BEARER))
    await harness.stores.health.save(SaveConnectorHealth(health=ConnectorUnhealthy(
        connector_id="reports", checked_at=NOW, reason=SECRET,
    )))
    result = await harness.operations.authentication(ADMIN, CONNECTOR)
    assert result.status == "configured"
    assert result.health.model_dump() == {"status": "unhealthy", "checked_at": NOW}
    assert SECRET not in result.model_dump_json()


@pytest.mark.parametrize("initialization", [
    AnonymousInitializationSucceeded(), AnonymousAccessRejected(status_code=401), AnonymousAccessRejected(status_code=403),
])
async def test_anonymous_probe_projects_only_evidence(harness: Harness, initialization: AnonymousInitializationSucceeded | AnonymousAccessRejected) -> None:
    await harness.save(STATIC)
    await harness.stores.credentials.save(SaveCredential(credential=BEARER))
    harness.initialization.initialize.return_value = initialization
    harness.metadata.discover.return_value = PersonalOAuthIssuerSelectionRequired(
        endpoint_url=ENDPOINT, issuer_urls=(f"https://{SECRET}.example", "https://other.example"),
    )
    result = await harness.operations.connectivity(ADMIN, CONNECTOR)
    harness.initialization.initialize.assert_awaited_once_with(CheckMcpEndpointAccess(endpoint_url=ENDPOINT))
    assert result.model_dump() == {
        "connector": CONNECTOR.model_dump(), "anonymous_initialization": initialization.model_dump(),
        "oauth": {"kind": "oauth_discovered"},
    }


async def test_rejection_does_not_imply_oauth(harness: Harness) -> None:
    await harness.save(NONE)
    harness.initialization.initialize.return_value = AnonymousAccessRejected(status_code=401)
    harness.metadata.discover.side_effect = PersonalOAuthProviderUnsupported(SECRET)
    result = await harness.operations.connectivity(ADMIN, CONNECTOR)
    assert result.oauth.kind == "oauth_not_confirmed"
    assert SECRET not in result.model_dump_json()


async def test_failed_probe_does_not_leak_remote_error(harness: Harness) -> None:
    await harness.save(NONE)
    harness.initialization.initialize.side_effect = RuntimeError(SECRET)
    with pytest.raises(BuiltinToolRejected) as error:
        await harness.operations.connectivity(ADMIN, CONNECTOR)
    assert error.value.details.code == "downstream_connectivity_unavailable"
    assert SECRET not in error.value.details.model_dump_json()
    assert error.value.__context__ is None


async def test_inconclusive_probe_does_not_fetch_metadata(harness: Harness) -> None:
    await harness.save(NONE)
    harness.initialization.initialize.return_value = EndpointAccessInconclusive(reason="unsafe_destination")
    result = await harness.operations.connectivity(ADMIN, CONNECTOR)
    assert result.anonymous_initialization == EndpointAccessInconclusive(reason="unsafe_destination")
    assert result.oauth.kind == "oauth_not_checked"
    harness.metadata.discover.assert_not_awaited()


async def test_unsupported_endpoint_does_not_leak_query_or_attempt_fallback(harness: Harness) -> None:
    await harness.save(NONE.model_copy(update={"endpoint_url": f"{ENDPOINT}?key={SECRET}"}))
    with pytest.raises(BuiltinToolRejected) as error:
        await harness.operations.connectivity(ADMIN, CONNECTOR)
    assert error.value.details.code == "downstream_endpoint_unsupported"
    assert SECRET not in error.value.details.model_dump_json()
    harness.initialization.initialize.assert_not_awaited()


@pytest.mark.parametrize("definition,expected", [(PERSONAL, "personal_discovery_required"), (STATIC, "downstream_credentials_required")])
async def test_ineligible_connector_rejected_before_refresh(harness: Harness, definition: ConnectorDefinition, expected: str) -> None:
    await harness.save(definition)
    with pytest.raises(BuiltinToolRejected) as error:
        await harness.operations.refresh(ADMIN, CONNECTOR)
    assert error.value.details.code == expected
    harness.discovery.discover.assert_not_awaited()


async def test_refresh_projects_committed_counts_only(harness: Harness) -> None:
    await harness.save(STATIC)
    await harness.stores.credentials.save(SaveCredential(credential=BEARER))
    harness.discovery.discover.return_value = DiscoverySucceeded(snapshot=ToolCatalogSnapshot(
        connector_id="reports", discovered_at=NOW, tools=(),
        prompts=(DiscoveredPrompt(name="report", title="Report", description=SECRET),),
    ))
    result = await harness.operations.refresh(ADMIN, CONNECTOR)
    assert result.model_dump() == {
        "connector": CONNECTOR.model_dump(), "discovered_at": NOW, "tools": 0, "prompts": 1,
        "resources": 0, "resource_templates": 0,
    }
    assert harness.discovery.discover.await_args.args[0].credential == BEARER
    status = await harness.operations.authentication(ADMIN, CONNECTOR)
    assert status.health.model_dump() == {"status": "healthy", "checked_at": NOW}


@pytest.mark.parametrize("failure,expected", [
    (DiscoveryFailed(connector_id="reports", attempted_at=NOW, reason=SECRET), "downstream_discovery_failed"),
    (RuntimeError(SECRET), "downstream_discovery_failed"),
    (DiscoveryActivationConflict(SECRET), "downstream_activation_conflict"),
    (ObsoleteDownstreamCatalogError(SECRET), "downstream_discovery_conflict"),
])
async def test_failed_or_conflicting_discovery_redacts_diagnostics(harness: Harness, failure: DiscoveryFailed | Exception, expected: str) -> None:
    await harness.save(NONE)
    await harness.stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id="reports")))
    harness.discovery.discover.side_effect = [failure]
    with operation_progress_context() as progress:
        operation_started()
        with pytest.raises(BuiltinToolRejected) as error:
            await harness.operations.refresh(ADMIN, CONNECTOR)
    assert progress.state == (OperationState.COMPLETED if isinstance(failure, DiscoveryFailed) else OperationState.UNKNOWN)
    assert error.value.details.code == expected
    assert error.value.retry == RetryAdvice.INSPECT_BEFORE_RETRY
    assert error.value.__context__ is None
    assert SECRET not in error.value.details.model_dump_json()
