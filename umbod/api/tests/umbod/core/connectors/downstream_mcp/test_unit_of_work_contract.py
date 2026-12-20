from umbod.core.connectors.downstream_mcp.stores.personal_oauth_setup import PersonalOAuthSetupStoreService
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from dataclasses import replace
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey, SetPersonalConnectionEnabled, InMemoryPersonalConnectionStore
from umbod.core.connectors.downstream_mcp.management import DeleteDownstreamConnectorAggregate
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.downstream_mcp.management.unit_of_work import DiscoveryActivationConflict
from umbod.core.connectors.downstream_mcp.management.unit_of_work import ApplyDiscoveredCatalog, DeleteCatalog, InvalidateDownstreamConnectorAggregate
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamPublicPathConflictError
from umbod.core.connectors.downstream_mcp.models import ConnectorUnhealthy
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.activation import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.connectors.downstream_mcp.management import InMemoryDownstreamConnectorUnitOfWork, utc_clock
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_DEFINITION_TABLE, CONNECTOR_HEALTH_TABLE, ConnectorDefinitionStoreService, ConnectorHealthStoreService, EncryptedCredentialStoreService, TOOL_CATALOG_TABLE, ToolCatalogStoreService
from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import (
    AggregateHarness as AggregateHarness,
    Harness as Harness,
    _command,
    _database_harness,
)
from umbod.core.persistence import Database
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
import pytest
import pytest_asyncio
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.models import ConnectorHealthy, DiscoveredToolWithoutOutputSchema, StaticBearerConnectorDefinition, StaticBearerCredentialState, ToolCatalogSnapshot, ToolIdentity
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, ToolCatalogFound
from umbod.core.connectors.downstream_mcp.management import CreateDownstreamConnectorAggregate, PreservePublication, ReconcileActivation, ReplaceCatalog, ReplaceCredential, ReplaceDownstreamConnectorAggregate, ReplaceHealth, UnpublishConnector, UpdateDownstreamConnectorMetadata

async def _inmemory(fault: Callable[[str], None]) -> AggregateHarness:
    from umbod.core.connectors.downstream_mcp.stores.personal_oauth_configurations import EncryptedPersonalOAuthConfigurationStore

    from umbod.core.connectors.downstream_mcp.stores.personal_tool_policies import PersonalToolPolicyStoreService
    from umbod.core.connectors.downstream_mcp.stores.personal_runtime_authorizations import SavedOAuthPersonalBindingPolicy
    from umbod.core.connectors.downstream_mcp.stores.personal_tool_access import EncryptedPersonalToolAccessStore

    definition_database = create_inmemory_runtime().database
    personal_policies = PersonalToolPolicyStoreService(definition_database, utc_clock, fault)
    cipher = AuthenticatedTextCipher('unit-of-work-secret')
    personal_access = EncryptedPersonalToolAccessStore(definition_database, cipher, SavedOAuthPersonalBindingPolicy(cipher))
    definitions = ConnectorDefinitionStoreService(definition_database, CONNECTOR_DEFINITION_TABLE)
    configurations = EncryptedPersonalOAuthConfigurationStore(definition_database, AuthenticatedTextCipher('unit-of-work-secret'))
    credentials = EncryptedCredentialStoreService(create_inmemory_runtime().database, CONNECTOR_CREDENTIAL_TABLE, AuthenticatedTextCipher('unit-of-work-secret'))
    catalogs = ToolCatalogStoreService(create_inmemory_runtime().database, TOOL_CATALOG_TABLE)
    health = ConnectorHealthStoreService(create_inmemory_runtime().database, CONNECTOR_HEALTH_TABLE)
    database = create_inmemory_runtime().database
    activations = CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE)
    publishing = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    personal = InMemoryPersonalConnectionStore()
    events = DatabaseEventStream(create_inmemory_runtime().database)
    setup = PersonalOAuthSetupStoreService(definition_database, AuthenticatedTextCipher('unit-of-work-secret'), utc_clock)
    return Harness(InMemoryDownstreamConnectorUnitOfWork(definitions, credentials, catalogs, health, activations, publishing, fault, personal, configurations, personal_policies, personal_access, events, setup), definitions, credentials, catalogs, health, publishing, activations, personal, events, setup)

