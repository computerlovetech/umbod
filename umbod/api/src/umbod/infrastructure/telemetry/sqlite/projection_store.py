from collections.abc import Callable
from datetime import datetime
from json import dumps
from secrets import token_hex

import aiosqlite

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.processing import Claim, Idle, Projection, Receipt

from ..projection_rows import (
    CANDIDATE_LIMIT,
    LEASE_US,
    evidence_rows,
    fact_rows,
    metric_rows,
    receipt_from_row,
    receipt_owner_id,
    revised_facts,
)
from ..values import to_microseconds
from .database import SqliteAnalyticsRuntime
from .projection_schema import MAX_ATTEMPTS


async def _candidate(
    connection: aiosqlite.Connection, now_us: int, cutoff_us: int,
) -> aiosqlite.Row | None:
    async with connection.execute(
        """
        SELECT raw.*, coalesce(lease.attempt, 0) AS attempts
        FROM analytics_raw_batches AS raw
        LEFT JOIN analytics_projection_leases AS lease ON lease.receipt_id = raw.id
        WHERE raw.projection_state IN ('pending', 'processing')
          AND raw.received_at_us > ?
          AND (lease.receipt_id IS NULL OR lease.available_at_us <= ?)
        ORDER BY raw.received_at_us, raw.id LIMIT 1
        """,
        (cutoff_us, now_us),
    ) as cursor:
        return await cursor.fetchone()


async def _clear_lease(connection: aiosqlite.Connection, receipt_id: int) -> None:
    await connection.execute(
        "DELETE FROM analytics_projection_leases WHERE receipt_id = ?", (receipt_id,),
    )


async def _mark_failed(connection: aiosqlite.Connection, receipt_id: int) -> None:
    await connection.execute(
        "UPDATE analytics_raw_batches SET projection_state = 'failed' WHERE id = ?", (receipt_id,),
    )
    await _clear_lease(connection, receipt_id)


async def retry_failed_projection(
    connection: aiosqlite.Connection, receipt_id: int, cutoff_us: int,
) -> bool:
    async with connection.execute(
        """
        UPDATE analytics_raw_batches SET projection_state = 'pending'
        WHERE id = ? AND projection_state = 'failed' AND received_at_us > ?
        """,
        (receipt_id, cutoff_us),
    ) as cursor:
        return cursor.rowcount == 1


