import asyncio

import pytest

from umbod.core.persistence import (
    AllFields,
    Database,
    DeleteQuery,
    Equals,
    GeneratedIntegerKeyInsertCommand,
    InsertCommand,
    NoFilter,
    OrderBy,
    Query,
    TransactionMode,
    UpsertCommand,
)
from tests.support.persistence_contracts import (
    GeneratedRow,
    SampleKey,
    generated_table,
    row,
    table,
)


@pytest.mark.asyncio
async def test_schema_preparation_is_idempotent_for_multiple_tables(database: Database) -> None:
    first, _, _, _ = table("first_samples")
    second, _, _, _ = table("second_samples")
    await database.ensure_schema((first, second))
    await database.ensure_schema((first, second))
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        assert await session.insert(first, InsertCommand(row=row("first"))) is True
        assert await session.insert(second, InsertCommand(row=row("second"))) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", tuple(TransactionMode))
async def test_write_session_commits_on_normal_exit(
    database: Database, mode: TransactionMode,
) -> None:
    contract_table, _, _, _ = table()
    await database.ensure_schema((contract_table,))
    async with database.session(mode=mode) as session:
        await session.insert(contract_table, InsertCommand(row=row("committed")))
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        stored = await session.find_one(
            contract_table, Query(NoFilter(), AllFields(), OrderBy(contract_table.key_codec.fields))
        )
    assert stored == row("committed")


@pytest.mark.asyncio
async def test_upsert_updates_existing_row(database: Database) -> None:
    contract_table, _, record, _ = table()
    await database.ensure_schema((contract_table,))
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        await session.insert(contract_table, InsertCommand(row=row("record", "before")))
        await session.upsert(
            contract_table,
            UpsertCommand(
                key=SampleKey(owner_id="owner", record_id="record"), row=row("record", "after")
            ),
        )
        stored = await session.find_one(
            contract_table, Query(Equals(record, "record"), AllFields(), OrderBy((record,)))
        )
    assert stored == row("record", "after")


@pytest.mark.asyncio
async def test_upsert_rejects_key_and_row_mismatch(database: Database) -> None:
    contract_table, _, _, _ = table()
    await database.ensure_schema((contract_table,))
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        with pytest.raises(ValueError, match="key"):
            await session.upsert(
                contract_table,
                UpsertCommand(key=SampleKey(owner_id="owner", record_id="key"), row=row("row")),
            )


@pytest.mark.asyncio
async def test_delete_returns_count_and_is_rolled_back_with_transaction(database: Database) -> None:
    contract_table, _, record, _ = table()
    await database.ensure_schema((contract_table,))
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        await session.insert(contract_table, InsertCommand(row=row("first")))
        await session.insert(contract_table, InsertCommand(row=row("second")))

    async def delete_then_abort() -> None:
        async with database.session(mode=TransactionMode.READ_WRITE) as session:
            assert await session.delete(contract_table, DeleteQuery(Equals(record, "first"))) == 1
            raise RuntimeError("rollback")

    with pytest.raises(RuntimeError, match=r"^rollback$"):
        await delete_then_abort()

    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        stored = await session.find_many(
            contract_table, Query(NoFilter(), AllFields(), OrderBy((record,)))
        )
    assert stored == (row("first"), row("second"))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", tuple(TransactionMode))
async def test_generated_keys_are_allocated_independently_per_table(
    database: Database, mode: TransactionMode,
) -> None:
    first, first_sequence = generated_table("first_generated_samples")
    second, second_sequence = generated_table("second_generated_samples")
    await database.ensure_schema((first, second))

    for expected_key, payload in ((1, "first"), (2, "second")):
        async with database.session(mode=mode) as session:
            assert await session.insert_generated_integer_key(
                first,
                GeneratedIntegerKeyInsertCommand(
                    GeneratedRow(sequence=0, payload=payload), first_sequence
                ),
            ) == expected_key

    async with database.session(mode=mode) as session:
        assert await session.insert_generated_integer_key(
            second,
            GeneratedIntegerKeyInsertCommand(
                GeneratedRow(sequence=0, payload="independent"), second_sequence
            ),
        ) == 1

    async with database.session(mode=mode) as session:
        assert await session.insert_generated_integer_key(
            first,
            GeneratedIntegerKeyInsertCommand(
                GeneratedRow(sequence=0, payload="continued"), first_sequence
            ),
        ) == 3

    async with database.read_session() as session:
        first_rows = await session.find_many(
            first, Query(NoFilter(), AllFields(), OrderBy((first_sequence,)))
        )
        second_rows = await session.find_many(
            second, Query(NoFilter(), AllFields(), OrderBy((second_sequence,)))
        )
    assert first_rows == (
        GeneratedRow(sequence=1, payload="first"),
        GeneratedRow(sequence=2, payload="second"),
        GeneratedRow(sequence=3, payload="continued"),
    )
    assert second_rows == (GeneratedRow(sequence=1, payload="independent"),)


@pytest.mark.asyncio
async def test_generated_keys_are_unique_for_concurrent_serialized_writes(
    database: Database,
) -> None:
    contract_table, sequence = generated_table()
    await database.ensure_schema((contract_table,))

    async def insert(index: int) -> int:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await session.insert_generated_integer_key(
                contract_table,
                GeneratedIntegerKeyInsertCommand(
                    GeneratedRow(sequence=0, payload=str(index)), sequence
                ),
            )

    generated = await asyncio.gather(*(insert(index) for index in range(12)))
    assert sorted(generated) == list(range(1, 13))
