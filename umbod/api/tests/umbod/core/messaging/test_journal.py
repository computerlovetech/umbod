from collections.abc import AsyncIterator
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.messaging import journal
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_TABLE,
    OCCURRENCE_TABLE,
    DeliveryRecord,
)
from umbod.core.persistence import (
    AllFields,
    Database,
    InsertCommand,
    NoFilter,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


async def test_streams_isolate_identical_topics_and_ambiguous_separators(
    database: Database,
) -> None:
    topic = "b:c|ü"
    legacy = "WyJjaGFubmVsIiwib3BlcmF0aW9ucyJd"
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        first = await journal.append(
            session, stream="a", topics=(topic, legacy, topic), document="not JSON"
        )
        assert await journal.current_position(session, stream="a:b") == 0
        other = await journal.append(
            session, stream="a:b", topics=(topic, "c|ü"), document="other"
        )
        routed = await journal.append(
            session, stream="routed", topics=(legacy,), document="legacy"
        )
        last = await journal.append(session, stream="a", topics=(topic,), document="")
        assert first < other < routed < last
        assert await journal.current_position(session, stream="a") == last
        assert await journal.current_position(session, stream="a:b") == other
        assert await journal.current_position(session, stream="routed") == routed
        assert await journal.read(
            session, stream="a", topic=topic, after=0, through=last, limit=2
        ) == (journal.JournalEntry(first, "not JSON"), journal.JournalEntry(last, ""))
        assert await journal.read(
            session, stream="a:b", topic=topic, after=0, through=other, limit=1
        ) == (journal.JournalEntry(other, "other"),)
        assert await journal.read(
            session, stream="a", topic=legacy, after=0, through=last, limit=2
        ) == (journal.JournalEntry(first, "not JSON"),)


async def test_range_and_exact_key_filter_before_limit(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        positions = [
            await journal.append(session, stream="routed", topics=(key,), document=key)
            for key in ("YQ==", "Yg==", "YQ==", "YQ==")
        ]
        await session.insert(
            DELIVERY_TABLE,
            InsertCommand(
                row=DeliveryRecord(
                    destination_digest=sha256(b"YQ==").hexdigest(),
                    destination="wrong key",
                    position=positions[1],
                )
            ),
        )
        assert await journal.read(
            session,
            stream="routed",
            topic="YQ==",
            after=positions[0],
            through=positions[3],
            limit=1,
        ) == (journal.JournalEntry(positions[2], "YQ=="),)
        assert await journal.read(
            session,
            stream="routed",
            topic="YQ==",
            after=positions[0],
            through=positions[2],
            limit=4,
        ) == (journal.JournalEntry(positions[2], "YQ=="),)
        assert (
            await journal.read(
                session,
                stream="routed",
                topic="YQ==",
                after=positions[2],
                through=positions[2],
                limit=1,
            )
            == ()
        )


async def _assert_empty(session: ReadSession) -> None:
    assert not await session.find_many(
        OCCURRENCE_TABLE, Query(NoFilter(), AllFields(), Unordered())
    )
    assert not await session.find_many(
        DELIVERY_TABLE, Query(NoFilter(), AllFields(), Unordered())
    )
    assert await journal.current_position(session, stream="routed") == 0


@pytest.mark.parametrize(
    ("stream", "topics"),
    [("", ("x",)), ("a", ()), ("a", ("x", "")), ("routed", ("x:y",))],
)
async def test_invalid_keys_rejected_before_insertion(
    database: Database, stream: str, topics: tuple[str, ...]
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(ValueError, match=r"(?i)stream|topic"):
            await journal.append(session, stream=stream, topics=topics, document="x")
        await _assert_empty(session)


@pytest.mark.parametrize(
    ("stream", "topic", "limit"),
    [("", "x", 1), ("a", "", 1), ("routed", ":x", 1), ("a", "x", 0), ("a", "x", -1)],
)
async def test_invalid_read_rejected_even_for_empty_interval(
    database: Database, stream: str, topic: str, limit: int
) -> None:
    async with database.read_session() as session:
        with pytest.raises(ValueError, match=r"(?i)stream|topic|limit"):
            await journal.read(
                session, stream=stream, topic=topic, after=0, through=0, limit=limit
            )


async def _append_with_delivery_conflict(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await journal.append(session, stream="routed", topics=("YQ==",), document="a")
        failing = AsyncMock(wraps=session)
        failing.insert.return_value = False
        await journal.append(failing, stream="routed", topics=("Yg==",), document="b")


async def test_delivery_conflict_aborts_the_whole_transaction(
    database: Database,
) -> None:
    with pytest.raises(PersistenceOperationError, match="delivery"):
        await _append_with_delivery_conflict(database)
    async with database.read_session() as snapshot:
        await _assert_empty(snapshot)


async def test_dangling_delivery_fails_instead_of_returning_partial_page(
    database: Database,
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        position = await journal.append(
            session, stream="routed", topics=("YQ==",), document="a"
        )
        await session.insert(
            DELIVERY_TABLE,
            InsertCommand(
                row=DeliveryRecord(
                    destination_digest=sha256(b"YQ==").hexdigest(),
                    destination="YQ==",
                    position=position + 1,
                )
            ),
        )
        with pytest.raises(PersistenceOperationError, match="missing occurrence"):
            await journal.read(
                session,
                stream="routed",
                topic="YQ==",
                after=0,
                through=position + 1,
                limit=2,
            )
