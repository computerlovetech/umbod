from dataclasses import replace
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey, SetPersonalConnectionEnabled
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
    CapabilityDescriptionOverrideRecord,
)
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.downstream_mcp.management.delete import DownstreamConnectorDeleteBlocked, DownstreamConnectorDeleter
from umbod.core.connectors.downstream_mcp.management.unit_of_work import DiscoveryActivationConflict
from umbod.core.connectors.downstream_mcp.management.unit_of_work import ApplyDiscoveredCatalog, DeleteCatalog, InvalidateDownstreamConnectorAggregate
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorConflictError, DownstreamPublicPathConflictError
from umbod.core.connectors.downstream_mcp.models import ConnectorUnhealthy
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import (
    AggregateHarness,
    detached_inmemory_harness,
    database_inmemory_harness,
    published_prefix_command,
    command as aggregate_command,
    database_harness,
    delete_aggregate,
)
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyUpdate,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.permissions.stores.connector_grants import ConnectorGrantUsage, connector_grant_usage
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    CapabilityPermissionRecord,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, TransactionMode
from umbod.core.system_settings.provider_exposure import read_exposure_state, save_exposure_state
from umbod.core.tool_exposure import Exposure, ExposureState, ProviderExposure
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
import pytest
import pytest_asyncio
from umbod.core.capabilities.tools.names import PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.models import ConnectorHealthy, StaticBearerConnectorDefinition, StaticBearerCredentialState, ToolCatalogSnapshot, ToolIdentity
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, ToolCatalogFound
from umbod.core.connectors.downstream_mcp.management import ReplaceCatalog, ReplaceCredential, ReplaceDownstreamConnectorAggregate, ReplaceHealth, UnpublishConnector, UpdateDownstreamConnectorMetadata

@pytest_asyncio.fixture
async def shared_database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()

@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_atomic_create_persists_complete_aggregate(factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]]) -> None:
    harness = await factory(lambda phase: None)
    await harness.unit_of_work.create(aggregate_command())
    query = ConnectorIdQuery(connector_id='alpha')
    assert (await harness.definitions.get(query)).found is True
    credential = await harness.credentials.get(query)
    assert isinstance(credential, CredentialFound)
    assert credential.credential.bearer_token.get_secret_value() == 'secret-token'
    assert isinstance(await harness.catalogs.get(query), ToolCatalogFound)
    assert (await harness.health.get(query)).found is True

@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize('failed_phase', ('definition', 'credential', 'catalog', 'health', 'activation', 'event'))
@pytest.mark.asyncio
async def test_create_failure_at_each_phase_rolls_back_all_state(factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]], failed_phase: str) -> None:

    def fail(phase: str) -> None:
        if phase == failed_phase:
            raise RuntimeError(f'injected {phase} failure')
    harness = await factory(fail)
    with pytest.raises(RuntimeError, match=f'injected {failed_phase} failure'):
        await harness.unit_of_work.create(aggregate_command())
    query = ConnectorIdQuery(connector_id='alpha')
    assert (await harness.definitions.get(query)).found is False
    assert (await harness.credentials.get(query)).found is False
    assert (await harness.catalogs.get(query)).found is False
    assert (await harness.health.get(query)).found is False

@pytest.mark.parametrize("kind", ("connector", "tool", "resource"))
@pytest.mark.asyncio
async def test_orphan_grants_prevent_identity_claim_without_mutation(shared_database: Database, kind: str) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    async with shared_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        if kind == "connector":
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
                connector_id="alpha", group_id="old",
            )))
        else:
            await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=CapabilityPermissionRecord(
                connector_id="alpha", target_kind="group", target_id="old", capability_kind=kind, capability_key="search", grant_id="a" * 32,
            )))
    before = await harness.events.list_after(0, 100)
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(published_prefix_command("alpha", "Fresh"))
    query = ConnectorIdQuery(connector_id="alpha")
    assert not (await harness.definitions.get(query)).found
    assert not (await harness.credentials.get(query)).found
    assert not (await harness.catalogs.get(query)).found
    assert await harness.events.list_after(0, 100) == before
    async with shared_database.read_session() as session:
        assert await connector_grant_usage(session, "alpha", group_capabilities="all") == ConnectorGrantUsage(("old",))
    await harness.unit_of_work.create(published_prefix_command("other", "Fresh"))


