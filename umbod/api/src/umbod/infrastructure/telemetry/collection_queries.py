from collections.abc import Iterable
from typing import Literal, LiteralString

from umbod.core.activity.collection import CollectionQuery, ReceiptBucket

from .log_counts import NamedRow
from .values import from_microseconds, to_microseconds


def receipt_query(
    query: CollectionQuery, parameter: Literal["?", "%s"], cutoff_sql: LiteralString, retention: int,
) -> tuple[str, tuple[int | str, ...]]:
    query = CollectionQuery.model_validate(query.model_dump())
    signals = ", ".join(parameter for _ in query.signals)
    statement = f"""
        SELECT signal, projection_state, COUNT(*) AS receipt_count,
               MIN(received_at_us) AS first_us, MAX(received_at_us) AS last_us
        FROM analytics_raw_batches
        WHERE owner_id = {parameter} AND received_at_us >= {parameter} AND received_at_us < {parameter}
          AND received_at_us <= {parameter} AND received_at_us > {cutoff_sql} AND signal IN ({signals})
        GROUP BY signal, projection_state ORDER BY signal, projection_state
    """
    return statement, (
        query.owner.owner_id, to_microseconds(query.window.start), to_microseconds(query.window.end),
        to_microseconds(query.as_of), retention, *(signal.value for signal in query.signals),
    )


def receipt_buckets(rows: Iterable[NamedRow]) -> tuple[ReceiptBucket, ...]:
    return tuple(
        ReceiptBucket(
            signal=row["signal"], state=row["projection_state"], count=row["receipt_count"],
            first_receipt_at=from_microseconds(row["first_us"]), last_receipt_at=from_microseconds(row["last_us"]),
        )
        for row in rows
    )
