from secrets import token_hex
from typing import Final

from psycopg import AsyncConnection, AsyncCursor, Rollback
from psycopg.rows import DictRow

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
from .database import PostgreSQLAnalyticsRuntime

type _Connection = AsyncConnection[DictRow]

_MAX_ATTEMPTS = 5
_NOW: Final = "(extract(epoch FROM clock_timestamp()) * 1000000)::bigint"
_RETAINED: Final = f"received_at_us > (SELECT {_NOW} - %s::numeric * 86400000000)"
_ELIGIBLE: Final = f"""
    FROM analytics_raw_batches AS raw
    LEFT JOIN analytics_projection_leases AS lease ON lease.receipt_id = raw.id
    WHERE raw.projection_state IN ('pending', 'processing') AND {_RETAINED}
      AND (lease.receipt_id IS NULL OR lease.available_at_us <= {_NOW})
"""


async def _finish(connection: _Connection, receipt_id: int, state: str) -> None:
    await connection.execute(
        "UPDATE analytics_raw_batches SET projection_state = %s WHERE id = %s",
        (state, receipt_id),
    )
    await connection.execute("DELETE FROM analytics_projection_leases WHERE receipt_id = %s", (receipt_id,))


async def _lease(connection: _Connection, receipt: Receipt, attempt: int) -> Claim:
    claim = Claim(receipt=receipt, token=token_hex(32), attempt=attempt)
    await connection.execute(
        "UPDATE analytics_raw_batches SET projection_state = 'processing' WHERE id = %s",
        (receipt.id,),
    )
    await connection.execute(
        f"""
        INSERT INTO analytics_projection_leases(receipt_id, attempt, token, available_at_us)
        VALUES (%s, %s, %s, {_NOW} + %s)
        ON CONFLICT(receipt_id) DO UPDATE SET
            attempt = excluded.attempt, token = excluded.token, available_at_us = excluded.available_at_us
        """,
        (receipt.id, attempt, claim.token, LEASE_US),
    )
    return claim


async def _check_fact_owners(
    cursor: AsyncCursor[DictRow], receipt: Receipt, facts: list[tuple[str, str]],
) -> None:
    await cursor.execute(
        """
        SELECT 1 FROM analytics_projection_evidence
        WHERE activity_id = ANY(%s) AND owner_id IS DISTINCT FROM %s LIMIT 1
        """,
        ([activity_id for activity_id, _ in facts], receipt_owner_id(receipt)),
    )
    if await cursor.fetchone() is not None:
        raise ValueError("Invalid activity owner")