async def _database_inmemory(fault: Callable[[str], None]) -> AggregateHarness:
    return await _database_harness((await prepared_inmemory_runtime()).database, fault)


@pytest_asyncio.fixture
async def shared_database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()

@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_atomic_create_persists_complete_aggregate(factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]]) -> None:
    harness = await factory(lambda phase: None)
    await harness.unit_of_work.create(_command())
    query = ConnectorIdQuery(connector_id='alpha')
    assert (await harness.definitions.get(query)).found is True
    credential = await harness.credentials.get(query)
    assert isinstance(credential, CredentialFound)
    assert credential.credential.bearer_token.get_secret_value() == 'secret-token'
    assert isinstance(await harness.catalogs.get(query), ToolCatalogFound)
    assert (await harness.health.get(query)).found is True

@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize('failed_phase', ('definition', 'credential', 'catalog', 'health', 'activation', 'event'))
@pytest.mark.asyncio
async def test_create_failure_at_each_phase_rolls_back_all_state(factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]], failed_phase: str) -> None:

    def fail(phase: str) -> None:
        if phase == failed_phase:
            raise RuntimeError(f'injected {phase} failure')
    harness = await factory(fail)
    with pytest.raises(RuntimeError, match=f'injected {failed_phase} failure'):
        await harness.unit_of_work.create(_command())
    query = ConnectorIdQuery(connector_id='alpha')
    assert (await harness.definitions.get(query)).found is False
    assert (await harness.credentials.get(query)).found is False
    assert (await harness.catalogs.get(query)).found is False
    assert (await harness.health.get(query)).found is False

@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("failed_phase", ("none", "credential", "definition", "publication"))
@pytest.mark.asyncio
async def test_connector_deletion_personal_cleanup_is_atomic(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    failed_phase: str,
) -> None:
    deleting = False

    def fault(phase: str) -> None:
        if deleting and phase == failed_phase:
            raise RuntimeError("delete failed")

    harness = await factory(fault)
    await harness.unit_of_work.create(_command())
    keys = tuple(PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject=owner), connector_id="alpha") for owner in ("one", "two"))
    before = tuple([await harness.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True)) for key in keys])
    deleting = True
    command = DeleteDownstreamConnectorAggregate(connector_id="alpha")
    if failed_phase == "none":
        await harness.unit_of_work.delete(command)
        for key in keys:
            assert not (await harness.personal_connections.get(key)).enabled
        assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    else:
        with pytest.raises(RuntimeError, match="delete failed"):
            await harness.unit_of_work.delete(command)
        assert tuple([await harness.personal_connections.get(key) for key in keys]) == before
        assert (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found


def _published_prefix_command(connector_id: str, tool_name_prefix: str) -> CreateDownstreamConnectorAggregate:
    checked_at = datetime(2026, 1, 2, tzinfo=UTC)
    return CreateDownstreamConnectorAggregate(definition=StaticBearerConnectorDefinition(connector_id=connector_id, display_name=connector_id.title(), tool_name_prefix=tool_name_prefix, capability_description=f'Manage {connector_id} tools', endpoint_url=f'https://{connector_id}.test/mcp'), credential=ReplaceCredential(credential=StaticBearerCredentialState(connector_id=connector_id, bearer_token='secret-token')), catalog=ReplaceCatalog(snapshot=ToolCatalogSnapshot(connector_id=connector_id, discovered_at=checked_at, tools=(DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id=connector_id, downstream_name='search'), title='Search', description='Search', input_schema={'type': 'object'}),))), health=ReplaceHealth(health=ConnectorHealthy(connector_id=connector_id, checked_at=checked_at)), activation=ReconcileActivation(operation_names=('search',)), publication=PreservePublication())

