from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import command as aggregate_command, database_harness
from umbod.core.capabilities.tools.names import PublicToolNameValidator
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.management import (
    DownstreamConnectorPreparation,
    DownstreamConnectorUnitOfWork,
    DownstreamConnectorUnitOfWorkService,
    DownstreamConnectorUpdater,
)
from umbod.core.connectors.downstream_mcp.management.unit_of_work import (
    KeepCatalog,
    KeepCredential,
    KeepHealth,
    PreserveActivation,
    PreservePublication,
    ReconcileActivation,
    ReplaceCatalog,
    ReplaceCredential,
    ReplaceHealth,
    UnpublishConnector,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    OAuthConnectorDefinition,
    StaticBearerConnectorDefinition,
    StaticBearerCredentialState,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoveredCapabilities, ProbeCapabilities
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup, PrepareDownstreamSetup, ReprepareDownstreamSetup,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from tests.umbod.core.connectors.downstream_mcp.test_phase_two_handlers import (
    PublicToolIdentitySourceFake,
    create_configured,
    standard_service,
)


def updater(work: DownstreamConnectorUnitOfWork, probe: AsyncMock) -> DownstreamConnectorUpdater:
    service, _, credentials, _, _, publishing, _ = standard_service()
    return DownstreamConnectorUpdater(
        credentials,
        publishing,
        work,
        DownstreamConnectorPreparation(probe),
        service.queries,
        PublicToolNameValidator(),
        PublicToolIdentitySourceFake(()),
    )


STATIC = StaticBearerConnectorDefinition(
    connector_id="alpha", display_name="Alpha", endpoint_url="https://example.test/mcp"
)
OAUTH = OAuthConnectorDefinition(
    connector_id="alpha", display_name="Alpha", endpoint_url=STATIC.endpoint_url
)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [STATIC, OAUTH])
async def test_setup_prefix_change_preserves_connection_without_probe(current: ConnectorDefinition) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    work.configuration_generation.return_value = 4
    probe = AsyncMock()
    setup_id = uuid4()
    candidate = current.model_copy(update={"tool_name_prefix": "Beta"})

    result = await updater(work, probe).update(current, candidate, "", setup_id=setup_id, review_version=0)

    assert result == candidate
    probe.probe.assert_not_awaited()
    work.replace.assert_awaited_once()
    command = work.replace.await_args.args[0]
    assert command.setup_id == setup_id
    assert command.definition == candidate
    assert command.credential == KeepCredential()
    assert command.catalog == KeepCatalog()
    assert command.health == KeepHealth()
    assert command.activation == PreserveActivation()
    assert command.publication == PreservePublication()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"endpoint_url": "https://other.test/mcp"}, {"header_type": "basic"}])
async def test_setup_requires_new_token_before_probing_changed_destination(changes: dict[str, str]) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    with pytest.raises(ValueError, match="bearer token is required"):
        await updater(work, probe).update(STATIC, STATIC.model_copy(update=changes), "", setup_id=uuid4(), review_version=0)
    work.replace.assert_not_awaited()
    probe.probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes, message",
    [({"public_path": "/invalid"}, "public_path"), ({"authorization_mode": "personal"}, "Personal OAuth")],
)
async def test_setup_edit_rejects_invalid_metadata_and_personal_oauth(
    changes: dict[str, str], message: str
) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    with pytest.raises(ValueError, match=message):
        await updater(work, probe).update(OAUTH, OAUTH.model_copy(update=changes), "", setup_id=uuid4(), review_version=0)
    work.replace.assert_not_awaited()
    probe.probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", [STATIC.endpoint_url, "https://other.test/mcp"])
