from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.connectors.sdk.draft_validation.models import ValidatedPromptSnapshot
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.drafts.schema import REVISION_TABLE, RevisionKey, RevisionRow
from umbod.core.connectors.sdk.managed.schema import MANAGED_CONNECTOR_TABLE, ManagedConnectorRow
from umbod.core.connectors.sdk.source import source_digest
from umbod.core.persistence import Database, InsertCommand, ReadSession, TransactionMode, UpsertCommand


@pytest.fixture
def replace_source_bytes() -> Callable[[Database, DraftReceipt, str], Awaitable[None]]:
    async def replace(database: Database, receipt: DraftReceipt, text: str) -> None:
        key = RevisionKey(draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id))
        row = RevisionRow(
            draft_id=key.draft_id, revision_id=key.revision_id, source=text, source_sha256=receipt.source_sha256,
        )
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.upsert(REVISION_TABLE, UpsertCommand(key=key, row=row))

    return replace


@pytest.fixture
def prompt() -> ValidatedPromptSnapshot:
    return ValidatedPromptSnapshot(
        name="summary", description="Summarize", handler_id="prompt:summary",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    )


@pytest_asyncio.fixture
async def catalog_database() -> AsyncIterator[Database]:
    runtime = create_inmemory_runtime()
    try:
        await runtime.readiness.ensure_ready()
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def managed_connector(catalog_database: Database) -> ManagedConnectorRow:
    connector = ManagedConnectorRow(
        draft_id=str(uuid4()),
        connector_id=str(uuid4()),
        revision_id=str(uuid4()),
        source_sha256=source_digest("probe").hex(),
        profile_id="profile",
        display_name="Connector",
        declared_connector_id="connector",
        status="inactive",
        description="Catalog summary",
        configuration_schema_json="{}",
    )
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=connector))
    return connector


@pytest.fixture(params=("lookup", "exit"))
def inject_catalog_read_failure(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> Callable[[Exception], None]:
    read_session = catalog_database.read_session

    def inject(failure: Exception) -> None:
        @asynccontextmanager
        async def failing_read_session() -> AsyncIterator[ReadSession]:
            async with read_session() as session:
                if request.param == "lookup":
                    monkeypatch.setattr(session, "find_one", AsyncMock(side_effect=failure))
                    monkeypatch.setattr(session, "find_many", AsyncMock(side_effect=failure))
                yield session
                if request.param == "exit":
                    raise failure

        monkeypatch.setattr(catalog_database, "read_session", failing_read_session)

    return inject