@pytest.mark.asyncio
async def test_agent_grant_blocks_deletion_without_claiming_an_affected_group(shared_database: Database) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    command = aggregate_command()
    await harness.unit_of_work.create(command)
    async with shared_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(row=CapabilityPermissionRecord(
            target_kind="agent", target_id="a" * 32, connector_id="alpha",
            capability_kind="prompt", capability_key="search", grant_id="b" * 32,
        )))
        blocked = await DownstreamConnectorDeleter.delete_in_session(session, "alpha")
    assert blocked == DownstreamConnectorDeleteBlocked("alpha", ())
    assert await DownstreamConnectorDeleter(shared_database).compensate_creation(command.definition) == blocked
    assert (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found


@pytest.mark.asyncio
async def test_orphan_exposure_is_not_inherited_by_a_new_connector(shared_database: Database) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    state = ExposureState(revision=3, policy=ProviderExposure(groups={"old": Exposure(mode="code_mode")}))
    async with shared_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, "connector:alpha", state)
    before = await harness.events.list_after(0, 100)
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(aggregate_command())
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    async with shared_database.read_session() as session:
        assert await read_exposure_state(session, "connector:alpha", "direct") == state
    assert await harness.events.list_after(0, 100) == before


@pytest.mark.parametrize("kind", ("native", "downstream_mcp"))
@pytest.mark.asyncio
async def test_existing_description_reserves_its_unqualified_identity(shared_database: Database, kind: str) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    async with shared_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(CAPABILITY_DESCRIPTION_OVERRIDE_TABLE, InsertCommand(row=CapabilityDescriptionOverrideRecord(
            connector_id="alpha", connector_kind=kind, state="overridden", description="Previous owner", revision=2,
        )))
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(aggregate_command())
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    await harness.unit_of_work.create(published_prefix_command("other", "Fresh"))


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_orphan_activation_cannot_enable_a_new_owner(factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]]) -> None:
    harness = await factory(lambda phase: None)
    target = CapabilityRef("downstream_mcp", "alpha", "tool", "search")
    await harness.activations.set_status(target, ActivationStatus.ENABLED)
    before = await harness.events.list_after(0, 100)
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(published_prefix_command("alpha", "Fresh"))
    assert await harness.activations.get_status(target) == ActivationStatus.ENABLED
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert await harness.events.list_after(0, 100) == before


@pytest.mark.asyncio
async def test_orphan_invocation_policy_blocks_a_new_owner(shared_database: Database) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    policies = DatabaseConnectorInvocationPolicyStore(shared_database)
    key = ConnectorInvocationPolicyKey("downstream_mcp", "alpha", "search")
    await policies.compare_and_set_batch((ConnectorInvocationPolicyUpdate(key, "ask", 0),))
    saved = await policies.get(key)
    assert saved is not None
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(published_prefix_command("alpha", "Fresh"))
    assert await policies.get(key) == saved
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found


@pytest.mark.asyncio
async def test_personal_connection_cannot_be_claimed_by_a_new_owner(shared_database: Database) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    key = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="old"), connector_id="alpha")
    saved = await harness.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True))
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(aggregate_command())
    assert await harness.personal_connections.get(key) == saved
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found


@pytest.mark.parametrize("published", (True, False))
@pytest.mark.asyncio
async def test_orphan_publication_prevents_identity_reuse(shared_database: Database, published: bool) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    await harness.publishing.publish_connector("alpha")
    if not published:
        await harness.publishing.unpublish_connector("alpha")
    before = await harness.events.list_after(0, 100)
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.create(aggregate_command())
    assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert await harness.publishing.was_previously_published("alpha")
    assert await harness.publishing.is_published("alpha") is published
    assert await harness.events.list_after(0, 100) == before


@pytest.mark.asyncio
async def test_concurrent_claims_cannot_replace_the_first_owner(shared_database: Database) -> None:
    first = await database_harness(shared_database, lambda phase: None)
    second = await database_harness(shared_database, lambda phase: None)
    claims = (published_prefix_command("alpha", "First"), published_prefix_command("alpha", "Second"))
    results = await asyncio.gather(
        first.unit_of_work.create(claims[0]), second.unit_of_work.create(claims[1]), return_exceptions=True,
    )
    assert sum(isinstance(result, DownstreamConnectorConflictError) for result in results) == 1
    stored = await first.definitions.get(ConnectorIdQuery(connector_id="alpha"))
    assert stored.definition == claims[results.index(None)].definition
    assert len(await first.events.list_after(0, 100)) == 1


