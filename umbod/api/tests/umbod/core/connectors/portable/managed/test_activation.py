from collections.abc import Callable
from unittest.mock import Mock
from uuid import UUID

import pytest
import pytest_asyncio

from umbod.core.activation.domain import ActivationStatus
from umbod.core.connectors.portable.drafts.schema import DRAFT_TABLE, SHARED_DRAFT_TABLE, DraftKey, DraftRow
from umbod.core.connectors.portable.managed.activation import set_tool_activations
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.factory import create_managed_portable_administration
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.readiness_ports import ManagedPortablePreparationRuntime
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_TOOL_CATALOG_TABLE, ManagedConnectorRow, ManagedToolCatalogRow,
)
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.tools.configuration_mutation import (
    ConnectorToolActivationChange, ConnectorToolConfigurationMutation, ConnectorToolInvocationPolicyChange,
)
from umbod.core.invocation.tools.database_configuration_mutation import DatabaseConnectorToolConfigurationMutationAdapter
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, InsertCommand, TransactionMode

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def administration(catalog_database: Database) -> ManagedPortableAdministration:
    return await create_managed_portable_administration(
        catalog_database, Mock(spec=ManagedPortablePreparationRuntime),
        Mock(spec=DatabasePortableHttpAuthenticationStore), supported_deployment=False,
    )


@pytest_asyncio.fixture
async def enabled_connector(catalog_database: Database, managed_connector: ManagedConnectorRow) -> UUID:
    connector_id = UUID(managed_connector.connector_id)
    row = ManagedToolCatalogRow(
        connector_id=str(connector_id),
        tool_keys={"tools": [{"operation_name": "lookup", "description": "Lookup", "input_schema": {}}]},
    )
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(DRAFT_TABLE, InsertCommand(row=DraftRow(
            draft_id=managed_connector.draft_id, issuer="https://issuer.example", subject="owner",
            head_revision_id=managed_connector.revision_id,
        )))
        await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=managed_connector.draft_id)))
        await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=row))
    await DatabaseConnectorToolConfigurationMutationAdapter(catalog_database).apply(ConnectorToolConfigurationMutation(
        connector_kind="portable", connector_id=portable_permission_id(connector_id),
        activation_changes=(ConnectorToolActivationChange(operation_name="lookup", status=ActivationStatus.ENABLED),),
        policy_changes=(ConnectorToolInvocationPolicyChange(operation_name="lookup", mode="ask", expected_revision=0),),
        publish_activation_events=False,
    ))
    return connector_id


async def test_disable_on_unsupported_deployment_retains_policy_and_emits_one_change(
    catalog_database: Database, administration: ManagedPortableAdministration, enabled_connector: UUID,
) -> None:
    for _ in range(2):
        assert await set_tool_activations(catalog_database, administration, enabled_connector, {"lookup": "disabled"})

    tool, = await administration.list_tool_configuration(enabled_connector)
    assert tool.activation_status == ActivationStatus.DISABLED
    assert (tool.invocation_mode, tool.policy_revision) == ("ask", 1)
    event, = await DatabaseEventStream(catalog_database).list_after_types(
        0, 10, ("connector.capability_activation.changed",),
    )
    assert event.event.metadata["capability_key"] == "lookup"


async def test_unknown_tool_rejects_entire_batch(
    catalog_database: Database, administration: ManagedPortableAdministration, enabled_connector: UUID,
) -> None:
    assert not await set_tool_activations(
        catalog_database, administration, enabled_connector, {"lookup": "disabled", "unknown": "enabled"},
    )
    tool, = await administration.list_tool_configuration(enabled_connector)
    assert tool.activation_status == ActivationStatus.ENABLED


async def test_enabling_requires_supported_deployment(
    catalog_database: Database, administration: ManagedPortableAdministration, enabled_connector: UUID,
) -> None:
    with pytest.raises(PortableRuntimeConflict) as failure:
        await set_tool_activations(catalog_database, administration, enabled_connector, {"lookup": "enabled"})
    assert failure.value.reason == "unsupported_deployment"


async def test_failed_inventory_read_hides_storage_details(
    catalog_database: Database, administration: ManagedPortableAdministration, enabled_connector: UUID,
    inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(RuntimeError("private storage details"))
    with pytest.raises(PortableRuntimeUnavailable) as failure:
        await set_tool_activations(catalog_database, administration, enabled_connector, {"lookup": "disabled"})
    assert not str(failure.value)
