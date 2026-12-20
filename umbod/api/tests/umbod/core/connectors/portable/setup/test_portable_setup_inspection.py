from collections.abc import AsyncIterator
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetRef
import pytest_asyncio

from tests.support.portable_configuration import save_settings
from tests.support.portable_inventory import http_inventory
from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed.catalog_models import ManagedConfigurationField
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE, MANAGED_CONNECTOR_TABLE, MANAGED_HTTP_AUTHENTICATION_TABLE,
    MANAGED_HTTP_TARGET_TABLE, ManagedActiveRevision, ManagedConnectorRow, ManagedHttpAuthenticationRow,
    MANAGED_TOOL_CATALOG_TABLE, ManagedTargetRow, ManagedToolCatalogRow, ManagedToolDescriptions,
)
from umbod.core.connectors.portable.setup.inspection import PortableSetupSnapshot, inspect_portable_setup, stable_configuration
from umbod.core.connectors.setup import SetupFailure
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import Database, InsertCommand, PersistenceOperationError, TransactionMode
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = create_inmemory_runtime()
    try:
        await runtime.readiness.ensure_ready()
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def connector(database: Database) -> tuple[UUID, DraftReceipt]:
    author = AdministratorDraftAuthor(DraftAuthor("issuer", "admin"))
    receipt = await PortableConnectorDrafts(DatabaseDraftStore(database)).create(author, "source")
    connector_id = uuid4()
    row = ManagedConnectorRow(
        connector_id=str(connector_id), draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id),
        source_sha256=receipt.source_sha256, profile_id="profile", display_name="Listings", status="inactive",
        declared_connector_id="listings", description="Find listings",
        configuration_schema_json=(
            '{"type":"object","properties":{"team":{"type":"string","title":"Team","maxLength":20}},'
            '"required":["team"],"additionalProperties":false}'
        ),
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=row))
        descriptions = ManagedToolDescriptions(tools=[], token_headers={"reports": {"key": "X-API-Key", "account": "X-Account"}})
        await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(
            row=ManagedToolCatalogRow.from_descriptions(row.connector_id, descriptions),
        ))
        for target in ("reports", "accounts", "listings"):
            await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=ManagedTargetRow(
                connector_id=row.connector_id, revision_id=row.revision_id, target_id=target, description=target,
            )))
    return connector_id, receipt


async def test_only_current_connector_and_revision_bindings_exclude_targets(
    database: Database, connector: tuple[UUID, DraftReceipt],
) -> None:
    connector_id, receipt = connector
    await save_settings(database, connector_id, {"team": "private"})
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for owner, revision, target in (
            (connector_id, receipt.revision_id, "listings"),
            (connector_id, receipt.revision_id, "undeclared"),
            (connector_id, uuid4(), "accounts"),
            (uuid4(), receipt.revision_id, "reports"),
        ):
            await session.insert(MANAGED_HTTP_AUTHENTICATION_TABLE, InsertCommand(row=ManagedHttpAuthenticationRow(
                connector_id=str(owner), revision_id=str(revision), target_id=target, origin="https://private.example",
                authentication_type="bearer", encrypted_bearer_token="unreadable", version=str(uuid4()),
            )))

    result = await inspect_portable_setup(database, connector_id)

    assert result == PortableSetupSnapshot(
        active_revision_id=receipt.revision_id, published=False, configuration_saved=True,
        fields=(ManagedConfigurationField("team", "Team", True, 0, 20, ()),),
        targets=http_inventory(
            ManagedHttpTargetDeclaration(target_id="accounts", description="accounts"),
            ManagedHttpTargetDeclaration(target_id="listings", description="listings"),
            ManagedHttpTargetDeclaration(target_id="reports", description="reports", token_headers={"key": "X-API-Key", "account": "X-Account"}),
        ),
        bound=frozenset({TargetRef(HTTP_INVENTORY.kind, "listings")}),
    )
    assert result.for_kind(HTTP_INVENTORY).eligible_target_ids == ("accounts", "reports")


async def test_publication_excludes_all_targets(database: Database, connector: tuple[UUID, DraftReceipt]) -> None:
    connector_id, _ = connector
    publisher = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    await publisher.publish_connector(portable_permission_id(connector_id))

    result = await inspect_portable_setup(database, connector_id)

    assert isinstance(result, PortableSetupSnapshot)
    assert result.published and not result.configuration_saved
    assert result.targets.references and not result.bound
    assert result.for_kind(HTTP_INVENTORY).eligible_target_ids == ()


async def test_configuration_read_rejects_concurrent_publication(database: Database, connector: tuple[UUID, DraftReceipt]) -> None:
    connector_id, _ = connector
    publisher = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    with pytest.raises(ManagedCatalogUnavailable):
        async with stable_configuration(database, connector_id):
            await publisher.publish_connector(portable_permission_id(connector_id))


async def test_missing_connector_is_not_found(database: Database) -> None:
    assert await inspect_portable_setup(database, uuid4()) == SetupFailure("not_found")


async def test_broken_active_pin_is_unavailable(database: Database, connector: tuple[UUID, DraftReceipt]) -> None:
    connector_id, receipt = connector
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
            connector_id=str(connector_id), revision_id=str(receipt.revision_id), source_sha256="0" * 64,
            profile_id="profile",
        )))
    assert await inspect_portable_setup(database, connector_id) == SetupFailure("unavailable")


async def test_storage_failure_is_unavailable() -> None:
    database = Mock(spec=Database)
    database.read_session.side_effect = PersistenceOperationError("private storage details")
    assert await inspect_portable_setup(database, uuid4()) == SetupFailure("unavailable")