@pytest.mark.parametrize("failed_phase", ("none", "credential", "definition", "publication"))
@pytest.mark.asyncio
async def test_connector_deletion_personal_cleanup_is_atomic(
    shared_database: Database,
    failed_phase: str,
) -> None:
    def fault(phase: str) -> None:
        if phase == failed_phase:
            raise RuntimeError("delete failed")

    harness = await database_harness(shared_database, lambda phase: None)
    await harness.unit_of_work.create(aggregate_command())
    keys = tuple(PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject=owner), connector_id="alpha") for owner in ("one", "two"))
    before = tuple([await harness.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True)) for key in keys])
    if failed_phase == "none":
        await delete_aggregate(shared_database, "alpha", fault)
        for key in keys:
            assert not (await harness.personal_connections.get(key)).enabled
        assert not (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    else:
        with pytest.raises(RuntimeError, match="delete failed"):
            await delete_aggregate(shared_database, "alpha", fault)
        assert tuple([await harness.personal_connections.get(key) for key in keys]) == before
        assert (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found


@pytest.mark.asyncio
async def test_concurrent_prefix_updates_commit_only_one_conflicting_claim(shared_database: Database) -> None:
    first = await database_harness(shared_database, lambda phase: None)
    second = await database_harness(shared_database, lambda phase: None)
    alpha = published_prefix_command('alpha', 'Alpha')
    beta = published_prefix_command('beta', 'Beta')
    await first.unit_of_work.create(alpha)
    await first.unit_of_work.create(beta)
    await first.publishing.publish_connector('alpha')
    await first.publishing.publish_connector('beta')
    results = await asyncio.gather(first.unit_of_work.update_metadata(UpdateDownstreamConnectorMetadata(connector_id=alpha.definition.connector_id, changes={"tool_name_prefix": "Shared"})), second.unit_of_work.update_metadata(UpdateDownstreamConnectorMetadata(connector_id=beta.definition.connector_id, changes={"tool_name_prefix": "Shared"})), return_exceptions=True)
    assert sum(isinstance(result, StaticBearerConnectorDefinition) for result in results) == 1
    assert sum((isinstance(result, PublicToolNameConflictError) for result in results)) == 1
    stored_alpha = await first.definitions.get(ConnectorIdQuery(connector_id='alpha'))
    stored_beta = await first.definitions.get(ConnectorIdQuery(connector_id='beta'))
    assert {stored_alpha.definition.tool_name_prefix, stored_beta.definition.tool_name_prefix} in ({'Shared', 'Alpha'}, {'Shared', 'Beta'})


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_stale_probe_cannot_restore_a_previous_connection(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    harness = await factory(lambda phase: None)
    created = published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    pending = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
        definition=created.definition, credential=created.credential,
        catalog=created.catalog, health=created.health, activation=created.activation, publication=created.publication,
    )
    changed = created.definition.model_copy(update={"endpoint_url": "https://new.test/mcp"})
    await harness.unit_of_work.replace(pending.model_copy(update={"definition": changed}))
    with pytest.raises(DownstreamConnectorConflictError):
        await harness.unit_of_work.replace(pending)
    assert (await harness.unit_of_work.admit_discovery("alpha")).definition == changed


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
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
    created = published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    await harness.publishing.publish_connector("alpha")
    retired = CapabilityRef(connector_kind="downstream_mcp", connector_id="alpha", capability_kind="tool", capability_key="retired")
    await harness.activations.set_status(retired, ActivationStatus.ENABLED)
    checked_at = datetime(2026, 2, 1, tzinfo=UTC)
    pending = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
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
            connector_id="alpha", changes={"display_name": "Concurrent"},
        ))
    if interruption == "path":
        await harness.unit_of_work.create(published_prefix_command("beta", "Beta"))
    if interruption == "namespace":
        await harness.unit_of_work.create(published_prefix_command("gamma", "Claimed"))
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


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_metadata_write_preserves_configuration_changed_after_command_creation(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    harness = await factory(lambda phase: None)
    created = published_prefix_command("alpha", "Alpha")
    await harness.unit_of_work.create(created)
    metadata = UpdateDownstreamConnectorMetadata(
        connector_id="alpha", changes={"display_name": "Renamed Alpha"},
    )
    replacement = ReplaceDownstreamConnectorAggregate(
        expected_generation=await harness.unit_of_work.configuration_generation("alpha"),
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


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("interruption", ("discovery_failure", "authorization_invalidation"))
@pytest.mark.asyncio
async def test_reconnect_preserves_tool_choices(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    interruption: str,
) -> None:
    harness = await factory(lambda phase: None)
    command = published_prefix_command("alpha", "Alpha")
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
                connector_id="alpha", catalog=DeleteCatalog(), health=health, operation_names=(),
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
            connector_id="alpha", catalog=snapshot, health=command.health.health,
            operation_names=("search", "disabled", "new"),
        ))
        assert await harness.activations.get_status(enabled) == ActivationStatus.ENABLED
        assert await harness.activations.get_status(disabled) == ActivationStatus.DISABLED
        assert await harness.activations.get_status(added) == ActivationStatus.DISABLED


