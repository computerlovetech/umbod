import asyncio
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.support.persistence_contracts import GeneratedRow, SampleKey, non_reusing_generated_table, row, table
from tests.umbod.infrastructure.persistence.postgresql.support import PostgreSQLNamespace
from umbod.core.persistence import (
    AllFields,
    Database,
    GeneratedIntegerKeyInsertCommand,
    GreaterThan,
    InsertCommand,
    NoFilter,
    OrderBy,
    PersistenceBusyError,
    Query,
    TransactionMode,
    UpsertCommand,
)


class WriterContention:
    def __init__(self, namespace: PostgreSQLNamespace, application_name: str) -> None:
        self._namespace = namespace
        self.application_name = application_name

    async def wait_until_blocked(self, started: asyncio.Event) -> None:
        try:
            async with asyncio.timeout(5):
                await started.wait()
                while not await self._postgres_reports_blocking():
                    await asyncio.sleep(0.01)
        except TimeoutError as error:
            raise AssertionError("PostgreSQL did not report the contender waiting for a lock.") from error

    async def _postgres_reports_blocking(self) -> bool:
        cursor = await self._namespace.control.execute(
            """
            SELECT EXISTS (
                SELECT FROM pg_stat_activity
                WHERE application_name = %s AND cardinality(pg_blocking_pids(pid)) > 0
            )
            """,
            (self.application_name,),
        )
        result = await cursor.fetchone()
        return result == (True,)


@pytest_asyncio.fixture
async def independent_pools(
    namespace: PostgreSQLNamespace,
) -> AsyncIterator[tuple[Database, Database, WriterContention]]:
    contention = WriterContention(namespace, namespace.schema)
    async with (
        namespace.open_database() as first,
        namespace.open_database(application_name=contention.application_name) as second,
    ):
        yield first, second, contention


@pytest.mark.asyncio
async def test_try_writer_fails_at_entry_and_waiting_writer_observes_committed_claim(
    independent_pools: tuple[Database, Database, WriterContention],
) -> None:
    first, second, contention = independent_pools
    claims, _, record_id, _ = table("claims")
    await first.ensure_schema((claims,))
    query = Query(NoFilter(), AllFields(), OrderBy((record_id,)))
    changed = row("shared", "claimed")
    started = asyncio.Event()

    async with first.session(mode=TransactionMode.READ_WRITE) as writer:
        await writer.insert(claims, InsertCommand(row=row("shared", "available")))

    async def observe_claim() -> str:
        started.set()
        async with second.session(mode=TransactionMode.SERIALIZED_WRITE) as writer:
            claim = await writer.find_one(claims, query)
            assert claim is not None
            return claim.payload

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with first.session(mode=TransactionMode.SERIALIZED_WRITE) as writer:
            await writer.upsert(
                claims,
                UpsertCommand(key=SampleKey(owner_id="owner", record_id="shared"), row=changed),
            )
            async with asyncio.timeout(0.5):
                with pytest.raises(PersistenceBusyError):
                    async with second.session(mode=TransactionMode.TRY_SERIALIZED_WRITE):
                        pytest.fail("A contended try-serialized writer entered the session.")
            waiting = tasks.create_task(observe_claim())
            await contention.wait_until_blocked(started)

    assert waiting.result() == "claimed"


@pytest.mark.asyncio
async def test_cancelling_a_waiting_writer_never_enters_and_leaves_its_pool_usable(
    independent_pools: tuple[Database, Database, WriterContention],
) -> None:
    first, second, contention = independent_pools
    started, entered = asyncio.Event(), asyncio.Event()

    async def wait_to_write() -> None:
        started.set()
        async with second.session(mode=TransactionMode.SERIALIZED_WRITE):
            entered.set()

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with first.session(mode=TransactionMode.SERIALIZED_WRITE):
            waiting = tasks.create_task(wait_to_write())
            await contention.wait_until_blocked(started)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiting, timeout=2)

        async with asyncio.timeout(0.5):
            async with second.session(mode=TransactionMode.TRY_SERIALIZED_WRITE):
                assert not entered.is_set()


@pytest.mark.asyncio
async def test_event_cursor_cannot_advance_past_an_uncommitted_lower_id(
    independent_pools: tuple[Database, Database, WriterContention],
) -> None:
    first, second, contention = independent_pools
    events, sequence = non_reusing_generated_table("event_log")
    await first.ensure_schema((events,))

    async def append(database: Database, payload: str) -> int:
        async with database.session(mode=TransactionMode.READ_WRITE) as writer:
            return await writer.insert_generated_integer_key(
                events,
                GeneratedIntegerKeyInsertCommand(GeneratedRow(sequence=0, payload=payload), sequence),
            )

    checkpoint = await append(first, "previous checkpoint")
    after_checkpoint = Query(GreaterThan(sequence, checkpoint), AllFields(), OrderBy((sequence,)))
    started = asyncio.Event()

    async def append_later() -> int:
        started.set()
        return await append(second, "second")

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with first.session(mode=TransactionMode.READ_WRITE) as writer:
            lower = await writer.insert_generated_integer_key(
                events,
                GeneratedIntegerKeyInsertCommand(GeneratedRow(sequence=0, payload="first"), sequence),
            )
            waiting = tasks.create_task(append_later())
            await contention.wait_until_blocked(started)
            async with asyncio.timeout(2), second.read_session() as consumer:
                assert await consumer.find_many(events, after_checkpoint) == ()

    higher = waiting.result()
    assert checkpoint < lower < higher
    async with second.read_session() as consumer:
        assert await consumer.find_many(events, after_checkpoint) == (
            GeneratedRow(sequence=lower, payload="first"),
            GeneratedRow(sequence=higher, payload="second"),
        )
