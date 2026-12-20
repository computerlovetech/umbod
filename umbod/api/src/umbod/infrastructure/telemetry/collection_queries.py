from collections.abc import Iterable
from typing import Any, Literal, LiteralString, Protocol

from umbod.core.activity.collection import CollectionQuery, ReceiptBucket

from .values import from_microseconds, to_microseconds


class NamedRow(Protocol):
    def __getitem__(self, key: str, /) -> Any: ...


def receipt_query(
    query: CollectionQuery, parameter: Literal["?", "%s"], cutoff_sql: LiteralString, retention: int,
) -> tuple[str, tuple[int | str, ...]]:
    query = CollectionQuery.model_validate(query.model_dump())
    signals = ", ".join(parameter for _ in query.signals)
    if query.owner.all_owned:
        ownership = "owner_id IS NOT NULL AND TRIM(owner_id) NOT IN ('', 'unowned')"
        owners: tuple[str, ...] = ()
    else:
        ownership = f"owner_id = {parameter}"
        owners = (query.owner.owner_id,)
    statement = f"""
        SELECT signal, projection_state, COUNT(*) AS receipt_count,
               MIN(received_at_us) AS first_us, MAX(received_at_us) AS last_us
        FROM analytics_raw_batches
        WHERE {ownership} AND received_at_us >= {parameter} AND received_at_us < {parameter}
          AND received_at_us <= {parameter} AND received_at_us > {cutoff_sql} AND signal IN ({signals})
        GROUP BY signal, projection_state ORDER BY signal, projection_state
    """
    return statement, (
        *owners, to_microseconds(query.window.start), to_microseconds(query.window.end),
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
