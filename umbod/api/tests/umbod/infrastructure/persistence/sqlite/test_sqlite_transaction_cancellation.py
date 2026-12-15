import asyncio

import aiosqlite
import pytest

from umbod.infrastructure.persistence.sqlite.cancellation import interruptible_transaction


@pytest.mark.asyncio
async def test_cancellation_with_pending_rows_preserves_cancellation_and_rolls_back() -> None:
    async with aiosqlite.connect(":memory:") as connection, connection.cursor() as cursor:
        async def cancel_during_read() -> None:
            async with interruptible_transaction(connection):
                await cursor.execute("BEGIN")
                await cursor.execute("SELECT 1 UNION ALL SELECT 2")
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await cancel_during_read()

        assert not connection.in_transaction
        await cursor.execute("SELECT 3")
        assert await cursor.fetchone() == (3,)