@pytest.mark.asyncio
async def test_concurrent_prefix_updates_commit_only_one_conflicting_claim(shared_database: Database) -> None:
    first = await _database_harness(shared_database, lambda phase: None)
    second = await _database_harness(shared_database, lambda phase: None)
    alpha = _published_prefix_command('alpha', 'Alpha')
    beta = _published_prefix_command('beta', 'Beta')
    await first.unit_of_work.create(alpha)
    await first.unit_of_work.create(beta)
    await first.publishing.publish_connector('alpha')
    await first.publishing.publish_connector('beta')
    results = await asyncio.gather(first.unit_of_work.update_metadata(UpdateDownstreamConnectorMetadata(connector_id=alpha.definition.connector_id, changes={"tool_name_prefix": "Shared"}, native_identities=())), second.unit_of_work.update_metadata(UpdateDownstreamConnectorMetadata(connector_id=beta.definition.connector_id, changes={"tool_name_prefix": "Shared"}, native_identities=())), return_exceptions=True)
    assert sum(isinstance(result, StaticBearerConnectorDefinition) for result in results) == 1
    assert sum((isinstance(result, PublicToolNameConflictError) for result in results)) == 1
    stored_alpha = await first.definitions.get(ConnectorIdQuery(connector_id='alpha'))
    stored_beta = await first.definitions.get(ConnectorIdQuery(connector_id='beta'))
    assert {stored_alpha.definition.tool_name_prefix, stored_beta.definition.tool_name_prefix} in ({'Shared', 'Alpha'}, {'Shared', 'Beta'})


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_stale_probe_cannot_restore_a_previous_connection(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    harness = await factory(lambda phase: None)
    created = _published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    pending = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
        native_identities=(), definition=created.definition, credential=created.credential,
        catalog=created.catalog, health=created.health, activation=created.activation, publication=created.publication,
    )
    changed = created.definition.model_copy(update={"endpoint_url": "https://new.test/mcp"})
    await harness.unit_of_work.replace(pending.model_copy(update={"definition": changed}))
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.replace(pending)
    assert (await harness.unit_of_work.admit_discovery("alpha")).definition == changed


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ("metadata", "path", "namespace", "event"))
async def test_interrupted_combined_save_cannot_replace_the_working_aggregate(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]], interruption: str,
) -> None:
    saving = False

    def fault(phase: str) -> None:
        if saving and interruption == "event" and phase == "event":
            raise RuntimeError("event failed")

    harness = await factory(fault)
    created = _published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    await harness.publishing.publish_connector("alpha")
    retired = CapabilityRef(connector_kind="downstream_mcp", connector_id="alpha", capability_kind="tool", capability_key="retired")
    await harness.activations.set_status(retired, ActivationStatus.ENABLED)
    checked_at = datetime(2026, 2, 1, tzinfo=UTC)
    pending = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
        native_identities=(),
        definition=created.definition.model_copy(update={
            "display_name": "Rejected", "endpoint_url": "https://new.test/mcp", "public_path": "/mcp/proxies/beta",
            "tool_name_prefix": "Claimed",
        }),
        credential=ReplaceCredential(credential=StaticBearerCredentialState(connector_id="alpha", bearer_token="replacement")),
        catalog=ReplaceCatalog(snapshot=created.catalog.snapshot.model_copy(update={"discovered_at": checked_at})),
        health=ReplaceHealth(health=ConnectorHealthy(connector_id="alpha", checked_at=checked_at)),
        activation=created.activation, publication=UnpublishConnector(),
    )
    if interruption == "metadata":
        await harness.unit_of_work.update_metadata(UpdateDownstreamConnectorMetadata(
            connector_id="alpha", changes={"display_name": "Concurrent"}, native_identities=(),
        ))
    if interruption == "path":
        await harness.unit_of_work.create(_published_prefix_command("beta", "Beta"))
    if interruption == "namespace":
        await harness.unit_of_work.create(_published_prefix_command("gamma", "Claimed"))
        await harness.publishing.publish_connector("gamma")
    before = await harness.unit_of_work.admit_discovery("alpha")
    query = ConnectorIdQuery(connector_id="alpha")
    health = await harness.health.get(query)
    catalog = await harness.catalogs.get(query)
    expected = {
        "metadata": DownstreamConnectorConflictError, "path": DownstreamPublicPathConflictError,
        "namespace": PublicToolNameConflictError, "event": RuntimeError,
    }
    saving = True
    with pytest.raises(expected[interruption]):
        await harness.unit_of_work.replace(pending)
    assert await harness.unit_of_work.admit_discovery("alpha") == before
    assert await harness.health.get(query) == health
    assert await harness.activations.get_status(retired) == ActivationStatus.ENABLED
    assert await harness.catalogs.get(query) == catalog
    assert await harness.publishing.is_published("alpha")


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_metadata_write_preserves_configuration_changed_after_command_creation(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    harness = await factory(lambda phase: None)
    created = _published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    metadata = UpdateDownstreamConnectorMetadata(
        connector_id="alpha", changes={"display_name": "Renamed Alpha"}, native_identities=(),
    )
    replacement = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
        native_identities=(),
        definition=created.definition.model_copy(update={"endpoint_url": "https://new.test/mcp"}),
        credential=created.credential,
        catalog=created.catalog,
        health=created.health,
        activation=created.activation,
        publication=created.publication,
    )
    await harness.unit_of_work.replace(replacement)

    updated = await harness.unit_of_work.update_metadata(metadata)

    assert updated == replacement.definition.model_copy(update={"display_name": "Renamed Alpha"})


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("interruption", ("discovery_failure", "authorization_invalidation"))
@pytest.mark.asyncio
async def test_reconnect_preserves_tool_choices(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    interruption: str,
) -> None:
    harness = await factory(lambda phase: None)
    command = _published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(command)
    await harness.publishing.publish_connector("alpha")
    enabled = CapabilityRef(connector_kind="downstream_mcp", connector_id="alpha", capability_kind="tool", capability_key="search")
    disabled = replace(enabled, capability_key="disabled")
    added = replace(enabled, capability_key="new")
    await harness.activations.set_status(enabled, ActivationStatus.ENABLED)
    await harness.activations.set_status(disabled, ActivationStatus.DISABLED)
    health = ConnectorUnhealthy(connector_id="alpha", checked_at=command.health.health.checked_at, reason="auth_rejected")
    for _ in range(2):
        if interruption == "discovery_failure":
            await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
                admission=await harness.unit_of_work.admit_discovery("alpha"),
                native_identities=(), connector_id="alpha", catalog=DeleteCatalog(), health=health, operation_names=(),
            ))
        else:
            await harness.unit_of_work.invalidate(InvalidateDownstreamConnectorAggregate(connector_id="alpha", health=health))
            assert not await harness.publishing.is_published("alpha")
        assert not isinstance(await harness.catalogs.get(ConnectorIdQuery(connector_id="alpha")), ToolCatalogFound)
        assert await harness.activations.get_status(enabled) == ActivationStatus.ENABLED
        assert await harness.activations.get_status(disabled) == ActivationStatus.DISABLED

    snapshot = command.catalog.snapshot.model_copy(update={"tools": tuple(
        command.catalog.snapshot.tools[0].model_copy(update={"identity": ToolIdentity(connector_id="alpha", downstream_name=name)})
        for name in ("search", "disabled", "new")
    )})
    for _ in range(2):
        await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
                admission=await harness.unit_of_work.admit_discovery("alpha"),
            native_identities=(), connector_id="alpha", catalog=snapshot, health=command.health.health,
            operation_names=("search", "disabled", "new"),
        ))
        assert await harness.activations.get_status(enabled) == ActivationStatus.ENABLED
        assert await harness.activations.get_status(disabled) == ActivationStatus.DISABLED
        assert await harness.activations.get_status(added) == ActivationStatus.DISABLED


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("personal", (False, True), ids=("shared", "personal"))
@pytest.mark.asyncio
async def test_unpublished_create_and_delete_publish_discovery_events(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    personal: bool,
) -> None:
    harness = await factory(lambda phase: None)
    command = _command()
    if personal:
        from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
        from umbod.core.connectors.downstream_mcp.management import DeleteCredential, DeleteHealth

        command = command.model_copy(update={
            "definition": OAuthConnectorDefinition(connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp", authorization_mode="personal"),
            "credential": DeleteCredential(), "catalog": DeleteCatalog(), "health": DeleteHealth(),
        })
    await harness.unit_of_work.create(command)
    await harness.unit_of_work.delete(DeleteDownstreamConnectorAggregate(connector_id="alpha"))
    events = await harness.events.list_after(0, 100)
    assert [entry.event.event_type for entry in events] == ["connector.discovery.changed"] * 2
    assert all(entry.event.metadata == {"connector_kind": "downstream_mcp", "connector_id": "alpha"} for entry in events)


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_delete_event_failure_restores_unpublished_definition(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    deleting = False

    def fault(phase: str) -> None:
        if deleting and phase == "event":
            raise RuntimeError("event append failed")

    harness = await factory(fault)
    await harness.unit_of_work.create(_command())
    deleting = True
    with pytest.raises(RuntimeError, match="event append failed"):
        await harness.unit_of_work.delete(DeleteDownstreamConnectorAggregate(connector_id="alpha"))
    assert (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert len(await harness.events.list_after(0, 100)) == 1


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_stale_discovery_does_not_restore_deleted_connector(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    harness = await factory(lambda phase: None)
    command = _command()
    await harness.unit_of_work.create(command)
    admission = await harness.unit_of_work.admit_discovery("alpha")
    await harness.unit_of_work.delete(DeleteDownstreamConnectorAggregate(connector_id="alpha"))
    from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError

    with pytest.raises((DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError)):
        await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
            admission=admission,
            native_identities=(), connector_id="alpha", catalog=command.catalog.snapshot,
            health=command.health.health, operation_names=(),
        ))
    assert not (await harness.catalogs.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert len(await harness.events.list_after(0, 100)) == 2


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_catalog_generation_rejects_a_later_commit_even_when_content_is_identical(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError

    harness = await factory(lambda phase: None)
    command = _command()
    await harness.unit_of_work.create(command)
    admission = await harness.unit_of_work.admit_discovery("alpha")
    newer = command.catalog.snapshot
    await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
        admission=admission, native_identities=(), connector_id="alpha",
        catalog=newer, health=command.health.health, operation_names=(),
    ))
    with pytest.raises(ObsoleteDownstreamCatalogError):
        await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
            admission=admission, native_identities=(), connector_id="alpha",
            catalog=command.catalog.snapshot, health=command.health.health, operation_names=(),
        ))
    persisted = await harness.catalogs.get(ConnectorIdQuery(connector_id="alpha"))
    assert isinstance(persisted, ToolCatalogFound)
    assert persisted.snapshot == newer