async def _write_projections(
    connection: aiosqlite.Connection, receipt: Receipt, projections: tuple[Projection, ...],
) -> None:
    facts = fact_rows(receipt, projections)
    inserted = await connection.executemany(
        """
        INSERT INTO analytics_activity_facts(activity_id, activity_json) VALUES (?, ?)
        ON CONFLICT(activity_id) DO NOTHING
        """,
        facts,
    )
    if facts and inserted.rowcount < len(facts):
        keys = dumps([key for key, _ in facts])
        async with connection.execute(
            "SELECT 1 FROM analytics_projection_evidence WHERE activity_id IN (SELECT value FROM json_each(?)) "
            "AND owner_id IS NOT ? LIMIT 1", (keys, receipt_owner_id(receipt)),
        ) as cursor:
            if await cursor.fetchone() is not None:
                raise ValueError("Invalid activity owner")
        async with connection.execute(
            "SELECT activity_id, activity_json FROM analytics_activity_facts "
            "WHERE activity_id IN (SELECT value FROM json_each(?))", (keys,),
        ) as cursor:
            existing = dict(await cursor.fetchall())
        await connection.executemany(
            "UPDATE analytics_activity_facts SET activity_json = ? WHERE activity_id = ?",
            revised_facts(projections, facts, existing),
        )
    if receipt.signal == TelemetrySignal.METRICS:
        await connection.executemany(
            """
            INSERT INTO analytics_metric_points(
                receipt_id, position, resource_index, scope_index, record_index, point_index,
                owner_id, received_at_us, stream_id, point_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            metric_rows(receipt, projections),
        )
    await connection.executemany(
        """
        INSERT INTO analytics_projection_evidence(
            receipt_id, position, resource_index, scope_index, record_index, point_index,
            signal, owner_id, received_at_us, activity_id, evidence_json, disposition
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        evidence_rows(receipt, projections),
    )


class SqliteProjectionStore:
    def __init__(self, runtime: SqliteAnalyticsRuntime, clock: Callable[[], datetime]) -> None:
        self._runtime = runtime
        self._clock = clock

    async def claim(self) -> Claim | Idle:
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            for _ in range(CANDIDATE_LIMIT):
                row = await _candidate(
                    connection, to_microseconds(self._clock()), self._runtime.archive_cutoff_us(),
                )
                if row is None:
                    break
                if row["attempts"] >= MAX_ATTEMPTS:
                    await _mark_failed(connection, row["id"])
                    continue
                try:
                    receipt = receipt_from_row(dict(row))
                except (ValueError, TypeError, OverflowError):
                    await _mark_failed(connection, row["id"])
                    continue
                claim = Claim(receipt=receipt, token=token_hex(32), attempt=row["attempts"] + 1)
                await connection.execute(
                    """
                    INSERT INTO analytics_projection_leases(receipt_id, attempt, token, available_at_us)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(receipt_id) DO UPDATE SET
                        attempt = excluded.attempt, token = excluded.token, available_at_us = excluded.available_at_us
                    """,
                    (receipt.id, claim.attempt, claim.token, to_microseconds(self._clock()) + LEASE_US),
                )
                await connection.execute(
                    "UPDATE analytics_raw_batches SET projection_state = 'processing' WHERE id = ?",
                    (receipt.id,),
                )
                await connection.commit()
                return claim
            await connection.commit()
            return Idle()

    async def _owns_lease(self, connection: aiosqlite.Connection, claim: Claim) -> bool:
        async with connection.execute(
            """
            SELECT 1 FROM analytics_projection_leases AS lease
            JOIN analytics_raw_batches AS raw ON raw.id = lease.receipt_id
            WHERE lease.receipt_id = ? AND lease.token = ? AND lease.attempt = ?
              AND lease.available_at_us > ? AND raw.received_at_us > ?
              AND raw.projection_state = 'processing' AND raw.owner_id IS ?
            """,
            (claim.receipt.id, claim.token, claim.attempt,
             to_microseconds(self._clock()), self._runtime.archive_cutoff_us(), receipt_owner_id(claim.receipt)),
        ) as cursor:
            return await cursor.fetchone() is not None

    async def complete(self, claim: Claim, projections: tuple[Projection, ...]) -> bool:
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            if not await self._owns_lease(connection, claim):
                await connection.rollback()
                return False
            await _write_projections(connection, claim.receipt, projections)
            if not await self._owns_lease(connection, claim):
                await connection.rollback()
                return False
            await connection.execute(
                "UPDATE analytics_raw_batches SET projection_state = 'completed' WHERE id = ?",
                (claim.receipt.id,),
            )
            await _clear_lease(connection, claim.receipt.id)
            await connection.commit()
            return True

    async def fail(self, claim: Claim) -> bool:
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            if not await self._owns_lease(connection, claim):
                await connection.rollback()
                return False
            if claim.attempt >= MAX_ATTEMPTS:
                await _mark_failed(connection, claim.receipt.id)
            else:
                await connection.execute(
                    "UPDATE analytics_projection_leases SET token = NULL, available_at_us = ? WHERE receipt_id = ?",
                    (to_microseconds(self._clock()) + 2**claim.attempt * 1_000_000, claim.receipt.id),
                )
                await connection.execute(
                    "UPDATE analytics_raw_batches SET projection_state = 'pending' WHERE id = ?",
                    (claim.receipt.id,),
                )
            await connection.commit()
            return True

    async def retry(self, receipt_id: int) -> bool:
        async with self._runtime.connection() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            changed = await retry_failed_projection(connection, receipt_id, self._runtime.archive_cutoff_us())
            await connection.commit()
            return changed