async def _write_projections(
    connection: _Connection, receipt: Receipt, projections: tuple[Projection, ...],
) -> None:
    facts = fact_rows(receipt, projections)
    async with connection.cursor() as cursor:
        await cursor.executemany(
            """
            INSERT INTO analytics_activity_facts(activity_id, activity_json) VALUES (%s, %s)
            ON CONFLICT(activity_id) DO NOTHING
            """,
            facts,
        )
        if facts and cursor.rowcount < len(facts):
            await _check_fact_owners(cursor, receipt, facts)
            await cursor.execute(
                "SELECT activity_id, activity_json FROM analytics_activity_facts "
                "WHERE activity_id = ANY(%s) ORDER BY activity_id FOR NO KEY UPDATE",
                ([key for key, _ in facts],),
            )
            existing = {row["activity_id"]: row["activity_json"] for row in await cursor.fetchall()}
            await cursor.executemany(
                "UPDATE analytics_activity_facts SET activity_json = %s WHERE activity_id = %s",
                revised_facts(projections, facts, existing),
            )
        if receipt.signal == TelemetrySignal.METRICS:
            await cursor.executemany(
                """
                INSERT INTO analytics_metric_points(
                    receipt_id, position, resource_index, scope_index, record_index, point_index,
                    owner_id, received_at_us, stream_id, point_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                metric_rows(receipt, projections),
            )
        await cursor.executemany(
            """
            INSERT INTO analytics_projection_evidence(
                receipt_id, position, resource_index, scope_index, record_index, point_index,
                signal, owner_id, received_at_us, activity_id, evidence_json, disposition
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            evidence_rows(receipt, projections),
        )


async def _reschedule(connection: _Connection, claim: Claim) -> None:
    await connection.execute(
        "UPDATE analytics_raw_batches SET projection_state = 'pending' WHERE id = %s",
        (claim.receipt.id,),
    )
    await connection.execute(
        f"UPDATE analytics_projection_leases SET token = NULL, available_at_us = {_NOW} + %s WHERE receipt_id = %s",
        (2**claim.attempt * 1_000_000, claim.receipt.id),
    )


class PostgreSQLProjectionStore:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def claim(self) -> Claim | Idle:
        async with self._runtime.connection() as connection:
            for _ in range(CANDIDATE_LIMIT):
                cursor = await connection.execute(
                    "SELECT raw.id " + _ELIGIBLE
                    + " ORDER BY raw.received_at_us, raw.id LIMIT 1 FOR UPDATE OF raw SKIP LOCKED",
                    (self._runtime.retention_days,),
                )
                candidate = await cursor.fetchone()
                if candidate is None:
                    break
                cursor = await connection.execute(
                    "SELECT raw.*, coalesce(lease.attempt, 0) AS attempts " + _ELIGIBLE + " AND raw.id = %s",
                    (self._runtime.retention_days, candidate["id"]),
                )
                row = await cursor.fetchone()
                if row is None:
                    continue
                if row["attempts"] >= _MAX_ATTEMPTS:
                    await _finish(connection, row["id"], "failed")
                    continue
                try:
                    receipt = receipt_from_row(row)
                except (ValueError, TypeError, OverflowError):
                    await _finish(connection, row["id"], "failed")
                    continue
                return await _lease(connection, receipt, row["attempts"] + 1)
            return Idle()

    async def _lock_lease(self, connection: _Connection, claim: Claim) -> int | None:
        cursor = await connection.execute(
            f"""
            SELECT lease.available_at_us FROM analytics_raw_batches AS raw
            JOIN analytics_projection_leases AS lease ON lease.receipt_id = raw.id
            WHERE raw.id = %s AND lease.token = %s AND lease.attempt = %s
              AND lease.available_at_us > {_NOW} AND {_RETAINED}
              AND raw.projection_state = 'processing' AND raw.owner_id IS NOT DISTINCT FROM %s
              AND raw.received_at_us = %s AND raw.signal = %s
            FOR UPDATE OF raw, lease
            """,
            (claim.receipt.id, claim.token, claim.attempt, self._runtime.retention_days,
             receipt_owner_id(claim.receipt), to_microseconds(claim.receipt.received_at), claim.receipt.signal.value),
        )
        row = await cursor.fetchone()
        return row["available_at_us"] if row else None

    async def _still_valid(self, connection: _Connection, claim: Claim, deadline: int) -> bool:
        cursor = await connection.execute(
            f"SELECT 1 FROM analytics_raw_batches WHERE id = %s AND {_RETAINED} AND {_NOW} < %s",
            (claim.receipt.id, self._runtime.retention_days, deadline),
        )
        return await cursor.fetchone() is not None

    async def complete(self, claim: Claim, projections: tuple[Projection, ...]) -> bool:
        async with self._runtime.connection() as connection, connection.transaction() as transaction:
            deadline = await self._lock_lease(connection, claim)
            if deadline is None:
                return False
            await _write_projections(connection, claim.receipt, projections)
            if await self._lock_lease(connection, claim) != deadline:
                raise Rollback(transaction)
            await _finish(connection, claim.receipt.id, "completed")
            if not await self._still_valid(connection, claim, deadline):
                raise Rollback(transaction)
            return True
        return False

    async def fail(self, claim: Claim) -> bool:
        async with self._runtime.connection() as connection, connection.transaction() as transaction:
            deadline = await self._lock_lease(connection, claim)
            if deadline is None:
                return False
            if claim.attempt >= _MAX_ATTEMPTS:
                await _finish(connection, claim.receipt.id, "failed")
            else:
                await _reschedule(connection, claim)
            if not await self._still_valid(connection, claim, deadline):
                raise Rollback(transaction)
            return True
        return False

    async def retry(self, receipt_id: int) -> bool:
        async with self._runtime.connection() as connection:
            cursor = await connection.execute(
                f"""
                UPDATE analytics_raw_batches SET projection_state = 'pending'
                WHERE id = %s AND projection_state = 'failed' AND {_RETAINED}
                """,
                (receipt_id, self._runtime.retention_days),
            )
            return cursor.rowcount == 1