@pytest.mark.parametrize("factory", (_inmemory, _database_inmemory), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("kind", ("tool", "prompt", "resource", "resource_template"))
@pytest.mark.parametrize("status", (ActivationStatus.ENABLED, ActivationStatus.DISABLED))
@pytest.mark.asyncio
async def test_guarded_commit_rejects_loss_of_activation_saved_after_admission(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    kind: CapabilityKind,
    status: ActivationStatus,
) -> None:
    harness = await factory(lambda phase: None)
    await harness.unit_of_work.create(_published_prefix_command("alpha", "Alpha"))
    admission = await harness.unit_of_work.admit_discovery("alpha")
    attempted_at = datetime(2026, 2, 1, tzinfo=UTC)
    command = ApplyDiscoveredCatalog(
        admission=admission, native_identities=(), connector_id="alpha",
        catalog=ToolCatalogSnapshot(connector_id="alpha", discovered_at=attempted_at, tools=()),
        health=ConnectorHealthy(connector_id="alpha", checked_at=attempted_at),
        operation_names=(), preserve_activation=True,
    )
    await harness.activations.set_status(CapabilityRef("downstream_mcp", "alpha", kind, "search"), status)
    query = ConnectorIdQuery(connector_id="alpha")
    health = await harness.health.get(query)
    events = await harness.events.list_after(0, 100)

    with pytest.raises(DiscoveryActivationConflict):
        await harness.unit_of_work.apply_discovery(command)

    assert await harness.unit_of_work.admit_discovery("alpha") == admission
    assert await harness.health.get(query) == health
    assert await harness.events.list_after(0, 100) == events
    assert await harness.activations.get_connector_statuses("downstream_mcp", "alpha", kind) == {"search": status}
