from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import delete_aggregate
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.umbod.core.connectors.downstream_mcp.personal_oauth_setup.test_administration import creator, query
from tests.umbod.core.connectors.downstream_mcp.test_personal_catalogue_management import command
from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupConflict, DownstreamSetupService, PendingDownstreamSetup,
    PrepareDownstreamSetup, RegisteredDownstreamSetup,
)
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedRegistration, SetupActor
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, SaveConnectorDefinition
from umbod.core.persistence import Database


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_generic_registration_tracks_one_installation_across_replacement_not_recreation(database: Database) -> None:
    stores = await create_downstream_mcp_stores_for_test("setup-test-secret", database)
    setups = DownstreamSetupService(database, clock=utc_clock)
    pending = await setups.prepare(PrepareDownstreamSetup(
        endpoint_url="", display_name="", idempotency_key=uuid4(), capability_description="",
        tool_name_prefix="", public_path="",
    ))
    assert isinstance(pending, PendingDownstreamSetup)
    request = command().model_copy(update={"registration_source": pending.setup_id})
    create = creator(stores)
    definition, revision = await create.create_personal_oauth(request)
    receipt = await setups.status_by_id(pending.setup_id)
    assert isinstance(receipt, RegisteredDownstreamSetup)
    assert receipt.saved_policy_revision == revision
    assert UUID(receipt.installation_id).version == 4
    local = PersonalOAuthConfigurationQuery(connector_id=definition.connector_id)
    snapshot = await stores.personal_oauth_setup.snapshot(local)
    assert snapshot.installation_id == receipt.installation_id
    assert "installation_id" not in snapshot.model_dump()

    replacement = await stores.personal_oauth_configurations.replace(ReplacePersonalOAuthConfiguration(
        connector_id=definition.connector_id, expected_revision=revision,
        settings=request.oauth_configuration.model_copy(update={"requested_scopes": ("read",)}),
    ))
    assert replacement.policy.revision != revision
    current = await stores.personal_oauth_setup.snapshot(query(definition.connector_id))
    assert current.installation_id == receipt.installation_id

    await delete_aggregate(database, definition.connector_id)
    await create.create_personal_oauth(command())
    recreated = await stores.personal_oauth_setup.snapshot(local)
    assert recreated.installation_id and recreated.installation_id != receipt.installation_id
    assert await setups.status_by_id(pending.setup_id) == receipt


@pytest.mark.asyncio
async def test_rejected_receipt_rolls_back_definition_and_encrypted_installation(database: Database) -> None:
    stores = await create_downstream_mcp_stores_for_test("setup-test-secret", database)
    source = ReviewedRegistration(
        setup_id=uuid4(),
        actor=SetupActor(workspace_origin="https://workspace.example", issuer="https://issuer.example", subject="admin"),
    )
    request = command().model_copy(update={"registration_source": source})
    with pytest.raises(DownstreamSetupConflict):
        await creator(stores).create_personal_oauth(request)
    assert not (await stores.definitions.get(ConnectorIdQuery(connector_id="personal"))).found

    await stores.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
        connector_id="personal", display_name="Personal", endpoint_url=request.endpoint_url, authorization_mode="personal",
    )))
    legacy = await stores.personal_oauth_setup.snapshot(query("personal"))
    assert legacy.installation_id == ""
    assert legacy.policy.revision == "legacy"