@pytest.mark.parametrize("personal", (False, True), ids=("shared", "personal"))
@pytest.mark.asyncio
async def test_unpublished_create_and_delete_publish_discovery_events(
    shared_database: Database,
    personal: bool,
) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    command = aggregate_command()
    if personal:
        from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
        from umbod.core.connectors.downstream_mcp.management import DeleteCredential, DeleteHealth

        command = command.model_copy(update={
            "definition": OAuthConnectorDefinition(connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp", authorization_mode="personal"),
            "credential": DeleteCredential(), "catalog": DeleteCatalog(), "health": DeleteHealth(),
        })
    await harness.unit_of_work.create(command)
    await delete_aggregate(shared_database, "alpha")
    events = await harness.events.list_after(0, 100)
    assert [entry.event.event_type for entry in events] == ["connector.discovery.changed"] * 2
    assert all(entry.event.metadata == {"connector_kind": "downstream_mcp", "connector_id": "alpha"} for entry in events)


@pytest.mark.asyncio
async def test_delete_event_failure_restores_unpublished_definition(
    shared_database: Database,
) -> None:
    def fault(phase: str) -> None:
        if phase == "event":
            raise RuntimeError("event append failed")

    harness = await database_harness(shared_database, lambda phase: None)
    await harness.unit_of_work.create(aggregate_command())
    with pytest.raises(RuntimeError, match="event append failed"):
        await delete_aggregate(shared_database, "alpha", fault)
    assert (await harness.definitions.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert len(await harness.events.list_after(0, 100)) == 1


@pytest.mark.asyncio
async def test_stale_discovery_does_not_restore_deleted_connector(
    shared_database: Database,
) -> None:
    harness = await database_harness(shared_database, lambda phase: None)
    command = aggregate_command()
    await harness.unit_of_work.create(command)
    admission = await harness.unit_of_work.admit_discovery("alpha")
    await delete_aggregate(shared_database, "alpha")
    from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError

    with pytest.raises((DownstreamConnectorNotFoundError, DownstreamConnectorUnavailableError)):
        await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
            admission=admission,
            connector_id="alpha", catalog=command.catalog.snapshot,
            health=command.health.health, operation_names=(),
        ))
    assert not (await harness.catalogs.get(ConnectorIdQuery(connector_id="alpha"))).found
    assert len(await harness.events.list_after(0, 100)) == 2


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.asyncio
async def test_catalog_generation_rejects_a_later_commit_even_when_content_is_identical(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
) -> None:
    from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError

    harness = await factory(lambda phase: None)
    command = aggregate_command()
    await harness.unit_of_work.create(command)
    admission = await harness.unit_of_work.admit_discovery("alpha")
    newer = command.catalog.snapshot
    await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
        admission=admission, connector_id="alpha",
        catalog=newer, health=command.health.health, operation_names=(),
    ))
    with pytest.raises(ObsoleteDownstreamCatalogError):
        await harness.unit_of_work.apply_discovery(ApplyDiscoveredCatalog(
            admission=admission, connector_id="alpha",
            catalog=command.catalog.snapshot, health=command.health.health, operation_names=(),
        ))
    persisted = await harness.catalogs.get(ConnectorIdQuery(connector_id="alpha"))
    assert isinstance(persisted, ToolCatalogFound)
    assert persisted.snapshot == newer


@pytest.mark.parametrize("factory", (detached_inmemory_harness, database_inmemory_harness), ids=("detached-inmemory", "database-inmemory"))
@pytest.mark.parametrize("kind", ("tool", "prompt", "resource", "resource_template"))
@pytest.mark.parametrize("status", (ActivationStatus.ENABLED, ActivationStatus.DISABLED))
@pytest.mark.asyncio
async def test_guarded_commit_rejects_loss_of_activation_saved_after_admission(
    factory: Callable[[Callable[[str], None]], Awaitable[AggregateHarness]],
    kind: CapabilityKind,
    status: ActivationStatus,
) -> None:
    harness = await factory(lambda phase: None)
    await harness.unit_of_work.create(published_prefix_command("alpha", "Alpha"))
    admission = await harness.unit_of_work.admit_discovery("alpha")
    attempted_at = datetime(2026, 2, 1, tzinfo=UTC)
    command = ApplyDiscoveredCatalog(
        admission=admission, connector_id="alpha",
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