async def test_setup_token_rotation_prepares_replacement_and_unpublishes(endpoint: str) -> None:
    work = AsyncMock(spec=DownstreamConnectorUnitOfWork)
    probe = AsyncMock()
    setup_id = uuid4()

    work.configuration_generation.return_value = 4
    work.setup_generation.return_value = 4
    probe.probe.return_value = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=endpoint)
    candidate = STATIC.model_copy(update={"endpoint_url": endpoint})
    await updater(work, probe).update(STATIC, candidate, "fresh", setup_id=setup_id, review_version=0)

    probe.probe.assert_awaited_once()
    configuration = probe.probe.await_args.args[0]
    assert configuration.endpoint_url == endpoint
    assert configuration.bearer_token.get_secret_value() == "fresh"
    command = work.replace.await_args.args[0]
    assert command.expected_generation == 4
    assert command.setup_id == setup_id
    assert command.definition == candidate
    assert command.credential == ReplaceCredential(
        credential=StaticBearerCredentialState(connector_id="alpha", bearer_token="fresh")
    )
    assert isinstance(command.catalog, ReplaceCatalog)
    assert isinstance(command.health, ReplaceHealth)
    assert command.health.health.checked_at == command.catalog.snapshot.discovered_at
    assert command.activation == ReconcileActivation(operation_names=())
    assert command.publication == UnpublishConnector()


@pytest.mark.asyncio
async def test_detached_store_rejects_setup_edit_without_writing() -> None:
    service, *_ = standard_service()
    await create_configured(service)
    current = await service.get("alpha")
    candidate = current.model_copy(update={"display_name": "Renamed"})
    with pytest.raises(DownstreamSetupConflict):
        await service.updater.update(current, candidate, "", setup_id=uuid4(), review_version=0)
    assert await service.get("alpha") == current


@pytest.mark.asyncio
async def test_guard_rejects_stale_review_before_probe_and_expired_receipt_after_probe() -> None:
    runtime = await prepared_inmemory_runtime()
    now = utc_now()
    phases: list[str] = []
    work = DownstreamConnectorUnitOfWorkService(
        runtime.database, AuthenticatedTextCipher("unit-of-work-secret"), phases.append, lambda: now,
    )
    setup = DownstreamSetupService(runtime.database, clock=lambda: now)
    try:
        initial = aggregate_command()
        await work.create(initial)
        phases.clear()
        before = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(before, DownstreamSnapshot)
        pending = await setup.prepare(PrepareDownstreamSetup(
            "", "", uuid4(), "", "", "", connector_id="alpha", expected_revision=before.revision,
        ))
        assert isinstance(pending, PendingDownstreamSetup)
        correction = ReprepareDownstreamSetup(
            review_version=0, endpoint_url=before.definition.endpoint_url, credential_action="replace",
            authentication=StaticAuthentication(auth_type="static_bearer"),
        )
        review = await setup.reprepare(pending.setup_id, correction)
        assert isinstance(review, PendingDownstreamSetup)
        probe = AsyncMock()
        update = updater(work, probe)
        with pytest.raises(DownstreamSetupConflict):
            await update.update(before.definition, before.definition, "fresh", setup_id=pending.setup_id, review_version=0)
        probe.probe.assert_not_awaited()

        async def expire_during_probe(_configuration: object) -> ProbeCapabilities:
            nonlocal now
            now = pending.expires_at
            return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=before.definition.endpoint_url)

        probe.probe.side_effect = expire_during_probe
        with pytest.raises(DownstreamSetupConflict):
            await update.update(before.definition, before.definition, "fresh", setup_id=pending.setup_id, review_version=1)
        probe.probe.assert_awaited_once()
        assert phases == []
        assert await inspect_downstream_setup(runtime.database, "alpha") == before
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_unknown_setup_conflicts_before_database_writes() -> None:
    runtime = await prepared_inmemory_runtime()
    phases: list[str] = []
    try:
        harness = await database_harness(runtime.database, phases.append)
        initial = aggregate_command()
        await harness.unit_of_work.create(initial)
        phases.clear()
        candidate = initial.definition.model_copy(update={"display_name": "Renamed"})
        with pytest.raises(DownstreamSetupConflict):
            await updater(harness.unit_of_work, AsyncMock()).update(
                initial.definition, candidate, "", setup_id=uuid4(), review_version=0
            )
        assert phases == []
    finally:
        await runtime.shutdown()
