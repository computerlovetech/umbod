import pytest

from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.core.connectors.downstream_mcp.models import StaticBearerCredentialState
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, SaveCredential
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.settings import APISettings

@pytest.mark.parametrize('configured_secret', ['', 'explicit-secret', ' \t'])
@pytest.mark.asyncio
async def test_rest_written_credential_is_readable_by_runtime_store(configured_secret: str) -> None:
    settings = APISettings(
        connector_store={'type': 'inmemory'},
        connector_security={'configuration_secret': configured_secret},
    )
    runtime = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        await runtime.readiness.ensure_ready()
        api_store = ConnectorApiDependencyFactories.from_settings(settings, runtime).downstream_mcp_credential_store.create()
        await api_store.save(SaveCredential(credential=StaticBearerCredentialState(connector_id='alpha', bearer_token='bearer-secret')))
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        stores = await create_downstream_mcp_stores(
            ciphers.downstream_mcp, runtime.database,
            oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
        )
        runtime_store = stores.credentials
        assert api_store is not runtime_store
        result = await runtime_store.get(ConnectorIdQuery(connector_id='alpha'))
        assert isinstance(result, CredentialFound)
        assert isinstance(result.credential, StaticBearerCredentialState)
        assert result.credential.bearer_token.get_secret_value() == 'bearer-secret'
    finally:
        await runtime.shutdown()

@pytest.mark.asyncio
async def test_inmemory_downstream_stores_share_application_runtime_state() -> None:
    settings = APISettings(connector_store={'type': 'inmemory'})
    runtime = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        await runtime.readiness.ensure_ready()
        factory = ConnectorApiDependencyFactories.from_settings(settings, runtime).downstream_mcp_credential_store
        first_store = factory.create()
        second_store = factory.create()
        assert first_store is not second_store
        await first_store.save(SaveCredential(credential=StaticBearerCredentialState(connector_id='alpha', bearer_token='bearer-secret')))
        result = await second_store.get(ConnectorIdQuery(connector_id='alpha'))
        assert isinstance(result, CredentialFound)
    finally:
        await runtime.shutdown()
